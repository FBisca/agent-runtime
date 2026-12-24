"""Which client release each interactive guest runs, and the newer ones its publisher offers.

The operator installs a release by its version. It is downloaded from its publisher and installed
only if it has the checksum the publisher lists for it. The digest kept here is what every later
guest checks its client against, so nothing but the installed release runs.
"""

import fcntl
import hashlib
import json
import os
import re
import tempfile
import urllib.request
from collections.abc import Generator
from contextlib import contextmanager
from http.client import HTTPException
from pathlib import Path
from typing import IO, NamedTuple

from . import managed_admission as admission
from . import managed_controls as controls
from . import triage_containment as containment

VERSION = re.compile(r"\d{1,5}\.\d{1,5}\.\d{1,5}")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
ANSWER_SECONDS = 20
# How a publisher can fail to answer, or answer something else than was asked.
UNREAD = (OSError, HTTPException, ValueError, LookupError, TypeError)
# Above what either publisher's release, or a page about one, holds.
RELEASE_BYTES, PAGE_BYTES = 900_000_000, 1_000_000


class Release(NamedTuple):
    version: str
    digest: str  # of what is installed, as the guest checks it


class Claude:
    """Claude Code, by the checksum in its publisher's manifest."""

    name, option = "Claude Code", "--prepare-claude"
    base = "https://downloads.claude.ai/claude-code-releases/"
    # The release this build was tested with, which stands until another one is installed.
    tested = Release(
        "2.1.357", "sha256:24c6673a7169401174a57bda888e38ed27fa0d8823b6214db9c90d907b285754"
    )

    def latest(self):
        return _page(self.base + "latest")[0].strip()

    def listed(self, version):
        page, _ = _page(self.base + version + "/manifest.json")
        return json.loads(page)["platforms"]["linux-arm64"]["checksum"]

    def file(self, version):
        return self.base + version + "/linux-arm64/claude"


class Pi:
    """Pi, by the checksum in its publisher's SHA256SUMS."""

    name, option = "Pi", "--prepare-pi"
    base = "https://github.com/earendil-works/pi/releases/"
    tested = Release(
        "1.11.0", "sha256:23841a398a7c7b36cfac9bf4aad0a14e927e130c2a54bd5e6442ac58d2973610"
    )

    def latest(self):
        # The page of the newest release is the address this one leads to.
        return _page(self.base + "latest")[1].rpartition("/tag/v")[2]

    def listed(self, version):
        page, _ = _page(self.base + "download/v" + version + "/SHA256SUMS")
        return {name: checksum for checksum, name in map(str.split, page.splitlines())}[
            "pi-linux-arm64.tar.gz"
        ]

    def file(self, version):
        return self.base + "download/v" + version + "/pi-linux-arm64.tar.gz"


CLIENTS = {"claude-code": Claude(), "pi-openai": Pi()}


def _open(url):
    return urllib.request.urlopen(url, timeout=ANSWER_SECONDS)


def _page(url) -> tuple[str, str]:
    """A short page and the address that gave it in the end."""
    with _open(url) as reply:
        return reply.read(PAGE_BYTES).decode(), reply.url


def _path() -> Path:
    return controls.state_path().with_name("guest-clients.json")


def _kept() -> dict:
    try:
        kept = json.loads(_path().read_bytes())
    except FileNotFoundError:
        return {}
    if not isinstance(kept, dict):
        raise ValueError("not an object")
    return kept


def installed(route: str) -> Release:
    """The release this route's guest holds, or the one this build was tested with."""
    try:
        kept = _kept().get(route)
        if kept is None:
            return CLIENTS[route].tested
        release = Release(kept["version"], kept["digest"])
        if VERSION.fullmatch(release.version) and DIGEST.fullmatch(release.digest):
            return release
        raise ValueError("not a release")
    except (OSError, ValueError, LookupError, TypeError) as error:
        raise controls.ControlError(
            "Guest client unknown: %s cannot be read. Delete it and prepare both guests again."
            % _path()
        ) from error


