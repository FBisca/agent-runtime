"""Read-only GitHub issue previews."""

from contextlib import suppress
from importlib import import_module

# Before any module of this package loads, so that a pilot's proof can tell when what runs is no
# longer what is installed. A runtime that is missing or older refuses a pilot by itself.
with suppress(ImportError):
    import_module("agent_runtime.managed_build")
