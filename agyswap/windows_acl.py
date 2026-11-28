"""Private ACLs for Windows credential files and their directories."""

from __future__ import annotations

import csv
import ctypes
import ctypes.wintypes as wintypes
import os
import subprocess
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from typing import Iterator
from uuid import uuid4


_DACL_SECURITY_INFORMATION = 0x00000004
_PROTECTED_DACL_SECURITY_INFORMATION = 0x80000000
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


class _SecurityAttributes(ctypes.Structure):
    _fields_ = [
        ("length", wintypes.DWORD),
        ("descriptor", ctypes.c_void_p),
        ("inherit_handle", wintypes.BOOL),
    ]


@lru_cache(maxsize=1)
def _user_sid() -> str:
    whoami = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "whoami.exe"
    try:
        result = subprocess.run(
            [str(whoami), "/user", "/fo", "csv", "/nh"],
            capture_output=True,
            text=True,
            errors="replace",
            check=True,
            timeout=10,
            creationflags=0x08000000,  # CREATE_NO_WINDOW
        )
        _, sid = next(csv.reader(result.stdout.strip().splitlines()))
    except (subprocess.SubprocessError, ValueError, StopIteration) as exc:
        raise OSError("Could not determine the current Windows user SID") from exc
    return sid


@contextmanager
def _private_descriptor(*, directory: bool) -> Iterator[ctypes.c_void_p]:
    inherit = "OICI" if directory else ""
    # Protected DACL for this user, SYSTEM and local Administrators.
    sddl = f"D:P(A;{inherit};FA;;;{_user_sid()})(A;{inherit};FA;;;SY)(A;{inherit};FA;;;BA)"
    convert = ctypes.WinDLL("advapi32", use_last_error=True).ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
    convert.restype = wintypes.BOOL
    descriptor = ctypes.c_void_p()
    if not convert(sddl, 1, ctypes.byref(descriptor), None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield descriptor
    finally:
        local_free = ctypes.WinDLL("kernel32", use_last_error=True).LocalFree
        local_free.argtypes = [ctypes.c_void_p]
        local_free.restype = ctypes.c_void_p
        local_free(descriptor)


def restrict(path: Path, *, directory: bool = False) -> None:
    """Set a protected DACL, including inheritable rules for directories."""
    set_security = ctypes.WinDLL("advapi32", use_last_error=True).SetFileSecurityW
    set_security.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p]
    set_security.restype = wintypes.BOOL
    with _private_descriptor(directory=directory) as descriptor:
        flags = _DACL_SECURITY_INFORMATION | _PROTECTED_DACL_SECURITY_INFORMATION
        if not set_security(str(path), flags, descriptor):
            raise ctypes.WinError(ctypes.get_last_error())


def private_temp_file(parent: Path) -> tuple[int, Path]:
    """Create a staging file whose DACL is private from its first open."""
    import msvcrt

    path = parent / f"{uuid4().hex}.tmp"
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel32.CreateFileW
    create.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
        ctypes.POINTER(_SecurityAttributes), wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    create.restype = wintypes.HANDLE
    with _private_descriptor(directory=False) as descriptor:
        attributes = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), descriptor, False)
        generic_write, create_new, normal_file = 0x40000000, 1, 0x80
        handle = create(str(path), generic_write, 0, ctypes.byref(attributes), create_new, normal_file, None)
        if handle == _INVALID_HANDLE_VALUE:
            raise ctypes.WinError(ctypes.get_last_error())
    try:
        return msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_BINARY), path
    except OSError:
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = [wintypes.HANDLE]
        close_handle.restype = wintypes.BOOL
        close_handle(handle)
        path.unlink(missing_ok=True)
        raise
