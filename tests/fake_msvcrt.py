"""A stand-in for ``msvcrt`` so the Windows file-lock code runs on every system.

The singleton lock and the local backend's key lock both use ``msvcrt.locking`` on
Windows. Their tests send the code down its Windows branch against this model, so the
logic is covered on macOS and Linux as well as by the real thing in Windows CI.
"""

from __future__ import annotations

import errno
import os


class FakeMsvcrt:
    """Stand-in for ``msvcrt`` with the one behaviour the lock relies on.

    ``locking`` takes or releases a byte-range lock at the descriptor's current position.
    Windows enforces it across descriptors and processes: a second lock on a byte that is
    already locked fails with ``EACCES``. This keys locks on the file's identity, so two
    descriptors on one file contend here exactly as two processes do there.
    """

    LK_UNLCK, LK_LOCK, LK_NBLCK = 0, 1, 2

    def __init__(self) -> None:
        self.held: dict[tuple[int, int], int] = {}
        self.calls: list[tuple[int, int, int]] = []
        self.fail_with: int | None = None

    def locking(self, fd: int, mode: int, nbytes: int) -> None:
        self.calls.append((fd, mode, nbytes))
        if self.fail_with is not None:
            raise OSError(self.fail_with, os.strerror(self.fail_with))
        assert nbytes == 1
        assert os.lseek(fd, 0, os.SEEK_CUR) == 0, "lock and unlock must name the same byte"
        st = os.fstat(fd)
        key = (st.st_dev, st.st_ino)
        if mode == self.LK_UNLCK:
            if self.held.get(key) != fd:
                raise OSError(errno.EACCES, "Permission denied")
            del self.held[key]
            return
        assert mode == self.LK_NBLCK, "the lock must not block: LK_LOCK retries for 10 seconds"
        if key in self.held:
            raise OSError(errno.EACCES, "Permission denied")
        self.held[key] = fd
