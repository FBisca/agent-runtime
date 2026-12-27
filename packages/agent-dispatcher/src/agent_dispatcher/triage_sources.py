"""Find relevant code in one configured repository at a revision GitHub confirms.

Source is read only from that commit's blobs, never from the working tree, so untracked files,
uncommitted edits and the targets of links are out of reach.
"""

import contextlib
import os
import re
import subprocess
import sys
import threading
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import triage_evidence
from .discovery import PreviewError
from .triage_evidence import (
    SENSITIVE_TEXT,
    Gap,
    Thread,
    Unfinished,
    configured_repositories,
    github,
    selected_repository,
)

FILE_LIMIT = 10_000
FILE_BYTES = 10_000_000
TOTAL_BYTES = 50_000_000
TERM_LIMIT = 40
NAMED_LIMIT = 20
EXCERPT_LIMIT = 10
EXCERPT_CHARS = 4_000
CONTEXT_LINES = 5
# What an agent that chooses its own reads is given at once: most files whole, and a search that
# names what it does not show.
PAGE_CHARS = 40_000
MATCHED_LIMIT = 300
PASSAGE_LIMIT = 60
FILE_PASSAGES = 4
AROUND_LINES = 2
LINE_CHARS = 300
FILE_LINES = 100
MATCH_BYTES = 20_000_000
SCREENED_AT_ONCE = 200
# git's name for a tree that holds nothing, by the length of its revisions.
NO_TREE = {
    40: "4b825dc642cb6eb9a060e54bf8d69288fbee4904",
    64: "6ef19b41225c5369f1c104d45d8d85efa9b057b53b14b4b9b939dd74decc5321",
}
FETCH_SECONDS = 120

URL = re.compile(r"\b\w+://\S+")
PATH_TOKEN = re.compile(r"[\w.~+@/-]+")
QUOTED_NAME = re.compile(r"`([A-Za-z_]\w{2,})(?:\(\))?`|\b([A-Za-z_]\w{2,})\(\)")
WORD = re.compile(r"\b[A-Za-z_]\w{3,}\b")
SENSITIVE_DIRECTORIES = {".aws", ".gnupg", ".kube", ".ssh"}
SENSITIVE_NAMES = re.compile(
    r"\.env.*|.*\.env|\.git-credentials|\.htpasswd|\.netrc|\.npmrc|\.pypirc"
    r"|id_(dsa|ecdsa|ed25519|rsa)|.*\.(jks|key|keystore|p12|pem|pfx|ppk)"
    r"|.*\.(tfstate|tfvars)(\..*)?|.*(credential|passwd|password|secret).*"
)


@dataclass(frozen=True)
class Excerpt:
    repository: str
    revision: str
    path: str
    first_line: int
    last_line: int
    # Content stays out of reprs, so a traceback or a log line cannot carry it.
    text: str = field(repr=False)


@dataclass(frozen=True)
class Code:
    excerpts: tuple[Excerpt, ...]
    gaps: tuple[Gap, ...]
    # The confirmed head that was searched; None when the search never got that far.
    revision: str | None = None

    @property
    def complete(self) -> bool:
        return not self.gaps


@dataclass(frozen=True)
class Entry:
    path: str
    mode: bytes
    identity: str
    size: int


def committed() -> dict[str, str]:
    """The environment in which git fetches nothing by itself and asks nobody."""
    return {
        **os.environ,
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "SSH_ASKPASS_REQUIRE": "never",
    }


