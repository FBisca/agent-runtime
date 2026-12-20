"""What an implementer's shell command may do without a person: allowed, refused, or left to someone.

The rules prove a command safe or they do not allow it. They read only plain words, so a command that holds
anything a shell would expand is never allowed, whatever it looks like. `hooks/pre_tool_use.py` reads commands
the other way round: it looks for things to refuse and skips what it does not know, so it cannot carry an allow.
"""

import os
import re
import shlex
import subprocess
from collections.abc import Callable
from itertools import chain
from typing import NamedTuple

# Who answers the prompt: the rules allow or refuse it, or leave it to the run's Lead, or to a person alone.
ALLOW, REFUSE, LEAD, PERSON = "allow", "refuse", "lead", "person"
# Why the rules left a command to someone, by rule, in words for whoever reads the request.
LEFT = {
    "unknown": "no rule covers this program",
    "names-outside": "it names a path, or runs in a folder, outside the ticket's worktree and temporary folder",
    "read-outside": "it reads outside the ticket's worktree and temporary folder",
    "delete-outside": "it deletes outside the ticket's worktree and temporary folder",
    "delete-own-folder": "it deletes the ticket's worktree or temporary folder itself",
    "delete-git": "it deletes inside a `.git`",
    "delete-unproven": "the rules cannot prove what this delete removes",
    "push-elsewhere": "it overwrites or deletes something on a remote other than the ticket's own branch",
    "push-unproven": "it is a force push with an option the rules do not know",
    "push-unread": "it looks like a force push, in a form the rules do not read",
    "reset-git-options": "it points git at another folder or changes git's configuration",
    "reset-elsewhere": "it resets a checkout other than the ticket's worktree",
    "reset-other-branch": "the ticket's own branch is not checked out",
    "reset-unproven": "the rules cannot prove that this reset keeps every file",
}


class Place(NamedTuple):
    """Where a command runs and what belongs to its ticket."""

    worktree: str
    branch: str | None
    temporary: str | None  # the session's own temporary folder, when its harness has one
    cwd: str
    remote: str | None  # the name of the run's remote, when its ledger has one


class Verdict(NamedTuple):
    """`rule` and `programs` go to the run's log, so neither may carry any of the command's arguments."""

    kind: str
    rule: str
    programs: tuple = ()
    reason: str = ""


# One piece of a command as bash and zsh both read it: blanks, a separator, a quoted text with nothing to expand
# in it, or plain characters. Anything else (a variable, a glob, a redirect, a lone `&`) matches no piece. No shell
# gives a character beyond ASCII a meaning, but one that cannot be printed (a no-break space) hides from a reader.
# With `rcquotes` zsh reads the two quotes in `'a''b'` as one that belongs to the word.
PIECE = re.compile(
    r"""(?P<blank>[ \t]+)|(?P<separator>\n|&&|\|\||[;|])"""
    r"""|'(?P<single>[^'\0]*)'(?!')|"(?P<double>[^"$`\\!\0]*)"|(?P<plain>(?:[A-Za-z0-9_@%+=:,./~-]|[^\x00-\x7f])+)"""
)
EXPANDS = re.compile(r"^[~=]|[=:][~=]")  # `~` is a home folder here, and zsh reads `=ls` as a path
RESERVED = frozenset(
    "if then elif else fi for foreach while until repeat do done end case esac select function time coproc".split()
)

# What stands where no piece matches, as a refusal names it. The first that matches wins.
UNREAD = (
    (r"\$\(|`", "a command substitution"),
    (r"[<>]\(", "a process substitution"),
    (r"\$", "a variable"),
    (r"<<", "a heredoc"),
    (r"[<>]", "a redirect"),
    (r"[*?]", "a glob"),
    (r"[\[\]]", "a glob or a test in brackets"),
    (r"[{}]", "a brace"),
    (r"&", "a background `&`"),
    (r"[()]", "a subshell"),
    (r"\\", "a backslash"),
    (r"['\"]", "a quote it cannot match up"),
    (r"!", "a `!`"),
    (r"#", "a comment"),
)


