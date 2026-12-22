"""Transient per-incarnation exclusion, without a runtime state directory.

The protected OS temporary root serializes only opening and retiring lock objects.
Keeping that short mutex across inode checks prevents unlink/recreate split locks;
all process probes and terminal effects run under the per-caller lock alone.
"""

import errno
import fcntl
import hashlib
import os
import stat
from contextlib import contextmanager
from pathlib import Path

ROOT = Path("/tmp")  # The OS location, never HOME, XDG_STATE_HOME or TMPDIR.


class ExclusionError(RuntimeError):
    """The transient ownership exclusion could not be established safely."""


@contextmanager
def serialized(descriptor):
    fcntl.flock(descriptor, fcntl.LOCK_EX)
    try:
        yield
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)


def open_root():
    descriptor = os.open(ROOT.resolve(strict=True), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    info = os.fstat(descriptor)
    if info.st_uid not in (0, os.getuid()) or (
        info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX
    ):
        os.close(descriptor)
        raise ExclusionError(
            "Ownership exclusion root is unsafe; restore the OS temporary directory's owner and protection before retrying."
        )
    return descriptor


def open_caller(root, name, binding):
    try:
        os.mkdir(name, 0o700, dir_fd=root)
    except FileExistsError:
        pass
    descriptor = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root)
    try:
        info = os.fstat(descriptor)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise ExclusionError(
                "Caller exclusion is not private; inspect the protected temporary directory before retrying."
            )
        try:
            fcntl.flock(descriptor, (fcntl.LOCK_EX if binding else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        except OSError as error:
            if error.errno not in (errno.EACCES, errno.EAGAIN):
                raise
            raise ExclusionError(
                "Caller ownership is occupied by a launch or binding in progress; wait for it to finish, then retry with a fresh dedicated caller."
            ) from error
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def retire(root, name, descriptor):
    # Only the last shared holder may retire the object. New openers cannot race
    # this upgrade because every opener holds the temporary-root mutex first.
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as error:
        if error.errno in (errno.EACCES, errno.EAGAIN):
            return
        raise
    current = os.stat(name, dir_fd=root, follow_symlinks=False)
    held = os.fstat(descriptor)
    if (current.st_dev, current.st_ino) != (held.st_dev, held.st_ino):
        raise ExclusionError(
            "Caller exclusion was replaced; leave the replacement untouched and inspect temporary synchronization before retrying; terminal effects may already have occurred."
        )
    os.rmdir(name, dir_fd=root)  # Never recurse into or remove another holder's object.


@contextmanager
def hold(owner, *, binding=False):
    """Hold a verified terminal process incarnation, independent of all scope hints."""
    name = "agent-runtime-owner-%s-%s" % (
        os.getuid(),
        hashlib.sha256(owner.encode()).hexdigest(),
    )
    try:
        root = open_root()
        try:
            with serialized(root):
                descriptor = open_caller(root, name, binding)
            try:
                yield
            finally:
                try:
                    with serialized(root):
                        retire(root, name, descriptor)
                finally:
                    os.close(descriptor)
        finally:
            os.close(root)
    except OSError as error:
        raise ExclusionError(
            "Ownership exclusion is unavailable; inspect the protected temporary synchronization before retrying; terminal effects may already have occurred."
        ) from error
