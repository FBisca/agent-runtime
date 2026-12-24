"""The source collector at its public entry point, against a real git repository and a fake GitHub."""

import json
import subprocess
from types import SimpleNamespace

import pytest
from agent_dispatcher import triage_sources
from agent_dispatcher.triage_evidence import Gap, Thread

pytestmark = pytest.mark.integration

REPOSITORY = "acme/app"
KEY_HEADER = "-----BEGIN RSA " + "PRIVATE KEY-----"
SOURCE = "".join(f"line {number}\n" for number in range(1, 20))
SOURCE += "def drop_last_row(rows):\n" + "".join(f"line {number}\n" for number in range(21, 41))
# Every file that must never be disclosed matches the searched name and carries this marker.
LEAK = "drop_last_row PRIVATE-CONTENT\n"
# Assembled, so that no scanner takes this file for one that holds a credential.
CREDENTIALS = {
    "src/leaks/private_key.py": KEY_HEADER,
    "src/leaks/cloud.py": "AKIA" + "A" * 16,
    "src/leaks/forge.py": "ghp_" + "a1" * 18,
    "src/leaks/chat.py": "xoxb-" + "1" * 12,
    "src/leaks/model.py": "sk-" + "a" * 24,
    "src/leaks/url.py": "postgres://admin:" + "hunter2@db.internal/app",
    "src/leaks/assigned.py": "DB_PASSWORD = " + '"s3cretvalue"',
}
# The forms a configuration file or another language gives the same assignment.
ASSIGNMENTS = {
    "src/leaks/database.yml": "password: " + "s3cretvalue1",
    "src/leaks/app.properties": "db.password=" + "s3cretvalue1",
    "src/leaks/Dockerfile": "ENV API_TOKEN=" + "s3cretvalue1",
    "src/leaks/hyphenated.yml": "secret-key: " + "s3cretvalue1",
    "src/leaks/declared.go": "password := " + '"s3cretvalue1"',
}
# Excluded by name alone, so their text has no credential shape that could exclude them instead.
SECRET_NAMES = (
    "src/.envrc",
    "src/.env-production",
    "src/.env_local",
    "src/main.tfstate.backup",
    "src/prod.tfvars.json",
)
# Handles credentials without holding one, so it stays evidence.
HANDLER = (
    "def refresh_session_token(request):\n"
    "    token = read_token_v2(request)\n"
    '    secret = vault.secrets_v2["session"]\n'
    '    config = "token_limit = 524288\\n"\n'
    "    return token\n"
)


def git(checkout, *args):
    command = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args]
    result = subprocess.run(command, cwd=checkout, check=True, capture_output=True, text=True)
    return result.stdout.strip()


def write(checkout, files):
    for name, content in files.items():
        path = checkout / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode())


@pytest.fixture(scope="module")
def checkout(tmp_path_factory):
    """Built once and only read: a published commit, a later local one and a dirty working tree."""
    base = tmp_path_factory.mktemp("sources")
    repo = base / "app"
    repo.mkdir()
    (base / "outside.txt").write_text(LEAK)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "remote", "add", "origin", "https://github.com/acme/app.git")
    write(
        repo,
        {
            "src/export.py": SOURCE,
            "src/keys.py": f"# load_signing_key PRIVATE-CONTENT\n{KEY_HEADER}\n",
            "src/blob.bin": b"\0" + LEAK.encode(),
            "src/latin.py": b"\xff " + LEAK.encode(),
            "src/.ssh/helper.py": LEAK,
            "src/db_password.py": LEAK,
            "src/server.pem": LEAK,
            ".env": LEAK,
            "docs/notes.py": LEAK,
            "src/session.py": HANDLER,
            **dict.fromkeys(SECRET_NAMES, LEAK),
            **{
                name: f"# PRIVATE-CONTENT\n{shape}\n"
                for name, shape in (CREDENTIALS | ASSIGNMENTS).items()
            },
        },
    )
    (repo / "src/link.py").symlink_to(base / "outside.txt")
    git(repo, "add", "-A")
    pinned = "1" * 40
    git(repo, "update-index", "--add", "--cacheinfo", f"160000,{pinned},src/vendored")
    git(repo, "commit", "-qm", "published")
    revision = git(repo, "rev-parse", "HEAD")
    objects = {
        path: git(repo, "rev-parse", f"{revision}:{path}")
        for path in (".env", "docs/notes.py", "src/link.py")
    } | {"src/vendored": pinned}
    write(repo, {"src/export.py": "drop_last_row UNPUBLISHED\n"})
    git(repo, "commit", "-qam", "not pushed")
    write(repo, {"src/export.py": "drop_last_row DIRTY\n", "src/untracked.py": LEAK})
    # A local replacement ref must not change what the published revision says.
    git(
        repo,
        "replace",
        f"{revision}:src/export.py",
        git(repo, "hash-object", "-w", "src/export.py"),
    )
    return SimpleNamespace(path=repo, revision=revision, objects=objects)


