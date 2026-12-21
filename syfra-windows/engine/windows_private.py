"""Check private NTFS directories and open a shared lock without following links."""
import ctypes as c
from ctypes import wintypes as w
from functools import lru_cache
import os
import stat

if os.name == "nt":
    import msvcrt
    security = c.WinDLL("advapi32", use_last_error=True)
    kernel = c.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = (w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE)
    create.restype = w.HANDLE


def _sid(pointer):
    value = w.LPWSTR()
    if not security.ConvertSidToStringSidW(c.c_void_p(pointer), c.byref(value)):
        raise c.WinError(c.get_last_error())
    try:
        return value.value
    finally:
        kernel.LocalFree(value)


@lru_cache(maxsize=1)
def _identities():
    allowed = {"S-1-5-18", "S-1-5-32-544"}  # LocalSystem and Administrators.
    buf = c.create_string_buffer(512)
    size = w.DWORD()
    # GetCurrentProcessToken pseudo-handle, TokenUser (SID_AND_ATTRIBUTES).
    if not security.GetTokenInformation(w.HANDLE(-4), 1, buf, len(buf), c.byref(size)):
        raise c.WinError(c.get_last_error())
    allowed.add(_sid(c.c_void_p.from_buffer(buf).value))
    for role in ("SyfraSupervisor", "SyfraWindowsTerminal"):
        domain = c.create_unicode_buffer(256)
        length, size, kind = w.DWORD(len(domain)), w.DWORD(len(buf)), w.DWORD()
        if security.LookupAccountNameW(None, "NT SERVICE\\" + role, buf, c.byref(size),
                                       domain, c.byref(length), c.byref(kind)):
            allowed.add(_sid(c.addressof(buf)))
        elif c.get_last_error() != 1332:  # Service may not exist on the first install.
            raise c.WinError(c.get_last_error())
    return allowed


def private_acl(path):
    owner, acl, descriptor = c.c_void_p(), c.c_void_p(), c.c_void_p()
    # SE_FILE_OBJECT, OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION.
    error = security.GetNamedSecurityInfoW(str(path), 1, 5, c.byref(owner), None,
                                           c.byref(acl), None, c.byref(descriptor))
    if error:
        raise c.WinError(error)
    try:
        allowed = _identities()
        if not owner.value or _sid(owner.value) not in allowed or not acl.value or not security.IsValidAcl(acl):
            return False
        # ACL.AceCount is the WORD at offset 4. Only standard allow/deny ACEs
        # are accepted, including inheritable grants on future child files.
        count = w.WORD.from_address(acl.value + 4).value
        for index in range(count):
            entry = c.c_void_p()
            if not security.GetAce(acl, index, c.byref(entry)):
                raise c.WinError(c.get_last_error())
            kind = c.c_ubyte.from_address(entry.value).value
            if kind == 1:
                continue
            if kind != 0 or _sid(entry.value + 8) not in allowed:
                return False
        return True
    finally:
        kernel.LocalFree(descriptor)


def open_lock(path):
    if os.name != "nt":
        return os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    if not private_acl(path.parent):
        raise PermissionError("Shared permission lock directory")
    # GENERIC_READ | GENERIC_WRITE, share read/write, OPEN_ALWAYS.
    # FILE_FLAG_OPEN_REPARSE_POINT opens a link itself. The handle prevents
    # replacement during inspection and is never reopened by path.
    handle = create(str(path), 0xC0000000, 3, None, 4, 0x00200000, None)
    if handle == w.HANDLE(-1).value:
        raise c.WinError(c.get_last_error())
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY)
    except BaseException:
        kernel.CloseHandle(w.HANDLE(handle))
        raise
    try:
        info = os.fstat(fd)
        if (path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT or
                not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not private_acl(path)):
            raise PermissionError("Linked or shared permission lock")
        return fd
    except BaseException:
        os.close(fd)
        raise
