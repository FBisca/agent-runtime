"""The repo config, `<repo>/.orchestrate/config.yaml`: where plans live, how they archive, its check tiers, the CI
checks its verdict ignores, its rulebook and its playbook. A plans repository's config holds only `repos`: the code
repository each of its folders of plans belongs to.

Only these nodes are read. A missing file means the defaults; reading never creates anything."""

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

CONFIG_PATH = Path(".orchestrate") / "config.yaml"
ARCHIVE_MODES = ("promote", "discard")
# node -> its keys: the whole accepted shape, so an unknown key is refused by its dotted path.
NODES = {
    "plans": ("dir",),
    "archive": ("mode",),
    "checks": ("fast", "affected", "full"),
    "tests": ("patterns",),
    "worktree": ("setup",),
    "ci": ("ignore",),
}
SCALARS = ("rulebook", "playbook")
# A plans repository's node: folder name -> the code repository's path. It is the whole of such a config.
REPOS = "repos"  # a key whose value is one path: repo-relative, or absolute
# file-name globs that mark a test file; a directory named `tests` marks one whatever these say
DEFAULT_TEST_PATTERNS = ("test_*", "*_test.*", "*.test.*", "*.spec.*")
# the placeholders `checks.affected` may name: the run's base ref and the ticket's paths
AFFECTED_PLACEHOLDERS = ("base", "paths")
FULL_KEYS = ("run",)
PLACEHOLDER = re.compile(r"\{([^{}]*)\}")


class ConfigError(ValueError):
    """The repo config is refused; key/position metadata lets callers avoid raw diagnostics."""

    def __init__(self, *args, dotted=None, position=None):
        super().__init__(*args)
        self.dotted = dotted
        self.position = position


@dataclass(frozen=True)
class Checks:
    """The declared check tiers; each is optional, and `None` means the repo did not declare it."""

    fast: str | None
    affected: str | None
    full_run: str | None


@dataclass(frozen=True)
class RepoConfig:
    plans_dir: Path
    archive_mode: str
    checks: Checks | None = None
    test_patterns: tuple = DEFAULT_TEST_PATTERNS
    rulebook: str | None = None
    worktree_setup: str | None = (
        None  # a command run once in each new worktree, with ORCHESTRATE_MAIN_ROOT set
    )
    ci_ignore: tuple = ()  # the pull request checks that never decide the CI verdict
    # The repository's playbook: absolute, `~`, or relative to the repository; None names none.
    playbook: str | None = None
    # A plans repository's map: each folder of plans -> the code repository it belongs to; empty in a code repository.
    repos: dict = field(default_factory=dict)


def _path(root, value, dotted, *, position=None):
    if not isinstance(value, str) or not value:
        raise ConfigError(
            f"{CONFIG_PATH}: {dotted} must be a non-empty path — set it to a directory",
            dotted=dotted,
            position=position,
        )
    path = Path(value).expanduser()
    return path if path.is_absolute() else root / path


def _command(body, key, dotted, placeholders=False):
    """A check command: a non-empty string, its placeholders limited to `placeholders` when given."""
    value = body.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(
            f"{CONFIG_PATH}: {dotted} must be a non-empty command string — write the command to run"
        )
    if placeholders:
        for name in PLACEHOLDER.findall(value):
            if name not in AFFECTED_PLACEHOLDERS:
                raise ConfigError(
                    f"{CONFIG_PATH}: {dotted}: placeholder {{{name}}} is not one of "
                    f"{', '.join('{' + p + '}' for p in AFFECTED_PLACEHOLDERS)} — "
                    f"use only those, or remove it"
                )
    return value


def _checks(body):
    """The `checks` node, its nested `full` mapping checked key by key."""
    full = body.get("full", {})
    if full is None:
        full = {}
    if not isinstance(full, dict):
        raise ConfigError(
            f"{CONFIG_PATH}: checks.full must be a mapping — write full: {{run: ...}}"
        )
    for key in full:
        if key not in FULL_KEYS:
            raise ConfigError(
                f"{CONFIG_PATH}: checks.full.{key}: unknown key — remove it (known: {', '.join(FULL_KEYS)})"
            )
    return Checks(
        fast=_command(body, "fast", "checks.fast"),
        affected=_command(body, "affected", "checks.affected", placeholders=True),
        full_run=_command(full, "run", "checks.full.run"),
    )


def _worktree_setup(body):
    """`worktree.setup`: one non-empty command string, run in a new worktree through the shell."""
    value = body.get("setup")
    if value is not None and not (isinstance(value, str) and value.strip()):
        raise ConfigError(
            f"{CONFIG_PATH}: worktree.setup must be a non-empty command string — "
            "write setup: ./scripts/link-env.sh"
        )
    return value


