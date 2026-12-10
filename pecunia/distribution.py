"""How this copy of Pecunia was distributed: development (source), portable (ZIP), installed (Inno Setup) or unknown.

One PyInstaller build is packaged twice. The packaging step adds one small file next to Pecunia.exe,
`pecunia-distribution.json`, which names the package type; the application files are otherwise identical. The file
is a label written by our own packaging, not a proof: a user can copy or edit it. It only decides which update
action is offered. Before an installer is started, an "installed" label is also checked against the actual
installation recorded by Inno Setup (see `installation_scope`). Nothing here guesses from folder names, browser
addresses or command-line arguments, and nothing is ever written into the program folder.
"""

from __future__ import annotations

import contextlib
import json
import os
import stat
import sys
from pathlib import Path

DEVELOPMENT, PORTABLE, INSTALLED, UNKNOWN = "development", "portable", "installed", "unknown"
CURRENT_USER, ALL_USERS = "current-user", "all-users"  # installation scopes of the installed distribution
METADATA_FILE = "pecunia-distribution.json"
METADATA_LIMIT = 1024
PLATFORM = "windows-x64"  # the only qualified package platform

# Inno Setup AppId of the future installed distribution. It must never change: Setup uses it to find the previous
# installation, and Pecunia uses it to find Setup's uninstall entry. Inno Setup stores the entry under
# HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\<AppId>_is1 for a per-user installation.
INNO_APP_ID = "{5E0C4D6B-8F1A-4B57-9C3E-2A7D1F6B9E40}"
UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall" + "\\" + INNO_APP_ID + "_is1"

# Named mutexes shared with the installer. They carry no braces, which Inno Setup reads as constants.
# PROGRAM_MUTEX exists while any copy of Pecunia runs (portable or installed, any account). The installer names both
# forms in AppMutex, so Setup and Uninstall ask the user to exit Pecunia and never close it themselves.
# SETUP_MUTEX exists while our Setup or Uninstall runs (SetupMutex, and CreateMutex in the uninstaller). Pecunia does
# not start while it exists. Each side creates its own mutex before it looks for the other's, so a Pecunia starting
# at the same moment as Setup is always seen by one of the two checks.
PROGRAM_MUTEX = "Pecunia-5E0C4D6B-8F1A-4B57-9C3E-2A7D1F6B9E40"
SETUP_MUTEX = "PecuniaSetup-5E0C4D6B-8F1A-4B57-9C3E-2A7D1F6B9E40"
# "Global\" names are visible from every Windows session (fast user switching, Remote Desktop); the plain name is
# the session's own, kept in case the global one cannot be created.
GLOBAL_PREFIX = "Global\\"
# Who may open our mutexes: Authenticated Users, with SYNCHRONIZE only. That is all an existence check needs (other
# accounts' Pecunia and an elevated Setup open it); nobody else can take ownership, signal or change it. Inno Setup's
# FAQ shows a null DACL, which would grant every right to everyone.
_MUTEX_SDDL = "D:(A;;0x00100000;;;AU)"
_SYNCHRONIZE = 0x00100000
_ERROR_FILE_NOT_FOUND, _ERROR_ACCESS_DENIED = 2, 5


def _kernel32():
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexExW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD)
    kernel32.CreateMutexExW.restype = wintypes.HANDLE
    kernel32.OpenMutexW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
    kernel32.OpenMutexW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = (ctypes.c_void_p,)
    kernel32.LocalFree.restype = ctypes.c_void_p
    return kernel32


@contextlib.contextmanager
def program_mutex():
    """Hold PROGRAM_MUTEX, in this session and globally, for the duration of the block (Windows only).

    Only existence matters, so the mutexes are not owned: several copies and accounts hold them at once. Windows
    removes each when its last handle closes, which happens here before an update installer is started. A global
    mutex that cannot be created (another program took the name) does not stop Pecunia: the session mutex still
    informs a Setup in this session (docs/UPDATES.md lists the limit)."""
    if os.name != "nt":
        yield
        return
    import ctypes
    from ctypes import wintypes
    kernel32 = _kernel32()
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = (
        wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p)
    advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL

    class SecurityAttributes(ctypes.Structure):
        _fields_ = (("nLength", wintypes.DWORD), ("lpSecurityDescriptor", ctypes.c_void_p),
                    ("bInheritHandle", wintypes.BOOL))

    descriptor = ctypes.c_void_p()
    if not advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(_MUTEX_SDDL, 1, ctypes.byref(descriptor), None):
        raise OSError(ctypes.get_last_error(), "The program mutex could not be prepared")
    handles = []
    try:
        attributes = SecurityAttributes(ctypes.sizeof(SecurityAttributes), descriptor.value, False)
        for name in (PROGRAM_MUTEX, GLOBAL_PREFIX + PROGRAM_MUTEX):
            # SYNCHRONIZE also lets a second copy open a mutex that another account created with the DACL above.
            handle = kernel32.CreateMutexExW(ctypes.byref(attributes), name, 0, _SYNCHRONIZE)
            if handle:
                handles.append(handle)
            elif name == PROGRAM_MUTEX:
                raise OSError(ctypes.get_last_error(), "The program mutex could not be created")
    finally:
        kernel32.LocalFree(descriptor)
    try:
        yield
    finally:
        for handle in handles:
            kernel32.CloseHandle(handle)