@pytest.fixture
def github(checkout, monkeypatch):
    """GitHub answers for the default branch's head; git stays real, and its input is recorded."""
    fake = SimpleNamespace(
        head={
            "sha": checkout.revision,
            "url": f"https://api.github.com/repos/Acme/App/commits/{checkout.revision}",
        },
        fails=False,
        objects_read="",
    )
    real = subprocess.run

    def run(command, **kwargs):
        assert not kwargs.get("shell"), "issue content must never reach a shell"
        if command[0] == "gh":
            assert command == [
                *("gh", "api", "--method", "GET", "--hostname", "github.com"),
                "repos/acme/app/commits/HEAD?per_page=1",
            ]
            return SimpleNamespace(
                returncode=int(fake.fails),
                stdout=json.dumps(fake.head).encode(),
                stderr=b"PRIVATE-DIAGNOSTIC",
            )
        assert command[0] == "git"
        fake.objects_read += " ".join(command) + (kwargs.get("input") or b"").decode()
        return real(command, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    return fake


def collect(checkout, body, scope=("src", ".env"), repository=REPOSITORY):
    thread = Thread("Export is wrong", body, ())
    return triage_sources.collect(checkout.path, repository, thread, scope)


def excerpt(checkout, path, first, last, text):
    return triage_sources.Excerpt(REPOSITORY, checkout.revision, path, first, last, text)


def published_match(checkout):
    text = "\n".join(SOURCE.split("\n")[14:25])
    return excerpt(checkout, "src/export.py", 15, 25, text)


@pytest.mark.spec("Restricted source evidence")
def test_a_relevant_match_is_named_by_repository_revision_path_and_lines(checkout, github):
    code = collect(checkout, "Calling `drop_last_row` loses data.")
    assert code.excerpts == (published_match(checkout),)
    assert code.gaps == () and code.complete, "what policy excludes is not a shortfall"
    assert "line 19" not in repr(code), "source text stays out of reprs"


@pytest.mark.spec("Restricted source evidence")
@pytest.mark.parametrize(
    "requested",
    [
        "../outside.txt",
        "docs/notes.py",
        ".env",
        " ".join(["src/keys.py", *CREDENTIALS]),
        "`load_signing_key`",
        "src/untracked.py",
        "src/link.py",
        "src/vendored/lib.py",
        "src/blob.bin",
        *SECRET_NAMES,
        *ASSIGNMENTS,
    ],
    ids=[
        "outside-the-checkout",
        "outside-the-scope",
        "sensitive-name",
        "sensitive-content-named",
        "sensitive-content-matched",
        "untracked",
        "link",
        "submodule",
        "binary",
        *(name.removeprefix("src/") for name in SECRET_NAMES),
        *(name.removeprefix("src/leaks/") for name in ASSIGNMENTS),
    ],
)
def test_a_requested_source_that_is_not_permitted_is_omitted(checkout, github, requested):
    code = collect(checkout, f"See {requested} where drop_last_row fails.")
    assert code.excerpts == (published_match(checkout),)
    assert code.gaps == (Gap("code", REPOSITORY, "source-omitted"),)
    assert "PRIVATE-CONTENT" not in "".join(row.text for row in code.excerpts) + repr(code)
    assert github.objects_read, "the permitted blobs are read by object id"
    for path, identity in checkout.objects.items():
        assert identity not in github.objects_read, f"{path} must not be read"


@pytest.mark.spec("Restricted source evidence")
def test_code_that_handles_a_credential_without_holding_one_is_excerpted(checkout, github):
    code = collect(checkout, "`refresh_session_token` logs people out.")
    assert code.excerpts == (excerpt(checkout, "src/session.py", 1, 5, HANDLER.rstrip("\n")),)
    assert code.gaps == ()


@pytest.mark.spec("Restricted source evidence")
def test_a_permitted_file_the_thread_names_is_excerpted_from_its_start(checkout, github):
    code = collect(checkout, "Something is off in export.py:3.", scope=(".",))
    head = "\n".join(SOURCE.split("\n")[:6])
    assert code.excerpts == (excerpt(checkout, "src/export.py", 1, 6, head),)
    assert code.gaps == () and code.complete


def change(**head):
    return lambda github, monkeypatch: github.head.update(head)


def bound(name, value):
    return lambda github, monkeypatch: monkeypatch.setattr(triage_sources, name, value)


def unchanged(github, monkeypatch):
    pass


def gh_fails(github, monkeypatch):
    github.fails = True


@pytest.mark.spec("Restricted source evidence")
@pytest.mark.parametrize(
    "fault, body, repository, reason",
    [
        (unchanged, "drop_last_row", "evil/private", "unverified-repository"),
        (gh_fails, "drop_last_row", REPOSITORY, "unverified-revision"),
        (change(sha="--output=owned"), "drop_last_row", REPOSITORY, "unverified-revision"),
        (
            change(url=f"https://api.github.com/repos/evil/private/commits/{'2' * 40}"),
            "drop_last_row",
            REPOSITORY,
            "unverified-revision",
        ),
        (
            change(sha="2" * 40, url=f"https://api.github.com/repos/acme/app/commits/{'2' * 40}"),
            "drop_last_row",
            REPOSITORY,
            "revision-unavailable",
        ),
        (unchanged, "`missing_symbol` is broken", REPOSITORY, "no-match"),
        (unchanged, "It is broken and slow.", REPOSITORY, "no-match"),
        (bound("FILE_LIMIT", 0), "drop_last_row", REPOSITORY, "bound-reached"),
        (bound("FILE_BYTES", 10), "drop_last_row", REPOSITORY, "bound-reached"),
        (bound("TOTAL_BYTES", 10), "drop_last_row", REPOSITORY, "bound-reached"),
        (bound("EXCERPT_LIMIT", 0), "drop_last_row", REPOSITORY, "bound-reached"),
        (bound("EXCERPT_CHARS", 10), "drop_last_row", REPOSITORY, "bound-reached"),
        (bound("TERM_LIMIT", 0), "drop_last_row", REPOSITORY, "bound-reached"),
        (bound("NAMED_LIMIT", 0), "src/export.py", REPOSITORY, "bound-reached"),
    ],
    ids=[
        "unconfigured-repository",
        "github-read-fails",
        "revision-is-not-a-hash",
        "github-answers-for-another-repository",
        "revision-not-in-the-checkout",
        "nothing-matches",
        "nothing-to-search-for",
        "tree-files",
        "file-bytes",
        "total-bytes",
        "excerpts",
        "excerpt-characters",
        "terms",
        "named-paths",
    ],
)
def test_code_that_cannot_be_verified_is_recorded_as_incomplete(
    checkout, github, monkeypatch, fault, body, repository, reason
):
    fault(github, monkeypatch)
    code = collect(checkout, body, repository=repository)
    assert code.gaps == (Gap("code", repository, reason),)
    assert code.excerpts == () and not code.complete
    assert "PRIVATE-DIAGNOSTIC" not in repr(code)


@pytest.mark.spec("Restricted source evidence")
def test_a_revision_with_an_unreadable_file_is_recorded_as_unavailable(github, tmp_path):
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "remote", "add", "origin", "https://github.com/acme/app.git")
    write(tmp_path, {"src/export.py": SOURCE})
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "published")
    revision = git(tmp_path, "rev-parse", "HEAD")
    blob = git(tmp_path, "rev-parse", f"{revision}:src/export.py")
    (tmp_path / ".git" / "objects" / blob[:2] / blob[2:]).unlink()
    github.head.update(
        sha=revision, url=f"https://api.github.com/repos/acme/app/commits/{revision}"
    )
    code = collect(SimpleNamespace(path=tmp_path), "`drop_last_row` fails.")
    assert code.excerpts == ()
    assert code.gaps == (Gap("code", REPOSITORY, "revision-unavailable"),)