class Unreadable(Exception):
    """Some of a command is not plain. The text names what, never quoting an argument."""


def unread(command, at):
    """What the reader met at a place where no piece matches. Inside a double quote it is what the quote holds."""
    if command[at] == '"':
        held = re.compile(r'[^"$`\\!]*([$`\\!])').match(command, at + 1)
        at = held.start(1) if held else at
    for pattern, what in UNREAD:
        if re.compile(pattern).match(command, at):
            return what
    return "a character it does not know (%s)" % ascii(command[at])


def steps(command):
    """The words of each step of a command. `Unreadable` when some of it is not plain."""
    found, step, word, joined, at = [], [], None, False, 0
    while at < len(command):
        piece = PIECE.match(command, at)
        if not piece:
            raise Unreadable(unread(command, at))
        at, kind, text = piece.end(), piece.lastgroup, piece[piece.lastindex or 0]
        if kind in ("single", "double", "plain"):
            if kind == "plain":
                check_plain(text, starts=not word)
            word = (word or "") + text
            continue
        if word is not None:
            step.append(program(word) if not step else word)
            word = None
        if kind == "separator":
            if step:
                found.append(step)
            elif text != "\n":
                raise Unreadable("an operator with no command before it")
            joined = text in ("&&", "||", "|") or (joined and not step)
            step = []
    if word is not None:
        step.append(program(word) if not step else word)
    if step:
        found.append(step)
    elif joined:
        raise Unreadable("an operator with no command after it")
    if not found:
        raise Unreadable("an empty command line")
    return found


def check_plain(text, starts):
    """Refuse unquoted text that is not what it looks like. `starts` says whether nothing precedes it in its word."""
    hidden = next((c for c in text if not c.isprintable()), None)
    if hidden:
        raise Unreadable("a character that does not show (%s)" % ascii(hidden))
    if EXPANDS.search(text if starts else "." + text):
        raise Unreadable("a home folder or path the shell fills in (`~` or `=`)")


def program(word):
    """A step's first word, which must be a program's name."""
    if word in RESERVED:
        raise Unreadable("a loop, a condition or another shell keyword (`%s`)" % word)
    if "=" in word:
        raise Unreadable("a variable set in front of a command")
    if not word:
        raise Unreadable("a command with an empty name")
    return word


def stat_of(path, follow=False):
    """What the filesystem knows a path's thing by, or None when nothing is there."""
    try:
        found = os.stat(path, follow_symlinks=follow)
    except OSError:
        return None
    return found.st_dev, found.st_ino


def same(one, other):
    """Whether two paths name one thing, also when the filesystem has several spellings for a name."""
    return one == other or (stat_of(one) is not None and stat_of(one) == stat_of(other))


def is_git(path):
    """Whether a path is its folder's `.git`, or the folder a `.git` beside it links to."""
    git = os.path.join(os.path.dirname(path), ".git")
    return same(path, git) or (
        stat_of(path) is not None and stat_of(path) == stat_of(git, follow=True)
    )


def ancestry(path):
    """The path and every folder above it."""
    found = [path]
    while os.path.dirname(path) != path:
        path = os.path.dirname(path)
        found.append(path)
    return found


def walk(path):
    """(the absolute path of the thing `rm` would remove, every path the system passes on the way to it).

    Each folder on the way is resolved, and a last name that is a link stays the link; a trailing slash makes the
    system follow it. The way counts as well as its end: a link can enter a `.git` that the end no longer shows."""
    here, passed, names, links = "/", [], path.split("/")[::-1], 0
    while names:
        name = names.pop()
        if name in ("", "."):
            continue
        if name == "..":
            here = os.path.dirname(here)
            continue
        found = os.path.join(here, name)
        passed.append(found)
        if not names or not os.path.islink(found):
            here = found
            continue
        links += 1
        if links > 40:
            raise OSError("too many links on the way to a target")
        target = os.readlink(found)
        here = "/" if target.startswith("/") else here
        names += target.split("/")[::-1]
    return here, passed