def git(checkout: Path, *args: str, stdin: bytes | None = None, seconds: int = 30) -> bytes:
    """Read the object store as committed: no replacement objects and no fetch of missing ones."""
    try:
        result = subprocess.run(
            ["git", "--no-replace-objects", *args],
            cwd=checkout,
            input=stdin,
            capture_output=True,
            timeout=seconds,
            # Git and its ssh fail where they would ask: the terminal is the assignment's.
            start_new_session=True,
            env=committed(),
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise PreviewError("git read unavailable — check git and retry") from error
    if result.returncode:
        raise PreviewError("git read failed — fetch the repository and retry")
    return result.stdout


def published_revision(checkout: Path, repository: str) -> str | None:
    """The default branch's head as GitHub reports it for exactly this repository."""
    try:
        commit = github(checkout, f"repos/{repository}/commits/HEAD?per_page=1")
    except PreviewError:
        return None
    if not isinstance(commit, dict):
        return None
    revision, url = commit.get("sha"), commit.get("url")
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", revision):
        return None
    # gh follows the redirect of a renamed repository, so the answer names where it came from.
    origin = f"https://api.github.com/repos/{repository}/commits/{revision}"
    if not isinstance(url, str) or url.casefold() != origin.casefold():
        return None
    return revision


def obtain(checkout: Path, repository: str, revision: str) -> None:
    """Have the published revision and its every file here, fetching them if needed, or refuse.

    Only objects are added: no branch, tracking ref, FETCH_HEAD or file of the checkout changes.
    """
    # A partial clone's own filter would leave the files out.
    quiet = ("--quiet", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules")
    whole = ("--no-filter", "--no-auto-maintenance", "--refmap=")
    with contextlib.suppress(PreviewError):
        tree(checkout, revision)
        return
    with contextlib.suppress(PreviewError):  # the second look says whether it arrived
        git(checkout, "fetch", *quiet, *whole, "origin", revision, seconds=FETCH_SECONDS)
    try:
        tree(checkout, revision)
    except PreviewError as error:
        why = "which could not be fetched"
        way_out = "run git fetch in that checkout"
        with contextlib.suppress(PreviewError):
            git(checkout, "cat-file", "-e", f"{revision}^{{commit}}")
            why = "but this checkout is a partial clone without some of its files"
            way_out = "run git fetch --refetch --no-filter origin in it"
        raise PreviewError(
            f"{repository} is published at {revision[:12]}, {why}, so it cannot be approved — "
            f"{way_out} and review again"
        ) from error


def tree(checkout: Path, revision: str) -> list[Entry]:
    listing = git(
        checkout, "ls-tree", "-r", "-z", "--full-tree", "--long", f"{revision}^{{commit}}"
    )
    entries = []
    for record in listing.split(b"\0")[:-1]:
        meta, path = record.split(b"\t", 1)
        mode, _, identity, size = meta.split()
        # git exits 0 for a blob it cannot read and prints BAD as its size.
        if size != b"-" and not size.isdigit():
            raise PreviewError("git read failed — fetch the repository and retry")
        # A submodule has no size; its mode keeps it from ever being read.
        entries.append(
            Entry(os.fsdecode(path), mode, identity.decode(), 0 if size == b"-" else int(size))
        )
    return entries


def permitted(entry: Entry, scope: Sequence[str]) -> bool:
    """A regular file, inside an approved path, whose name does not mark it as sensitive."""
    if entry.mode not in (b"100644", b"100755") or not entry.path.isprintable():
        return False
    prefixes = (prefix.removeprefix("./").rstrip("/") for prefix in scope)
    if not any(
        prefix == "." or entry.path == prefix or entry.path.startswith(f"{prefix}/")
        for prefix in prefixes
    ):
        return False
    *directories, name = entry.path.casefold().split("/")
    return not SENSITIVE_DIRECTORIES.intersection(directories) and not any(
        SENSITIVE_NAMES.fullmatch(part) for part in (*directories, name)
    )


def mentions(thread: Thread) -> tuple[list[str], list[str]]:
    """The code names and the path-like words the thread uses. Both are only things to look up."""
    text = URL.sub(" ", "\n".join((thread.title, thread.body, *thread.comments)))
    terms = [quoted or called for quoted, called in QUOTED_NAME.findall(text)]
    terms += [
        word
        for word in WORD.findall(text)
        if "_" in word.strip("_") or re.search(r"[a-z0-9][A-Z]", word)
    ]
    paths = (token.rstrip(".").removeprefix("./") for token in PATH_TOKEN.findall(text))
    return list(dict.fromkeys(terms)), list(
        dict.fromkeys(path for path in paths if "." in path or "/" in path)
    )


def is_path(word: str) -> bool:
    """Whether a word can only be meant as a path, so that finding nothing there is a shortfall."""
    parts = word.split("/")
    return len(parts) > 1 and (
        ".." in parts or re.search(r".\.[A-Za-z0-9]+$", parts[-1]) is not None
    )


def requested(paths: list[str], entries: list[Entry]) -> tuple[list[Entry], bool, bool]:
    """The entries the thread names by a path or its tail, whether a name found none, and whether
    there were more names than are looked up."""
    by_suffix = {}
    for entry in entries:
        parts = entry.path.split("/")
        for start in range(len(parts)):
            by_suffix.setdefault("/".join(parts[start:]), []).append(entry)
    names = [path for path in paths if path in by_suffix or is_path(path)]
    named = {entry: None for name in names[:NAMED_LIMIT] for entry in by_suffix.get(name, ())}
    missing = any(name not in by_suffix for name in names[:NAMED_LIMIT])
    return list(named), missing, len(names) > NAMED_LIMIT


def contents(checkout: Path, entries: list[Entry]) -> list[bytes]:
    stdin = "".join(f"{entry.identity}\n" for entry in entries).encode()
    output = git(checkout, "cat-file", "--batch", stdin=stdin)
    blobs, start = [], 0
    for entry in entries:
        end = output.index(b"\n", start)
        if output[start:end] != f"{entry.identity} blob {entry.size}".encode():
            raise PreviewError("git read failed — fetch the repository and retry")
        start = end + 1 + entry.size + 1
        blobs.append(output[end + 1 : start - 1])
    return blobs


def decode(blob: bytes) -> str | None:
    """The text of a file, or None for anything binary."""
    try:
        return None if b"\0" in blob else blob.decode()
    except UnicodeDecodeError:
        return None


def within_bounds(entries: list[Entry]) -> tuple[list[Entry], bool]:
    """The leading entries that fit the byte bounds, and whether any did not."""
    selected, total = [], 0
    for entry in entries:
        if entry.size <= FILE_BYTES and total + entry.size <= TOTAL_BYTES:
            total += entry.size
            selected.append(entry)
    return selected, len(selected) < len(entries)


def ranked(
    checkout: Path, entries: list[Entry], named: list[Entry], pattern: re.Pattern | None
) -> tuple[list[tuple[str, str]], list[str]]:
    """The relevant files, best first, as (path, text), and why any were withheld."""
    matches, reasons = [], []
    for entry, blob in zip(entries, contents(checkout, entries), strict=True):
        text = decode(blob)
        if text is None:
            if entry in named:
                reasons.append("source-omitted")
            continue
        distinct = set(pattern.findall(text)) if pattern else set()
        if not distinct and entry not in named:
            continue
        if SENSITIVE_TEXT.search(text):
            reasons.append("source-omitted")
            continue
        matches.append(((entry not in named, -len(distinct), entry.path), text))
    matches.sort(key=lambda match: match[0])
    return [(rank[-1], text) for rank, text in matches], reasons


def window(text: str, pattern: re.Pattern | None) -> tuple[int, int, str] | None:
    """The first and last line and the text around the line using the most names.

    Only that line when the lines around it are long, and nothing when it is too long itself.
    """
    lines = text.removesuffix("\n").split("\n")
    anchor = 0
    if pattern:
        anchor = max(range(len(lines)), key=lambda line: len(set(pattern.findall(lines[line]))))
    for first, last in (
        (max(anchor - CONTEXT_LINES, 0), min(anchor + CONTEXT_LINES + 1, len(lines))),
        (anchor, anchor + 1),
    ):
        excerpt = "\n".join(lines[first:last])
        if len(excerpt) <= EXCERPT_CHARS:
            return first + 1, last, excerpt
    return None


def read_lines(
    checkout: Path,
    repository: str,
    revision: str,
    path: str,
    first_line: int,
    limit: int = EXCERPT_CHARS,
) -> tuple[Excerpt, int]:
    """Whole lines of one permitted committed file from `first_line`, and the file's line count.

    Raises Unfinished with the reason when there are none to give; a file that is absent, excluded,
    binary or holds a credential reads as omitted either way.
    """
    entry = next((entry for entry in tree(checkout, revision) if entry.path == path), None)
    if entry is None or not permitted(entry, (".",)):
        raise Unfinished("source-omitted")
    if entry.size > FILE_BYTES:
        raise Unfinished("bound-reached")
    text = decode(contents(checkout, [entry])[0])
    if text is None or SENSITIVE_TEXT.search(text):
        raise Unfinished("source-omitted")
    lines = text.removesuffix("\n").split("\n")
    last, size = first_line - 1, -1
    while last < len(lines) and size + 1 + len(lines[last]) <= limit:
        size += 1 + len(lines[last])
        last += 1
    if last < first_line:
        raise Unfinished("bound-reached" if first_line <= len(lines) else "no-match")
    excerpt = "\n".join(lines[first_line - 1 : last])
    return Excerpt(repository, revision, path, first_line, last, excerpt), len(lines)


@dataclass(frozen=True)
class Matches:
    """What a search found: passages to cite, the files with more to read, and what is missing."""

    passages: tuple[Excerpt, ...]
    files: tuple[str, ...]
    reasons: tuple[str, ...]


def matching_lines(
    checkout: Path, revision: str, terms: list[str]
) -> tuple[dict[str, dict[int, str]], bool]:
    """The lines of each committed text file that hold a term, in any case, and whether that is all.

    Nothing is screened, and of one file only its first FILE_LINES are given. The attributes of the
    checkout, which can call a text file binary, are not asked.
    """
    prefix = f"{revision}:".encode()
    attributes = (
        f"--attr-source={NO_TREE[len(revision)]}",
        "-c",
        f"core.attributesFile={os.devnull}",
    )
    plain = ("-z", "-n", "-I", "-i", "-F", "--full-name", "--no-color", "--no-column")
    wanted = [word for term in terms for word in ("-e", term)]
    command = ["git", "--no-replace-objects", *attributes, "grep", *plain, "-m", str(FILE_LINES)]
    # Letters beyond ASCII have an upper case only where the language says so.
    language = "en_US.UTF-8" if sys.platform == "darwin" else "C.UTF-8"
    try:
        search = subprocess.Popen(
            [*command, *wanted, revision, "--"],
            cwd=checkout,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            env={**committed(), "LC_ALL": language},
        )
    except OSError as error:
        raise PreviewError("git read unavailable — check git and retry") from error
    late = threading.Timer(30, search.kill)
    late.start()
    with search:
        assert search.stdout
        output = search.stdout.read(MATCH_BYTES + 1)
        whole = len(output) <= MATCH_BYTES
        if not whole:
            search.kill()
    late.cancel()
    # It exits 1 when nothing matches.
    if whole and search.returncode not in (0, 1):
        raise PreviewError("git read failed — fetch the repository and retry")
    found: dict[str, dict[int, str]] = {}
    for record in output.split(b"\n")[:-1]:
        name, *rest = record.split(b"\0", 2)
        # The rest of a name that itself holds a line break is no file's.
        if len(rest) == 2 and name.startswith(prefix):
            path = os.fsdecode(name.removeprefix(prefix))
            found.setdefault(path, {})[int(rest[0])] = rest[1].decode(errors="replace")
    return found, whole


def passages(numbers: list[int], count: int) -> list[tuple[int, int]]:
    """The first and last line of each passage around these lines, joined where they touch."""
    joined: list[tuple[int, int]] = []
    for number in numbers:
        first, last = max(number - AROUND_LINES, 1), min(number + AROUND_LINES, count)
        if joined and first <= joined[-1][1] + 1:
            first, _ = joined.pop()
        joined.append((first, last))
    return joined


def matches(checkout: Path, repository: str, revision: str, terms: list[str]) -> Matches:
    """Where permitted committed files use `terms`, in their lines or paths.

    A file that matches is shown or named, so that only a search for something too common is cut
    short. One that may hold a credential, or that cannot be read to know, is left out before
    anything is counted, and is said to be only for a whole word or its own path: a part of a word
    would let a secret be guessed letter by letter.
    """
    entries = tree(checkout, revision)
    allowed = {entry.path: entry for entry in entries if permitted(entry, (".",))}
    named, missing, _ = requested(terms, entries)
    reasons = {"source-omitted"} if missing or any(e.path not in allowed for e in named) else set()
    folded = [term.casefold() for term in terms]
    given, all_of_it = matching_lines(checkout, revision, terms)
    if not all_of_it:
        reasons.add("bound-reached")
    lines = {path: hit for path, hit in given.items() if path in allowed}
    by_name = {path for path in allowed if any(term in path.casefold() for term in folded)}
    for path in by_name:
        lines.setdefault(path, {})
    whole = re.compile(rf"(?<!\w)(?:{'|'.join(map(re.escape, terms))})(?!\w)", re.IGNORECASE)

    def rank(path: str) -> tuple[int, str]:
        said = "\n".join((path, *lines[path].values())).casefold()
        return -sum(term in said for term in folded), path

    ordered, clean = sorted(lines, key=rank), []
    for start in range(0, len(ordered), SCREENED_AT_ONCE):
        if len(clean) > MATCHED_LIMIT:
            break
        some = [allowed[path] for path in ordered[start : start + SCREENED_AT_ONCE]]
        for path, text, why in screened(checkout, some):
            if why is None:
                clean.append((path, text))
            elif path in by_name and why != "sensitive":
                clean.append((path, ""))  # a picture, say: its name matched, and nothing is shown
            elif path in by_name or any(whole.search(said) for said in lines[path].values()):
                reasons.add("bound-reached" if why == "large" else "source-omitted")
    if len(clean) > MATCHED_LIMIT:
        reasons.add("bound-reached")
    shown, files = fitted(
        [
            (Excerpt(repository, revision, path, 0, 0, text), sorted(lines[path]))
            for path, text in clean[:MATCHED_LIMIT]
        ],
        folded,
    )
    return Matches(tuple(shown), tuple(files), tuple(sorted(reasons)))


def fitted(
    matched: list[tuple[Excerpt, list[int]]], terms: list[str]
) -> tuple[list[Excerpt], list[str]]:
    """The passages that fit one answer, and the path of every file with more than is shown."""
    shown, files, room = [], [], PAGE_CHARS
    for file, numbers in matched:
        found = _shown(file, numbers, terms)
        fits = []
        for each in found[:FILE_PASSAGES]:
            if len(shown) + len(fits) == PASSAGE_LIMIT or len(each.text) > room:
                break
            room -= len(each.text)
            fits.append(each)
        shown += fits
        if len(fits) < len(found) or not found or len(numbers) == FILE_LINES:
            files.append(file.path)
    return shown, files


def screened(checkout: Path, entries: list[Entry]) -> list[tuple[str, str, str | None]]:
    """Each file's path, its text and why it is not to be shown: "large", "binary" or "sensitive"."""
    readable = [entry for entry in entries if entry.size <= FILE_BYTES]
    texts = dict(zip(readable, map(decode, contents(checkout, readable)), strict=True))
    said: list[tuple[str, str, str | None]] = []
    for entry in entries:
        text = texts.get(entry)
        if text is None:
            said.append((entry.path, "", "binary" if entry in texts else "large"))
        else:
            hidden = "sensitive" if SENSITIVE_TEXT.search(text) else None
            said.append((entry.path, "" if hidden else text, hidden))
    return said


def _shown(file: Excerpt, numbers: list[int], terms: list[str]) -> list[Excerpt]:
    """The passages of a file around these lines, each very long line cut to where a term is."""

    def cut(line: str) -> str:
        if len(line) <= LINE_CHARS:
            return line
        at = min((at for term in terms if (at := line.casefold().find(term)) >= 0), default=0)
        first = max(at - LINE_CHARS // 3, 0)
        last = first + LINE_CHARS
        return ("…" if first else "") + line[first:last] + ("…" if last < len(line) else "")

    lines = file.text.removesuffix("\n").split("\n") if file.text else []
    around = passages([number for number in numbers if number <= len(lines)], len(lines))
    return [
        replace(
            file,
            first_line=first,
            last_line=last,
            text="\n".join(map(cut, lines[first - 1 : last])),
        )
        for first, last in around
    ]


def search(
    checkout: Path,
    repository: str,
    revision: str,
    terms: list[str],
    paths: list[str],
    scope: Sequence[str],
) -> tuple[list[Excerpt], list[str]]:
    """Excerpts of the files `paths` name or whose text uses `terms`, and why any are missing."""
    entries = tree(checkout, revision)
    if len(entries) > FILE_LIMIT:
        return [], ["bound-reached"]
    named, missing, over = requested(paths, entries)
    reasons = ["bound-reached"] if over or len(terms) > TERM_LIMIT else []
    terms = terms[:TERM_LIMIT]
    if missing or not all(permitted(entry, scope) for entry in named):
        reasons.append("source-omitted")
    # Named files are read first, then the smallest, so that the total bound leaves out the fewest.
    smallest_first = sorted(entries, key=lambda entry: entry.size) if terms else ()
    wanted = dict.fromkeys([*named, *smallest_first])
    selected, over = within_bounds([entry for entry in wanted if permitted(entry, scope)])
    if over:
        reasons.append("bound-reached")
    names = "|".join(map(re.escape, terms))
    pattern = re.compile(rf"(?<!\w)(?:{names})(?!\w)") if terms else None
    matches, withheld = ranked(checkout, selected, named, pattern)
    reasons += withheld
    if len(matches) > EXCERPT_LIMIT:
        reasons.append("bound-reached")
    excerpts = []
    for path, text in matches[:EXCERPT_LIMIT]:
        if (found := window(text, pattern)) is None:
            reasons.append("bound-reached")
            continue
        excerpts.append(Excerpt(repository, revision, path, *found))
    return excerpts, reasons


def collect(root: Path, repository: str, thread: Thread, scope: Sequence[str]) -> Code:
    """Excerpts of one configured repository's committed source that bear on the thread.

    `scope` is the repository paths the caller approves, `.` for all of them. Every shortfall is a
    gap: nothing here says an issue is fixed, or that no code is involved.
    """

    def incomplete(reason: str) -> Code:
        return Code((), (Gap("code", repository, reason),))

    try:
        repositories = configured_repositories(root)
    except PreviewError:
        return incomplete("unverified-repository")
    if repository.casefold() not in repositories:
        return incomplete("unverified-repository")
    repository, checkout = repositories[repository.casefold()]
    revision = published_revision(checkout, repository)
    if revision is None:
        return incomplete("unverified-revision")
    try:
        excerpts, reasons = search(checkout, repository, revision, *mentions(thread), scope)
    except PreviewError:
        return incomplete("revision-unavailable")
    if not excerpts and not reasons:
        reasons = ["no-match"]
    gaps = tuple(Gap("code", repository, reason) for reason in dict.fromkeys(reasons))
    return Code(tuple(excerpts), gaps, revision)


def investigate(root: Path, repository: str, number: int) -> tuple[triage_evidence.Evidence, Code]:
    """One issue's evidence and code, confirmed unchanged and still eligible after collection."""
    evidence = triage_evidence.collect(root, repository, number)
    # The excerpts stay in this process, so the whole repository is in scope; sensitive files are not.
    code = collect(root, repository, evidence.thread, (".",))
    # The issue is checked last, as close to the handoff as possible.
    revalidate(root, repository, code)
    triage_evidence.revalidate(root, repository, number, evidence)
    return evidence, code


def revalidate(root: Path, repository: str, code: Code) -> None:
    """Refuse the handoff once the default branch is no longer at the revision that was searched."""
    if code.revision is None:
        return
    repository, checkout = selected_repository(configured_repositories(root), repository)
    if published_revision(checkout, repository) != code.revision:
        raise PreviewError(
            f"the default branch of {repository} moved or could not be confirmed, so this "
            "investigation is discarded — fetch the repository and run triage-one again"
        )
