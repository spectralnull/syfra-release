"""Wait for anonymous Windows pipe bytes with a deadline (select only supports sockets)."""
import ctypes
import msvcrt
import os
import time
from ctypes import wintypes


class Reader:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def register(self, stream, _events):
        self.fd = stream.fileno()

    def select(self, seconds):
        peek = ctypes.WinDLL("kernel32", use_last_error=True).PeekNamedPipe
        peek.argtypes = (wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
                         ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p)
        size = wintypes.DWORD()
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if not peek(msvcrt.get_osfhandle(self.fd), None, 0, None, ctypes.byref(size), None):
                raise ctypes.WinError(ctypes.get_last_error())
            if size.value:
                self.piece = os.read(self.fd, min(65536, size.value))
                return True
            time.sleep(.01)
        return False