def own_folders(place):
    """The ticket's folders. One that has become a link keeps the link's own path, so what it points at is not below
    it and stays outside."""
    folders = [f.rstrip("/") for f in (place.worktree, place.temporary) if f and os.path.isabs(f)]
    return [walk(f)[0] for f in folders if f]


def off_limits(word, place):
    """Why only a person may allow deleting this target, or None."""
    target, passed = walk(os.path.join(place.cwd, word))
    folders = own_folders(place)
    if any(same(target, part) for folder in folders for part in ancestry(folder)):
        return "delete-own-folder"
    above = ancestry(target)
    if not any(folder in above for folder in folders):
        return "delete-outside"
    if any(is_git(part) for part in (*above, *passed)):
        return "delete-git"
    return None


DELETE_OPTION = re.compile(r"-[rRfvdiI]+|--(?:recursive|force|verbose|dir)")


def judge_delete(args, place):
    words, known = list(args), True
    while words and words[0].startswith("-"):
        option = words.pop(0)
        if option == "--":
            break
        known = known and bool(DELETE_OPTION.fullmatch(option))
    else:  # no `--`: GNU reads an option after a target, BSD reads a file of that name
        known = known and not any(word.startswith("-") for word in words)
    for word in words:
        rule = off_limits(word, place)
        if rule:
            return PERSON, rule, ""
    # With extended globs zsh reads `a~b` as a pattern, so the name judged may not be the one deleted.
    if not words or not known or any("~" in word for word in words):
        return LEAD, "delete-unproven", ""
    return ALLOW, "delete-inside", ""


GIT_VALUE_OPTIONS = {
    "-C",
    "-c",
    "--git-dir",
    "--work-tree",
    "--namespace",
    "--config-env",
    "--attr-source",
    "--super-prefix",
}
RESET_KEEPS = {"--soft", "--mixed", "-q", "--quiet"}
HARD_RESET = (
    "git reset --hard throws away uncommitted work. Run `git reset --soft <commit>` to move the branch and keep "
    "every file, or restore single files by name with `git restore <file>`."
)


def subcommand(args):
    """(whether options come before it, git's subcommand, the words after it)."""
    at = 0
    while at < len(args) and args[at].startswith("-"):
        at += 2 if args[at] in GIT_VALUE_OPTIONS else 1
    return at > 0, args[at] if at < len(args) else None, args[at + 1 :]


def checked_out(cwd):
    """(the top folder, the full ref of the branch) of the checkout git finds from `cwd`; a detached HEAD has the
    ref `HEAD`, and no checkout at all is (None, None)."""
    done = subprocess.run(
        ["git", "-C", cwd, "rev-parse", "--show-toplevel", "--symbolic-full-name", "HEAD"],
        capture_output=True,
        text=True,
        timeout=5,
    )
    lines = done.stdout.splitlines()
    return (lines[0], lines[1]) if done.returncode == 0 and len(lines) == 2 else (None, None)


def in_worktree(top, place):
    """Whether the checkout git found is the ticket's own."""
    return bool(top) and os.path.realpath(top) == os.path.realpath(place.worktree)


def configured(cwd, key):
    """Every value git holds for a key as seen from `cwd`, the one that wins last. Git says 1 for a key nobody set;
    any other failure is an error, never an empty answer."""
    done = subprocess.run(
        ["git", "-C", cwd, "config", "--get-all", key], capture_output=True, text=True, timeout=5
    )
    if done.returncode not in (0, 1):
        raise OSError("git cannot read its configuration")
    return done.stdout.splitlines()


def full_name(cwd, name):
    """The full ref a name stands for, or "" when it stands for none, for several, or for a bare commit."""
    done = subprocess.run(
        ["git", "-C", cwd, "rev-parse", "--verify", "--quiet", "--symbolic-full-name", name],
        capture_output=True,
        text=True,
        timeout=5,
    )
    return done.stdout.strip() if done.returncode == 0 else ""


