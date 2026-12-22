"""Which code this process loaded, so that a readiness proof can be held to it.

Import it before any other module of PACKAGES. A source that changes after that, whichever version
a later import then picks up, no longer matches.
"""

import hashlib
import importlib.util
from pathlib import Path

PACKAGES = ("agent_runtime", "agent_dispatcher")


def digest():
    """A digest of every Python source of PACKAGES as installed here now."""
    total = hashlib.sha256()
    for package in PACKAGES:
        spec = importlib.util.find_spec(package)
        folders = spec.submodule_search_locations if spec else None
        for folder in folders or ():  # a runtime installed without the dispatcher has one package
            for path in sorted(Path(folder).rglob("*.py")):
                name = "%s/%s" % (package, path.relative_to(folder))
                total.update(name.encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    return total.hexdigest()


def _digest_or_none():
    try:
        return digest()
    except OSError:
        return None  # nothing to hold a proof to, so unchanged() never names a build


LOADED = _digest_or_none()


def unchanged():
    """LOADED, while the installed sources are still the ones it was taken of; else None."""
    return LOADED if LOADED is not None and LOADED == _digest_or_none() else None