def installer_running() -> bool:
    """True while our Setup or Uninstall runs in any session. A mutex that exists but cannot be opened (another
    account's elevated Setup) counts as running; so does any unexpected error: Pecunia then does not start."""
    if os.name != "nt":
        return False
    import ctypes
    kernel32 = _kernel32()
    for name in (SETUP_MUTEX, GLOBAL_PREFIX + SETUP_MUTEX):
        handle = kernel32.OpenMutexW(_SYNCHRONIZE, False, name)
        if handle:
            kernel32.CloseHandle(handle)
            return True
        if ctypes.get_last_error() != _ERROR_FILE_NOT_FOUND:
            return True
    return False


def program_folder() -> Path | None:
    """The folder of Pecunia.exe in a packaged build; None when running from source."""
    if not getattr(sys, "frozen", False):
        return None
    return Path(sys.executable).resolve().parent


def detect(folder: Path | None = None, *, frozen: bool | None = None) -> str:
    """Read the packaging label. Source runs are always development; a packaged build without a valid label is
    unknown, never assumed to be portable or installed."""
    if frozen is None:
        frozen = bool(getattr(sys, "frozen", False))
    if not frozen:
        return DEVELOPMENT
    folder = folder if folder is not None else program_folder()
    if folder is None:
        return UNKNOWN
    try:
        path = folder / METADATA_FILE
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or info.st_size > METADATA_LIMIT or _is_reparse_point(info):
            return UNKNOWN
        with open(path, "rb") as file:
            raw = file.read(METADATA_LIMIT + 1)
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs, parse_constant=_reject)
    except (OSError, ValueError, UnicodeError, RecursionError):
        return UNKNOWN
    if (type(data) is not dict or set(data) != {"format", "format_version", "distribution", "platform"}
            or data["format"] != "pecunia-distribution" or type(data["format_version"]) is not int
            or data["format_version"] != 1 or data["platform"] != PLATFORM
            or data["distribution"] not in (PORTABLE, INSTALLED)):
        return UNKNOWN
    return data["distribution"]


def metadata_bytes(distribution: str) -> bytes:
    """The exact file content the packaging step writes for `distribution` (portable or installed)."""
    if distribution not in (PORTABLE, INSTALLED):
        raise ValueError("distribution")
    return json.dumps({"format": "pecunia-distribution", "format_version": 1, "distribution": distribution,
                       "platform": PLATFORM}, separators=(",", ":")).encode("ascii") + b"\n"


def installation_scope(folder: Path | None = None, *, read_install_locations=None,
                       program_files=None) -> str | None:
    """CURRENT_USER or ALL_USERS when exactly one uninstall entry of our AppId names exactly this program folder.

    Inno Setup writes the entry under HKCU for an installation for the current user and under HKLM (64-bit view)
    for one for all users. A folder named by both, by neither, or an all-users entry outside Program Files gives
    None: an unrecognised installation is never updated. This ties the "installed" label to a real installation; it
    is not authentication, because a program of the same account can write the label and the HKCU entry.
    """
    folder = folder if folder is not None else program_folder()
    if folder is None:
        return None
    try:
        locations = (read_install_locations or _read_install_locations)()
        here = folder.resolve(strict=True)
        matches = [scope for scope, location in locations.items() if _names_folder(location, here)]
        if len(matches) != 1:
            return None
        if matches[0] == ALL_USERS:
            protected = Path(program_files() if program_files else _program_files_folder()).resolve(strict=True)
            if not here.is_relative_to(protected) or here == protected:
                return None
        return matches[0]
    except (OSError, RuntimeError, ValueError):
        return None


def _names_folder(location, folder: Path) -> bool:
    if location is None:
        return False
    if type(location) is not str or not location or len(location) > 1024:
        raise ValueError("InstallLocation")
    recorded = Path(location.rstrip("\\/")).resolve(strict=True)
    return os.path.normcase(str(recorded)) == os.path.normcase(str(folder))


def _read_install_locations() -> dict:
    """InstallLocation of our AppId under HKCU and HKLM, 64-bit registry view; None where there is no entry."""
    if sys.platform != "win32":
        raise OSError("Installed distributions exist only on Windows")
    import winreg
    result = {}
    for scope, root in ((CURRENT_USER, winreg.HKEY_CURRENT_USER), (ALL_USERS, winreg.HKEY_LOCAL_MACHINE)):
        try:
            with winreg.OpenKey(root, UNINSTALL_KEY, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
                value, kind = winreg.QueryValueEx(key, "InstallLocation")
        except FileNotFoundError:
            result[scope] = None
            continue
        if kind != winreg.REG_SZ:
            raise OSError("Unexpected registry value type")
        result[scope] = value
    return result


def _program_files_folder() -> str:
    """The 64-bit Program Files folder from Windows itself (FOLDERID_ProgramFiles), not from environment variables."""
    import ctypes
    import uuid
    from ctypes import wintypes
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    ole32 = ctypes.WinDLL("ole32")
    folder_id = (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID("905e63b6-c1bf-494e-b29c-65b732d3d21a").bytes_le)
    path = ctypes.c_wchar_p()
    shell32.SHGetKnownFolderPath.argtypes = (ctypes.c_void_p, wintypes.DWORD, wintypes.HANDLE,
                                             ctypes.POINTER(ctypes.c_wchar_p))
    if shell32.SHGetKnownFolderPath(ctypes.byref(folder_id), 0, None, ctypes.byref(path)) != 0:
        raise OSError("Program Files cannot be located")
    try:
        return path.value
    finally:
        ole32.CoTaskMemFree(path)


def _is_reparse_point(info) -> bool:
    return bool(getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate key")
        result[key] = value
    return result


def _reject(value):
    raise ValueError("Non-JSON constant")