class Git(NamedTuple):
    """What the rules ask git about the checkout it finds from a folder."""

    checkout: Callable = checked_out
    config: Callable = configured
    full_name: Callable = full_name


LEASE = "--force-with-lease"
# Options that change neither which refs a push writes nor whether it forces, and the ones that switch off what would.
PUSH_SAME = re.compile(
    r"-[46qvunf]+|--(?:no-)?(?:force|force-if-includes|quiet|verbose|set-upstream|dry-run|porcelain|progress|atomic"
    r"|thin|verify|signed|ipv4|ipv6)|--signed=[a-z-]+|--no-(?:all|branches|mirror|delete|tags|prune|follow-tags"
    r"|recurse-submodules)|--recurse-submodules=(?:no|check)"
)
# Options that name no other ref either, but the remote can act on them, or they concern the lease. They keep a
# push from being allowed, not a plain force from its refusal.
PUSH_OTHER = re.compile(
    r"-[46qvunf]*o.*|--(?:no-)?(?:push-option|receive-pack|exec|repo|force-with-lease)(?:=.*)?",
    re.S,
)
PUSH_VALUE = re.compile(
    r"-[46qvunfd]*o|--(?:push-option|receive-pack|exec|repo)"
)  # the next word is its value
OVERWRITES = ("--force", LEASE, "--mirror", "--delete", "--prune")
PLAIN_FORCE = (
    "A plain force overwrites the branch even when someone else has pushed to it since, and it cancels a lease "
    "beside it. Run `%s`, without `--force`, `-f` or a `+`."
)
MORE_REFS = "Git's configuration makes this push write more than the ticket's branch. Run `%s`."
SHORT_NAME = "Git can take the short name after the colon for a tag on the remote. Run `%s`, which spells the branch out."
RECURSION_SET = {"--no-recurse-submodules", "--recurse-submodules=no", "--recurse-submodules=check"}
OWN, SHORT, ELSEWHERE = "own", "short", "elsewhere"


def destination(refspec, place, git):
    """What a refspec writes: the ticket's branch alone (`OWN`), that name for git to complete (`SHORT`), or anything
    else."""
    source, colon, target = refspec.removeprefix("+").partition(":")
    if not source or not place.branch:
        return ELSEWHERE
    own = "refs/heads/" + place.branch
    if colon and target == own:
        return OWN
    if source.startswith("-") or (target if colon else source) not in (place.branch, own):
        return ELSEWHERE
    ref = git.full_name(place.cwd, source)
    if colon:
        # The remote's refs decide first, so the name can be a tag's. Without one it goes beside its source.
        return SHORT if ref.startswith("refs/heads/") else ELSEWHERE
    # A name alone stands for the ref that carries it here, and git sends that ref's full name. Its configuration may
    # name another destination: the branch's upstream, which is the run's base.
    moved = git.config(place.cwd, "push.default")[-1:] in (["upstream"], ["tracking"])
    moved = moved or bool(git.config(place.cwd, "remote.%s.push" % place.remote))
    return OWN if ref == own and not moved else ELSEWHERE


def push_words(args):
    """(the options, the names) of a push. Git takes options after the names too. An option's value is attached to it."""
    flags, names, rest = [], [], list(args)
    while rest:
        word = rest.pop(0)
        if word == "--":
            return flags, names + rest
        if rest and PUSH_VALUE.fullmatch(word):
            word += ("=" if word.startswith("--") else "") + rest.pop(0)
        (flags if word.startswith("-") else names).append(word)
    return flags, names


def is_on(values, off=("false", "no", "off", "0")):
    """Whether the value that wins switches a key on, as a key without a value also does."""
    return bool(values) and values[-1].lower() not in off


def switches(flags, place, git):
    """The options that keep git's configuration from adding other refs or repositories to this push."""
    found = []
    if "--no-follow-tags" not in flags and is_on(git.config(place.cwd, "push.followTags")):
        found.append("--no-follow-tags")
    recursion = git.config(place.cwd, "push.recurseSubmodules")
    recurses = is_on(recursion, ("false", "no", "off", "0", "check"))
    if not RECURSION_SET.intersection(flags) and (
        recurses or is_on(git.config(place.cwd, "submodule.recurse"))
    ):
        found.append("--no-recurse-submodules")
    return found