@pytest.mark.spec("Restricted source evidence")
def test_large_files_do_not_crowd_relevant_source_out_of_the_search(github, tmp_path, monkeypatch):
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "remote", "add", "origin", "https://github.com/acme/app.git")
    write(tmp_path, {"assets/cover.png": b"\0" * (len(SOURCE) + 1), "src/export.py": SOURCE})
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "published")
    revision = git(tmp_path, "rev-parse", "HEAD")
    github.head.update(
        sha=revision, url=f"https://api.github.com/repos/acme/app/commits/{revision}"
    )
    monkeypatch.setattr(triage_sources, "TOTAL_BYTES", len(SOURCE) + 1)
    code = collect(SimpleNamespace(path=tmp_path), "`drop_last_row` fails.", scope=(".",))
    assert [found.path for found in code.excerpts] == ["src/export.py"]
    assert code.gaps == (Gap("code", REPOSITORY, "bound-reached"),)


@pytest.mark.spec("Restricted source evidence")
def test_a_file_the_thread_names_is_read_before_smaller_ones(checkout, github, monkeypatch):
    monkeypatch.setattr(triage_sources, "TOTAL_BYTES", len(SOURCE))
    code = collect(checkout, "`drop_last_row` fails in src/export.py.")
    assert code.excerpts == (published_match(checkout),)
    assert code.gaps == (Gap("code", REPOSITORY, "bound-reached"),)
