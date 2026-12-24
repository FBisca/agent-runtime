"""A stand-in for the two publishers a guest's client is downloaded from; nothing leaves this Mac."""

import hashlib
import io
import json
import os
from pathlib import Path

from agent_runtime import guest_releases

CLAUDE = "https://downloads.claude.ai/claude-code-releases/"
PI = "https://github.com/earendil-works/pi/releases/"


class Reply(io.BytesIO):
    def __init__(self, body, url):
        super().__init__(body)
        self.url = url


class Publisher:
    """What each address answers with, and every address that was asked."""

    def __init__(self):
        self.pages, self.asked = {}, []
        self.meanwhile = lambda url: None  # what else happens while an address is read

    def open(self, url):
        self.asked.append(url)
        self.meanwhile(url)
        if url not in self.pages:
            raise OSError("no such page")
        body, landed = self.pages[url]
        return Reply(body, landed or url)

    def release(self, route, body, version, *, checksum=None):
        """Publish `body` as the newest release of this route's client."""
        checksum = checksum or hashlib.sha256(body).hexdigest()
        if route == "claude-code":
            listed = {"platforms": {"linux-arm64": {"binary": "claude", "checksum": checksum}}}
            self.pages[CLAUDE + "latest"] = (version.encode() + b"\n", None)
            self.pages[CLAUDE + version + "/manifest.json"] = (json.dumps(listed).encode(), None)
            self.pages[CLAUDE + version + "/linux-arm64/claude"] = (body, None)
            return
        listed = f"{'0' * 64}  pi-linux-x64.tar.gz\n{checksum}  pi-linux-arm64.tar.gz\n"
        self.pages[PI + "latest"] = (b"<html>", PI + "tag/v" + version)
        self.pages[PI + f"download/v{version}/SHA256SUMS"] = (listed.encode(), None)
        self.pages[PI + f"download/v{version}/pi-linux-arm64.tar.gz"] = (body, None)


def stand_in_publisher(monkeypatch, tmp_path) -> Publisher:
    publisher = Publisher()
    monkeypatch.setattr(guest_releases, "_open", publisher.open)
    # What is installed is kept in the state directory, which must never be the operator's own.
    if not Path(os.environ.get("XDG_STATE_HOME", "/")).is_relative_to(tmp_path):
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    return publisher
