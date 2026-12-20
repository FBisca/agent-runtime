"""What an implementer's shell command may do without a person: allowed, refused, or left to someone.

The rules prove a command safe or they do not allow it. They read only plain words, so a command that holds
anything a shell would expand is never allowed, whatever it looks like. `hooks/pre_tool_use.py` reads commands
the other way round: it looks for things to refuse and skips what it does not know, so it cannot carry an allow.
"""

import os
import re
import subprocess
from typing import NamedTuple

# Who answers the prompt: the rules allow or refuse it, or leave it to the run's Lead, or to a person alone.
ALLOW, REFUSE, LEAD, PERSON = "allow", "refuse", "lead", "person"


class Place(NamedTuple):
    """Where a command runs and what belongs to its ticket."""

    worktree: str
    branch: str | None
    temporary: str | None  # the session's own temporary folder, when its harness has one
    cwd: str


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


def steps(command):
    """The words of each step of a command, or None when some of it is not plain."""
    found, step, word, joined, at = [], [], None, False, 0
    while at < len(command):
        piece = PIECE.match(command, at)
        if not piece:
            return None
        at, kind, text = piece.end(), piece.lastgroup, piece[piece.lastindex or 0]
        if kind in ("single", "double", "plain"):
            if kind == "plain" and (
                not text.isprintable() or EXPANDS.search("." + text if word else text)
            ):
                return None
            word = (word or "") + text
            continue
        if word is not None:
            step.append(word)
            word = None
        if kind == "separator":
            if step:
                found.append(step)
            elif text != "\n":
                return None  # an operator with nothing before it
            joined = text in ("&&", "||", "|") or (joined and not step)
            step = []
    if word is not None:
        step.append(word)
    if step:
        found.append(step)
    elif joined:
        return None  # an operator with nothing after it
    if any(not s[0] or "=" in s[0] or s[0] in RESERVED for s in found):
        return None  # the first word is no program: it sets a variable or opens a loop
    return found or None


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


def judge_git(args, place, checkout):
    options, name, rest = subcommand(args)
    if name != "reset":
        return LEAD, "unknown", ""
    flags = [w for w in (rest[: rest.index("--")] if "--" in rest else rest) if w[:1] == "-"]
    if any(len(flag) > 3 and "--hard".startswith(flag) for flag in flags):  # git takes `--har` too
        return REFUSE, "reset-hard", HARD_RESET
    if options:  # they point git at another folder or change its configuration
        return PERSON, "reset-git-options", ""
    if not RESET_KEEPS.issuperset(flags):
        return LEAD, "reset-unproven", ""
    top, ref = checkout(place.cwd)
    if not top or os.path.realpath(top) != os.path.realpath(place.worktree):
        return PERSON, "reset-elsewhere", ""
    if not place.branch or ref != "refs/heads/" + place.branch:
        return LEAD, "reset-other-branch", ""
    return ALLOW, "reset-keeps-files", ""


def judge(command, place, checkout=checked_out):
    """The verdict on one command. `checkout` answers for the checkout git finds from a folder."""
    found = steps(command)
    if found is None:
        return Verdict(PERSON, "unreadable")
    programs = tuple(os.path.basename(step[0]) for step in found)
    if len(found) > 1:
        return Verdict(PERSON, "joined", programs)
    program, *args = found[0]
    if program == "rm":
        kind, rule, reason = judge_delete(args, place)
    elif program == "git":
        kind, rule, reason = judge_git(args, place, checkout)
    else:
        kind, rule, reason = LEAD, "unknown", ""
    return Verdict(kind, rule, programs, reason)