def _ci_ignore(body):
    """`ci.ignore`: the names of the pull request checks the CI verdict skips, as `gh pr checks` prints them."""
    if "ignore" not in body:
        return ()
    value = body["ignore"]
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(name, str) and name.strip() for name in value)
    ):
        raise ConfigError(
            f"{CONFIG_PATH}: ci.ignore must be a non-empty list of check names — "
            "write ignore: [merge-queue]"
        )
    return tuple(value)


def _playbook(data):
    """`playbook`: one path, absolute, `~` or relative to the repository; none named leaves the default in place."""
    value = data.get("playbook")
    if value is not None and not (isinstance(value, str) and value.strip()):
        raise ConfigError(
            f"{CONFIG_PATH}: playbook must be a non-empty path — write playbook: .orchestrate/playbook.md"
        )
    return value


def _test_patterns(body):
    value = body.get("patterns", list(DEFAULT_TEST_PATTERNS))
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(p, str) and p.strip() for p in value)
    ):
        raise ConfigError(
            f"{CONFIG_PATH}: tests.patterns must be a non-empty list of file-name globs — "
            "write patterns: ['test_*', '*.spec.*']"
        )
    return tuple(value)


def _repos(root, data):
    """`repos`: a non-empty mapping of one folder name to one path each, and nothing else in the config."""
    value = data[REPOS]
    if not isinstance(value, dict) or not value:
        raise ConfigError(
            f"{CONFIG_PATH}: {REPOS} must be a non-empty mapping of folder name to repository path — "
            f"write {REPOS}: {{app: ../app}}",
            dotted=REPOS,
        )
    for position, name in enumerate(value, 1):
        if not isinstance(name, str) or not name or "/" in name or name in (".", ".."):
            raise ConfigError(
                f"{CONFIG_PATH}: {REPOS}.{name}: must be the name of one folder of plans — "
                "write the folder's name, with no '/'",
                dotted=f"{REPOS}.{name}",
                position=position,
            )
    others = [node for node in data if node != REPOS]
    if others:
        raise ConfigError(
            f"{CONFIG_PATH}: {', '.join(map(str, others))}: a config that declares {REPOS} is a plans repository's "
            f"and holds only {REPOS} — move it to the config of the repository {REPOS} names"
        )
    return {
        name: _path(root, path, f"{REPOS}.{name}", position=position)
        for position, (name, path) in enumerate(value.items(), 1)
    }


def load(root):
    """The repo's config under `root`, defaults filled in; ConfigError for an unknown key or a bad value."""
    root = Path(root)
    file = root / CONFIG_PATH
    data = {}
    if file.is_file():
        try:
            data = yaml.safe_load(file.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, yaml.YAMLError) as error:
            raise ConfigError(f"{CONFIG_PATH}: cannot be read ({error}) — fix the YAML") from error
        data = {} if data is None else data
    if not isinstance(data, dict):
        raise ConfigError(
            f"{CONFIG_PATH}: must be a mapping of nodes — use plans, archive, checks, tests, worktree, ci, rulebook"
        )
    if REPOS in data:
        return RepoConfig(root / "docs" / "plans", "promote", repos=_repos(root, data))
    for node, body in data.items():
        if node in SCALARS:
            continue
        if node not in NODES:
            raise ConfigError(
                f"{CONFIG_PATH}: {node}: unknown key — remove it (known: {', '.join((*NODES, *SCALARS, REPOS))})"
            )
        if not isinstance(body, dict):
            raise ConfigError(
                f"{CONFIG_PATH}: {node} must be a mapping — write {node}: {{{NODES[node][0]}: ...}}"
            )
        for key in body:
            if key not in NODES[node]:
                raise ConfigError(
                    f"{CONFIG_PATH}: {node}.{key}: unknown key — remove it (known: {', '.join(NODES[node])})"
                )
    plans = _path(root, data.get("plans", {}).get("dir", "docs/plans"), "plans.dir")
    mode = data.get("archive", {}).get("mode", "promote")
    if mode not in ARCHIVE_MODES:
        raise ConfigError(
            f"{CONFIG_PATH}: archive.mode: {mode!r} is not a mode — use one of {' | '.join(ARCHIVE_MODES)}"
        )
    checks = _checks(data["checks"]) if "checks" in data else None
    patterns = _test_patterns(data.get("tests", {}))
    rulebook = data.get("rulebook")
    if rulebook is not None and not (isinstance(rulebook, str) and rulebook.strip()):
        raise ConfigError(
            f"{CONFIG_PATH}: rulebook must be a non-empty path — write rulebook: docs/rulebook.md"
        )
    playbook = _playbook(data)
    setup = _worktree_setup(data.get("worktree", {}))
    ignore = _ci_ignore(data.get("ci", {}))
    return RepoConfig(plans, mode, checks, patterns, rulebook, setup, ignore, playbook)