def leased_push(flags, leased, off, remote, refspec, branch):
    """The same push, forced only by a lease, with `off` added and its destination spelled out. Every other option
    stays, a `--dry-run` or an expected value above all: the way out must not do more than the command it replaces."""
    kept = [] if leased else [LEASE]
    for flag in flags:
        if not flag.startswith("--"):
            letters, value, rest = flag[1:].partition("o")
            cluster = letters.replace("f", "") + value + rest
            kept += ["-" + cluster] if cluster else []
        elif flag in leased or not flag.startswith(("--force-with", "--no-force-with")):
            kept += [flag] if flag != "--force" else []
    source, colon, _target = refspec.removeprefix("+").partition(":")
    full = source + colon + ("refs/heads/" + branch if colon else "")
    return shlex.join(["git", "push", *kept, *off, remote, full])


def overwriting(flags, names):
    """(whether a push forces without a lease, whether it overwrites or deletes anything at all)."""
    refspecs = names[1:]
    long = [flag.partition("=")[0] for flag in flags if flag.startswith("--")]
    short = "".join(flag[1:].partition("o")[0] for flag in flags if not flag.startswith("--"))
    deletes = "d" in short or any(refspec.startswith((":", "+:")) for refspec in refspecs)
    plain = "f" in short or "--force" in long or any(r.startswith("+") for r in refspecs)
    # git also takes the start of a long option for the whole
    spelled = any(o.startswith(name) for name in long for o in OVERWRITES)
    return plain, deletes or plain or spelled


def judge_push(options, args, place, git):
    """A deletion and a mirror overwrite the remote as a force does."""
    flags, names = push_words(args)
    remote, refspecs = names[0] if names else "", names[1:]
    plain, overwrites = overwriting(flags, names)
    if not overwrites:
        return LEAD, "unknown", ""
    if options or not remote or remote != place.remote or len(refspecs) != 1:
        return PERSON, "push-elsewhere", ""
    if not in_worktree(git.checkout(place.cwd)[0], place):
        return PERSON, "push-elsewhere", ""
    aim = destination(refspecs[0], place, git)
    if aim == ELSEWHERE:
        return PERSON, "push-elsewhere", ""
    leases = {"%s=%s" % (LEASE, n) for n in (place.branch, "refs/heads/" + place.branch)}
    leased = [f for f in flags if f == LEASE or f in leases or f.rpartition(":")[0] in leases]
    others = [f for f in flags if f not in leased and not PUSH_SAME.fullmatch(f)]
    if any(not (plain and PUSH_OTHER.fullmatch(flag)) for flag in others):
        return PERSON, "push-unproven", ""
    off = switches(flags, place, git)
    way_out = leased_push(flags, leased, off, remote, refspecs[0], place.branch)
    if plain:
        return REFUSE, "push-plain-force", PLAIN_FORCE % way_out
    if off:
        return REFUSE, "push-more-refs", MORE_REFS % way_out
    if aim == SHORT:
        return REFUSE, "push-short-name", SHORT_NAME % way_out
    return ALLOW, "push-leased", ""  # what is left of the overwriting options is the lease


def judge_git(args, place, git):
    options, name, rest = subcommand(args)
    if name == "push":
        return judge_push(options, rest, place, git)
    if name != "reset":
        return LEAD, "unknown", ""
    flags = [w for w in (rest[: rest.index("--")] if "--" in rest else rest) if w[:1] == "-"]
    if any(len(flag) > 3 and "--hard".startswith(flag) for flag in flags):  # git takes `--har` too
        return REFUSE, "reset-hard", HARD_RESET
    if options:  # they point git at another folder or change its configuration
        return PERSON, "reset-git-options", ""
    if not RESET_KEEPS.issuperset(flags):
        return LEAD, "reset-unproven", ""
    top, ref = git.checkout(place.cwd)
    if not in_worktree(top, place):
        return PERSON, "reset-elsewhere", ""
    if not place.branch or ref != "refs/heads/" + place.branch:
        return LEAD, "reset-other-branch", ""
    return ALLOW, "reset-keeps-files", ""


