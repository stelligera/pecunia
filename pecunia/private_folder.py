"""Refuse a data folder that other accounts of this computer could read.

The data folder holds instance.json with the instance token and the profiles. Another local user may reach the
local port but must not get the token. A NEW data folder is created private (`mkdir(mode=0o700)`, see
`profiles.acquire_instance_lock`); this module checks a folder that ALREADY exists, before anything is written in it.

Rule (an allow-list: anything not understood is refused, so the check fails closed):
- the owner is the current user, SYSTEM or Administrators (the owner can always change the access list);
- the access list exists and contains only plain Allow/Deny entries;
- every Allow entry is for the current user, SYSTEM (SY), Administrators (BA) or "owner rights" (OW).
SYSTEM and Administrators are outside the threat model. An entry for anybody else is refused, even if it
only grants a harmless right: telling harmless rights apart would need a rights analyser, which is not worth the risk.

Windows reads owner and access list with two documented Win32 calls through the standard `ctypes` module, as SDDL text
(language-neutral). Elsewhere (not qualified yet) the classic owner + mode bits are checked. Nothing is ever changed:
Pecunia never repairs permissions; the user chooses another folder or fixes them.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from functools import cache
from pathlib import Path

from pecunia.storage import StorageError

REFUSED_MESSAGE = (
    "The data folder can be read by other accounts of this computer, or its protection cannot be verified; "
    "Pecunia will not use it. Choose a private folder or restrict its permissions to your own account."
)
TRUSTED_OWNERS = {"SY", "BA"}  # plus the current user's SID
TRUSTED_ALLOWED = {"SY", "BA", "OW"}  # plus the current user's SID
# A plain ACE in SDDL: (type;flags;rights;;;trustee) with no object GUIDs and no condition. Microsoft documents the
# format; anything else (object ACEs, conditional ACEs, resource attributes) does not match and is refused.
PLAIN_ACE = re.compile(r"\((A|D);([A-Z]*);([A-Z]+|0x[0-9a-fA-F]+);;;([A-Z]{2}|S-1-[0-9-]+)\)")


def require_private_folder(path: Path) -> None:
    """Raise `StorageError("storage.io")` unless `path` is a folder that only its user (and the system) can read."""
    try:
        private = _windows_folder_is_private(path) if sys.platform == "win32" else _posix_folder_is_private(path)
    except OSError as error:  # unreadable access list, missing tool...: the protection cannot be verified
        raise StorageError("storage.io", REFUSED_MESSAGE) from error
    if not private:
        raise StorageError("storage.io", REFUSED_MESSAGE)


def sddl_is_private(sddl: str, user_sid: str) -> bool:
    """True only if the SDDL owner and access list follow the rule of this module. Pure function, easy to test."""
    match = re.fullmatch(r"O:([A-Z]{2}|S-1-[0-9-]+)D:([A-Z]*)((?:\([^()]*\))*)", sddl)
    if match is None:  # no owner, no DACL ("NO_ACCESS_CONTROL"), a group/SACL part or anything unexpected
        return False
    owner, _flags, entries = match.groups()
    if owner not in TRUSTED_OWNERS | {user_sid}:
        return False
    aces = PLAIN_ACE.findall(entries)
    if "".join(f"({kind};{flags};{rights};;;{trustee})" for kind, flags, rights, trustee in aces) != entries:
        return False  # some entry is not a plain Allow/Deny entry
    return all(trustee in TRUSTED_ALLOWED | {user_sid} for kind, _flags, _rights, trustee in aces if kind == "A")


# Platform readers


def _windows_folder_is_private(path: Path) -> bool:
    return sddl_is_private(_windows_owner_and_dacl_sddl(path), _current_user_sid())


def _windows_owner_and_dacl_sddl(path: Path) -> str:
    """Owner and DACL of `path` as SDDL, read with GetNamedSecurityInfoW (needs only read access to the list)."""
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32.GetNamedSecurityInfoW.argtypes = [wintypes.LPCWSTR, ctypes.c_int, wintypes.DWORD, ctypes.c_void_p,
                                               ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                                               ctypes.POINTER(ctypes.c_void_p)]
    advapi32.GetNamedSecurityInfoW.restype = wintypes.DWORD
    advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(wintypes.LPWSTR), ctypes.c_void_p]
    advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    file_object, owner_and_dacl, sddl_revision = 1, 0x1 | 0x4, 1  # SE_FILE_OBJECT, OWNER|DACL_SECURITY_INFORMATION

    descriptor = ctypes.c_void_p()
    error = advapi32.GetNamedSecurityInfoW(str(path), file_object, owner_and_dacl, None, None, None, None,
                                           ctypes.byref(descriptor))
    if error:
        raise OSError(error, "The access list of the data folder cannot be read")
    try:
        text = wintypes.LPWSTR()
        if not advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW(
                descriptor, sddl_revision, owner_and_dacl, ctypes.byref(text), None):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return text.value
        finally:
            kernel32.LocalFree(text)
    finally:
        kernel32.LocalFree(descriptor)


@cache
def _current_user_sid() -> str:
    """SID of the account running Pecunia, from the system's own whoami (full path: no PATH lookup)."""
    whoami = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "whoami.exe"
    try:
        # No console window: the packaged Pecunia.exe has no console of its own to lend to this child.
        output = subprocess.run([str(whoami), "/user", "/fo", "csv", "/nh"], capture_output=True, text=True,
                                stdin=subprocess.DEVNULL, check=True, timeout=30,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except subprocess.SubprocessError as error:  # failed or hung: the user cannot be identified
        raise OSError("The current user's SID cannot be determined") from error
    sid = output.strip().split(",")[-1].strip('"')
    if not re.fullmatch(r"S-1-[0-9-]+", sid):
        raise OSError("The current user's SID cannot be determined")
    return sid


def _posix_folder_is_private(path: Path) -> bool:
    """Owner must be this user and group/others must have no permission bits (POSIX ACLs not considered)."""
    info = os.stat(path)
    return info.st_uid == os.geteuid() and info.st_mode & 0o077 == 0
