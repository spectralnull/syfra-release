"""File-lock compatibility for Syfra worker processes on NTFS.

Use a byte outside the state payload. LockFileEx supports concurrent readers,
non-blocking probes and automatic release when the Windows handle closes.
"""
from contextlib import contextmanager
import os
import sys


def install():
    if os.name == "nt":
        sys.modules.setdefault("fcntl", sys.modules[__name__])


@contextmanager
def held(file, operation):
    import fcntl

    fcntl.flock(file, operation)
    try:
        yield
    finally:
        fcntl.flock(file, fcntl.LOCK_UN)


if os.name == "nt":
    import ctypes
    import errno
    import msvcrt
    from ctypes import wintypes

    LOCK_SH, LOCK_EX, LOCK_NB, LOCK_UN = 1, 2, 4, 8

    class Overlapped(ctypes.Structure):
        _fields_ = [("Internal", ctypes.c_size_t), ("InternalHigh", ctypes.c_size_t),
                    ("Offset", wintypes.DWORD), ("OffsetHigh", wintypes.DWORD),
                    ("hEvent", wintypes.HANDLE)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    lock_file = kernel.LockFileEx
    lock_file.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                          wintypes.DWORD, ctypes.POINTER(Overlapped)]
    lock_file.restype = wintypes.BOOL
    unlock_file = kernel.UnlockFileEx
    unlock_file.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                            ctypes.POINTER(Overlapped)]
    unlock_file.restype = wintypes.BOOL

    def flock(file, operation):
        handle = msvcrt.get_osfhandle(file if isinstance(file, int) else file.fileno())
        at = Overlapped(Offset=0x70000000)
        if operation == LOCK_UN:
            ok = unlock_file(handle, 0, 1, 0, ctypes.byref(at))
        else:
            if operation not in (LOCK_SH, LOCK_EX, LOCK_SH | LOCK_NB, LOCK_EX | LOCK_NB):
                raise ValueError("Unsupported file lock operation")
            flags = (2 if operation & LOCK_EX else 0) | (1 if operation & LOCK_NB else 0)
            ok = lock_file(handle, flags, 0, 1, 0, ctypes.byref(at))
        if not ok:
            code = ctypes.get_last_error()
            if operation & LOCK_NB and code == 33:  # ERROR_LOCK_VIOLATION
                raise BlockingIOError(errno.EWOULDBLOCK, "Lock owned by another handle")
            raise ctypes.WinError(code)