SHELLS = frozenset("sh bash zsh dash ksh fish".split())
# Programs whose arguments are another command.
WRAPPERS = frozenset(
    "env sudo doas command builtin exec eval nohup nice timeout gtimeout xargs parallel stdbuf setsid caffeinate "
    "watch".split()
)
FILTER = "rtk"  # it shortens the output of the command behind it and runs that command as it stands
FILTER_WRAPPERS = frozenset("bypass proxy run err test summary".split())
PLAIN = (
    "Run the inner command on its own, with plain paths: one command, written out, without variables, substitutions, "
    "globs, redirects, heredocs, loops or wrappers."
)
UNREADABLE = (
    "The permission rules could not read %s in this command, so they cannot judge it. " + PLAIN
)
WRAPPED = "`%s` hides another command, which the permission rules could not read. " + PLAIN
JOINED = (
    "This line joins several commands, and `%s` is not a step the permission rules allow in one. Run each step as its "
    "own command."
)


def wrapper(step):
    """The name of the wrapper this step hides another command in, or None."""
    name, args = os.path.basename(step[0]), step[1:]
    if name == FILTER and args:
        return "%s %s" % (name, args[0]) if args[0] in FILTER_WRAPPERS else wrapper(args)
    if name in SHELLS:
        hides = any(re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", arg) for arg in args)
    elif name == "find":
        hides = any(arg in ("-exec", "-execdir", "-ok", "-okdir") for arg in args)
    else:
        hides = name in WRAPPERS and bool(args)
    return name if hides else None


HARMLESS = frozenset({"ls", "pwd", "echo"})
HARMLESS_GIT = frozenset({"add", "commit", "status", "diff", "log", "show"})


def unfiltered(step):
    """The step without the output filter, when a command these rules know stands behind it."""
    known = len(step) > 1 and step[0] == FILTER and step[1] in HARMLESS | {"rm", "git"}
    return step[1:] if known else step


def is_harmless(name, args):
    """Whether a step is on the short list: it moves no branch and no folder, and deletes nothing."""
    if name != "git":
        return name in HARMLESS
    options, command, rest = subcommand(args)
    # `--output` makes git write a file anywhere, and git takes the start of an option for the whole.
    writes = any(len(w) > 2 and "--output".startswith(w.partition("=")[0]) for w in rest)
    return not options and command in HARMLESS_GIT and not writes


# The letters of git's options that take a value, by command: those whose value names a file to read, and the others.
# The first of them ends a cluster of letters.
LETTERS = {
    "commit": ("Ft", "mcCUSu"),
    **dict.fromkeys(("diff", "log", "show"), ("O", "SGlLnIMCBXU")),
}
FILES = ("--file", "--template", "--pathspec-from-file")
# Every other option of `git commit` whose value may be the next word.
COMMIT_TEXT_LETTERS = "mcCU"
COMMIT_TEXTS = (
    "--message",
    "--author",
    "--date",
    "--trailer",
    "--fixup",
    "--squash",
    "--cleanup",
    "--reuse-message",
    "--reedit-message",
    "--unified",
    "--inter-hunk-context",
)


def names(options, word):
    """Whether a word is one of these long options. Git takes the start of one for the whole."""
    name = word.partition("=")[0]
    return len(name) > 2 and any(option.startswith(name) for option in options)


def cluster(word, letters):
    """(the first letter of a cluster that takes a value, the value attached to it)."""
    for at, letter in enumerate(word[1:], 2):
        if letter in "".join(letters):
            return letter, word[at:]
    return "", ""


def without_texts(args):
    """The words of a `git commit` without its message and other texts, which are free to look like paths."""
    kept, rest = [], list(args)
    while rest:
        word = rest.pop(0)
        if word == "--":
            return kept + rest
        if word.startswith("--"):
            file, text = names(FILES, word), names(COMMIT_TEXTS, word)
            attached = "=" in word
        else:
            letter, value = cluster(word, LETTERS["commit"]) if word.startswith("-") else ("", "")
            file, text = letter and letter in "Ft", letter and letter in COMMIT_TEXT_LETTERS
            attached = bool(value)
        following = rest[:1] if (file or text) and not attached else []
        del rest[: len(following)]
        kept += [] if text else [word, *following]
    return kept


def readings(word, letters):
    """Every path git could take from one word, whatever stands before it.

    Most commands have too many options to know which of them takes the next word as its value, so no word is skipped
    and none is read in one way only: as it stands, and as an option with a file attached."""
    found = [word]
    if word.startswith("--"):
        found += [word.partition("=")[2]] if names(FILES, word) else []
    elif word.startswith("-"):
        letter, value = cluster(word, letters)
        found += [value] if letter and letter in letters[0] else []
    # git drops this prefix from a file an option names, but not from other paths
    return found + [path.removeprefix(":(optional)") for path in found]


def outside(paths, place):
    """Whether a path, or the folder the command runs in, leads outside the ticket's folders."""
    folders = set(own_folders(place))
    targets = (os.path.realpath(os.path.join(place.cwd, path)) for path in chain((".",), paths))
    return any(not folders & set(ancestry(target)) for target in targets)


def reads_outside(name, args, place):
    """Whether a harmless command could read outside the ticket's folders: there, or through a path or link to there."""
    if name in ("pwd", "echo"):
        return False
    command = args[0] if name == "git" else name
    words = without_texts(args) if command == "commit" else args
    paths = [path for word in words for path in readings(word, LETTERS.get(command, ("", "")))]
    return outside(paths, place)


# An address on another host, as far as its path and query go. `file://` names a file here, whatever host it gives.
URL = re.compile(
    r"[a-z][a-z0-9+.-]{0,20}(?<!file)://(?![/.~])[\w.~%:@-]+(?:[/?#][\w.~%/?&=+#@-]*)?", re.I
)
NOT_IN_A_NAME = re.compile(r"[^\w./-]")  # a path can begin after any of these, and end before it
IN_A_NAME = re.compile(r"[\w.-]")
ATTACHED = re.compile(r"-[A-Za-z0-9]+")  # a short option, and perhaps its value
LONGEST_PATH, LONGEST_NAME = 4096, 255  # no system takes longer ones


def readable_as_paths(word):
    """Every text in a word that a program could take for a path, the word itself first. From each place where one can
    begin it runs to the next character no plain name holds, and as far as a path can be long."""
    yield word
    text = URL.sub(" ", word)
    option = ATTACHED.match(text)
    for start in range(2, option.end() + 1) if option else ():
        yield text[start : start + LONGEST_PATH]
    name_ends = len(text)
    for found in reversed([None, *NOT_IN_A_NAME.finditer(text)]):
        start = found.end() if found else 0
        for end in {name_ends, len(text)}:
            yield text[start : min(end, start + LONGEST_PATH)]
        name_ends = found.start() if found else 0


class Folders:
    """What the rules look up in the folders a text could lead through, each thing once."""

    def __init__(self, cwd):
        self.cwd, self.there, self.linked = cwd, {}, {}

    def has(self, path, name):
        """Whether a name is in the folder at `path`."""
        if len(name) > LONGEST_NAME:
            return False
        found = os.path.join(path, name)
        if found not in self.there:
            self.there[found] = os.path.lexists(os.path.join(self.cwd, found))
        return self.there[found]

    def links(self, path):
        """The names of the links in the folder at `path`."""
        if path not in self.linked:
            try:
                with os.scandir(os.path.join(self.cwd, path)) as entries:
                    self.linked[path] = [entry.name for entry in entries if entry.is_symlink()]
            except OSError:
                self.linked[path] = []
        return self.linked[path]

    def reached(self, text):
        """Each place a text could lead to, as far as the filesystem has a say: below a name that is not there, a path
        stays where it is. A name may end before its part of the text does, and its folder says which names there are."""
        here = "/" if text.startswith("/") else ""
        for part in text.split("/"):
            for name in self.links(here) if part else ():
                if part.startswith(name) and not IN_A_NAME.match(part, len(name)):
                    yield os.path.join(here, name)
            if not self.has(here, part):
                yield os.path.join(here, part[:LONGEST_NAME])
                return
            here = os.path.join(here, part)
        yield here


def names_outside(args, place):
    """Whether a command the rules do not know names a path outside the ticket's folders.

    Nothing says which of its words are paths, so every part of a word that could be one counts: after an option, in a
    list, inside a quoted text. A part that only looks like one costs a person's answer, never a wrong allow."""
    folders = Folders(place.cwd)

    def places():
        for text in (text for word in args for text in readable_as_paths(word)):
            if text.startswith("~"):
                yield "/"  # somebody's home folder
            if ".." in text:
                yield text  # it can lead back out of a name that is not there
            yield from folders.reached(text)

    return outside(places(), place)


BETWEEN_WORDS = re.compile(r"[\s'\"(),\[\]{};|&<>`\\]+")


def forces_push(step):
    """Whether a step could be a force push in a form `judge_git` does not read: git by another name or path, behind
    another program, inside a quoted text or an alias. What only looks like one costs a person's answer.

    The step's own words are one reading, with each option's value in its place. Inside a text nothing says which word
    is a value, so there every word is taken for an option or a ref of its own."""
    words = pushed(step)
    loose = pushed(BETWEEN_WORDS.split(" ".join(step)))
    flags = [word for word in loose if word.startswith("-")]
    others = [word for word in loose if not word.startswith("-")]
    return overwriting(*push_words(words))[1] or overwriting(flags, ["", *others])[1]


def pushed(words):
    """The words after the first one that has git push."""
    last = [re.split(r"[/=]", word)[-1].lower() for word in words]
    git = next((at for at, name in enumerate(last) if name.startswith("git")), len(words))
    pushes = ("push", "send-pack", "git-push", "git-send-pack")
    return words[
        next((at for at in range(git, len(words)) if last[at] in pushes), len(words)) + 1 :
    ]


def judge_step(step, place, git):
    """(kind, rule, reason) for one step, whether it stands alone or in a line."""
    kind, rule, reason = judge_program(step, place, git)
    if kind == LEAD and forces_push(step):
        return PERSON, "push-unread", ""
    if kind == LEAD and names_outside(unfiltered(step)[1:], place):
        return PERSON, "names-outside", ""
    return kind, rule, reason


def judge_program(step, place, git):
    name, *args = unfiltered(step)
    if is_harmless(name, args):
        outside = reads_outside(name, args, place)
        return (PERSON, "read-outside", "") if outside else (ALLOW, "harmless", "")
    if name == "rm":
        return judge_delete(args, place)
    if name == "git":
        return judge_git(args, place, git)
    return LEAD, "unknown", ""


def judge(command, place, git=Git()):
    """The verdict on one command.

    A line is judged as a whole before any of it runs, so it is allowed only when no step can change what a later
    one means: the harmless steps and the ones the rules allow make no link and move no branch or folder."""
    try:
        found = steps(command)
    except Unreadable as error:
        return Verdict(REFUSE, "unreadable", (), UNREADABLE % error)
    programs = tuple(os.path.basename(unfiltered(step)[0]) for step in found)
    hidden = next(filter(None, map(wrapper, found)), None)
    if hidden:  # wherever it stands: the line cannot be read whole
        return Verdict(REFUSE, "wrapper", programs, WRAPPED % hidden)
    for step in found:
        kind, rule, reason = judge_step(step, place, git)
        if len(found) > 1 and kind != ALLOW:
            named = (JOINED % shlex.join(step) + " " + reason).rstrip()
            return Verdict(REFUSE, "joined", programs, named)
    return Verdict(kind, rule if len(found) == 1 else "joined", programs, reason)
