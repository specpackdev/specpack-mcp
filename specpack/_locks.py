"""Advisory locks on an index directory.

Two processes ordinary life puts on one directory, and which nothing serialises:

  * **two `compile` runs into the same `-o`** (a developer recompiling while a
    CI job does, or two shells). Cycle 54 made one build publish as a set
    instead of a stream, but two *builds* still interleaved freely. Measured
    (probe55b/probe55c, forcing the interleaving the way a slow disk or a big
    `operations.jsonl` would): the directory ended up carrying Alpha's manifest
    and Alpha's operations while Alpha's own array rule had been deleted by
    Beta's publish in between. The wire then sent `expand=a&expand=b` where
    Alpha's document declares `csv` (`expand=a,b`), both compiles exited 0, and
    every file was individually valid JSON. Nothing on disk says "these four
    files are not from one build".
  * **a server loading the index while a build publishes into it.** `_publish`
    moves four files one at a time, so a reader that arrives between two moves
    reads objects from two documents.

`flock` on the directory's own file descriptor fixes both without adding a file
to the index: the kernel drops the lock when the holder dies (SIGKILL included),
so a killed compile cannot wedge every later one — the failure mode a pidfile
would introduce. Locking the directory fd itself, rather than a `.lock` file
inside it, means the index directory gains no new entry and every byte-identity
check that compares directory contents keeps its meaning.

Portability: `fcntl` is POSIX-only. Where it is missing (`os.name == "nt"`,
some exotic builds) nothing is locked and behaviour is exactly what it was
before this module existed — degraded, not broken. That is deliberate: this is
a coherence improvement, not a precondition for compiling.
"""
from __future__ import annotations

import errno
import os
import time

try:                                    # POSIX
    import fcntl
except ImportError:                     # pragma: no cover - Windows
    fcntl = None

DEFAULT_TIMEOUT = 60.0
_POLL = 0.02


class LockTimeout(Exception):
    """Another process held the directory longer than we agreed to wait."""


def _timeout(value=None):
    if value is not None:
        return float(value)
    raw = os.environ.get("SPECPACK_LOCK_TIMEOUT")
    if raw:
        try:
            return float(raw)
        except ValueError:
            pass
    return DEFAULT_TIMEOUT


def _acquire(fd, exclusive, timeout):
    """Try to lock `fd`, polling until `timeout` seconds have passed."""
    op = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
    deadline = time.monotonic() + timeout
    while True:
        try:
            fcntl.flock(fd, op | fcntl.LOCK_NB)
            return True
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
                raise
            if time.monotonic() >= deadline:
                return False
            time.sleep(_POLL)


class DirLock:
    """Context manager holding a lock on a directory.

    `lock_dir()` returns one of these whether or not locking is available, so
    every caller reads the same. `held` says which of the two happened; callers
    that must be strict (a writer that would otherwise interleave) check it.
    """

    def __init__(self, path, exclusive=True, timeout=None, blocking=True):
        self.path = path
        self.exclusive = exclusive
        # `blocking=False` means "take it or don't, right now". Cycle 55's first
        # version only used it to decide whether to RAISE, so a reader with a
        # publisher active still sat in the poll loop for the full default
        # timeout (60 s, measured in probe55e) and then read the files without
        # the lock anyway — a server launch that hangs for a minute and then
        # gets the unordered read it was trying to avoid. Non-blocking means
        # one attempt, whatever the timeout says.
        self.timeout = 0.0 if not blocking else _timeout(timeout)
        self.blocking = blocking
        self.fd = None
        self.held = False
        self.unavailable = False

    def __enter__(self):
        if fcntl is None:
            self.unavailable = True
            return self
        try:
            self.fd = os.open(self.path, os.O_RDONLY)
        except OSError:
            # A directory we cannot open cannot be locked; let the actual
            # read/write report the real problem rather than a lock error.
            self.unavailable = True
            return self
        try:
            self.held = _acquire(self.fd, self.exclusive, self.timeout)
        except OSError:
            self.unavailable = True
            self.held = False
        if not self.held:
            os.close(self.fd)
            self.fd = None
            if self.blocking:
                raise LockTimeout(
                    "another specpack is building into %s" % self.path)
        return self

    def __exit__(self, *exc):
        if self.fd is not None:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(self.fd)
            self.fd = None
        self.held = False
        return False


def lock_dir(path, exclusive=True, timeout=None, blocking=True):
    return DirLock(path, exclusive=exclusive, timeout=timeout, blocking=blocking)