def record(route: str, release: Release) -> None:
    """Keep what was just installed as what this route's guests must hold."""
    installed(route)  # an unreadable record is not replaced by half of one
    path = _path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    kept = {**_kept(), route: release._asdict()}
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as file:
        json.dump(kept, file)
    os.replace(file.name, path)


def versions() -> dict[str, str | None]:
    """The version each guest runs; None where the record of it cannot be read."""
    found = {}
    for route in CLIENTS:
        try:
            found[route] = installed(route).version
        except controls.ControlError:
            found[route] = None
    return found


def latest(route: str) -> str:
    """The newest version this client's publisher offers, or a refusal."""
    client = CLIENTS[route]
    try:
        version = client.latest()
    except UNREAD as error:
        raise controls.ControlError(
            "The newest version of %s could not be read from its publisher. Check the network and "
            "try again, or name a version." % client.name
        ) from error
    if not VERSION.fullmatch(version):
        raise controls.ControlError(
            "The publisher of %s gave no version that can be read. Name one." % client.name
        )
    return version


def newer(version: str, than: str) -> bool:
    return [int(part) for part in version.split(".")] > [int(part) for part in than.split(".")]


def _require_idle() -> None:
    if admission.status()["slots_held"]:
        raise controls.ControlError(
            "Preparation denied: assignment-running; a guest may be using the client. End it, or "
            "reconcile its slot in Dispatcher, and run this again."
        )


@contextmanager
def _alone() -> Generator[None]:
    """One preparation at a time, so that the record always names what was installed last."""
    path = _path().with_suffix(".lock")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise controls.ControlError(
                "Preparation denied: preparation-running; another one is installing a client. "
                "Wait until it ends and run this again."
            ) from error
        yield


@contextmanager
def way_back(route: str) -> Generator[None]:
    """Say how to install the client again when a guest finds another than the recorded one.

    An installation that was cut short leaves that.
    """
    try:
        yield
    except containment.ContainmentError as error:
        missing = re.search(r"guarantee-missing: ([^;]*)", str(error))
        if not missing or "client" not in missing[1].split(", "):
            raise
        raise containment.ContainmentError(
            "%s The guest does not hold the client that was last installed: run agent-dispatcher "
            "triage-interactive %s." % (error, CLIENTS[route].option)
        ) from error


@contextmanager
def download(route: str, version: str | None = None) -> Generator[tuple[Release, IO[bytes]]]:
    """The published release and its file, proven by its publisher's checksum, or a refusal.

    Without a `version` it is the newest one.
    """
    client = CLIENTS[route]
    if version is not None and not VERSION.fullmatch(version):
        raise controls.ControlError(
            "Preparation denied: version-unknown; name a published version of %s such as %s, or "
            "none for the newest." % (client.name, client.tested.version)
        )
    _require_idle()
    with _alone(), tempfile.TemporaryFile() as file:
        installed(route)  # what could not be recorded in the end is refused before it is fetched
        version = version or latest(route)
        try:
            listed = "sha256:" + client.listed(version)
            total = hashlib.sha256()
            with _open(client.file(version)) as reply:
                while data := reply.read(1 << 20):
                    file.write(data)
                    total.update(data)
                    if file.tell() > RELEASE_BYTES:
                        raise ValueError("too large")
        except UNREAD as error:
            raise controls.ControlError(
                "Preparation failed: client-not-downloaded; %s %s for linux-arm64 could not be "
                "fetched from its publisher. Check the version and the network, and run it again. "
                "The installed client was not changed." % (client.name, version)
            ) from error
        if "sha256:" + total.hexdigest() != listed:
            raise controls.ControlError(
                "Preparation denied: client-unverified; the download is not the %s %s its "
                "publisher lists. The installed client was not changed. Run it again."
                % (client.name, version)
            )
        file.seek(0)
        _require_idle()  # again, as the download took a while
        yield Release(version, listed), file
