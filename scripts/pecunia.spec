"""Console onedir build; run with the pinned, isolated build environment."""
from pathlib import Path
import ctypes
import hashlib
import os
import sys

from PyInstaller.utils.hooks import copy_metadata

root = Path(SPECPATH).parent
sys.path.insert(0, str(root))
from pecunia import releases  # noqa: E402  the pinned ISSigTool fingerprint has one source
from pecunia.version import APP_VERSION  # noqa: E402
from PyInstaller.utils.win32 import versioninfo  # noqa: E402


def windows_folder(function) -> str:
    """A Windows folder as Windows itself reports it, not as an environment variable says."""
    buffer = ctypes.create_unicode_buffer(32768)
    length = function(buffer, len(buffer))
    if not 0 < length < len(buffer) or not Path(buffer.value).is_dir():
        raise SystemExit("Windows did not report its own folders")
    return buffer.value


# PyInstaller resolves the DLLs a binary needs beside that binary, then in every folder of PATH, and bundles any
# it finds outside the Windows folders. A developer's PATH can hold other runtimes: a JDK, for example, ships its
# own ucrtbase.dll and api-ms-win-crt-*.dll, which then enter the bundle. For this build process only, PATH is
# therefore reduced to the two Windows folders; Python's own DLLs are found beside the modules that need them.
# Nothing outside this process changes. scripts/package.py still refuses any native file that is not expected.
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
os.environ["PATH"] = os.pathsep.join([windows_folder(kernel32.GetSystemDirectoryW),
                                      windows_folder(kernel32.GetSystemWindowsDirectoryW)])

# The owner's multi-resolution Windows icon: the only icon source for the executable, the installer and shortcuts.
icon = root / "web" / "assets" / "pecunia.ico"

# ISSigTool is a third-party binary and is never committed. The builder passes the folder holding the qualified
# Inno Setup release files (ISSigTool.exe and license.txt, see docs/UPDATES.md); the build stops unless the
# executable has exactly the pinned bytes, because Pecunia refuses any other verifier at run time anyway.
issigtool = Path(os.environ["PECUNIA_ISSIGTOOL_DIR"]).resolve()
tool = (issigtool / "ISSigTool.exe").read_bytes()
if len(tool) != releases.ISSIGTOOL_SIZE or hashlib.sha256(tool).hexdigest() != releases.ISSIGTOOL_SHA256:
    raise SystemExit("ISSigTool.exe is not the qualified release file")
data = [
    (str(root / "web"), "web"),
    (str(root / "pecunia" / "schema.sql"), "pecunia"),
    (str(root / "LICENSE"), "."),
    (str(root / "licenses"), "licenses"),
    (str(Path(sys.base_prefix) / "LICENSE.txt"), "licenses/python"),
    # _internal/issigtool: releases.bundled_verifier_path() and the notice listed in pecunia/notices.py.
    (str(issigtool / "ISSigTool.exe"), "issigtool"),
    (str(issigtool / "license.txt"), "issigtool"),
]
# Preserve the installed runtime notices and metadata, not build tools or their dependencies.
for package in ("sqlcipher3", "openpyxl", "et_xmlfile", "defusedxml", "xlsxwriter"):
    data += copy_metadata(package)

analysis = Analysis(
    [str(root / "pecunia" / "app.py")],
    pathex=[str(root)],
    datas=data,
    binaries=[],
    hiddenimports=[],
    hookspath=[],
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
# The icon is a build input embedded in Pecunia.exe; it is not served (pecunia/api.py), so it is not bundled.
analysis.datas = [entry for entry in analysis.datas if entry[0].replace("\\", "/") != "web/assets/pecunia.ico"]
numbers = tuple(int(part) for part in APP_VERSION.split("-", 1)[0].split(".")) + (0,)
version = versioninfo.VSVersionInfo(
    ffi=versioninfo.FixedFileInfo(filevers=numbers, prodvers=numbers),
    kids=[
        versioninfo.StringFileInfo([versioninfo.StringTable("080904B0", [
            versioninfo.StringStruct("CompanyName", "Flactarus"),
            versioninfo.StringStruct("FileDescription", "Pecunia"),
            versioninfo.StringStruct("FileVersion", APP_VERSION),
            versioninfo.StringStruct("InternalName", "Pecunia"),
            versioninfo.StringStruct("LegalCopyright", "\u00a9 2026 Flactarus"),
            versioninfo.StringStruct("OriginalFilename", "Pecunia.exe"),
            versioninfo.StringStruct("ProductName", "Pecunia"),
            versioninfo.StringStruct("ProductVersion", APP_VERSION)])]),
        versioninfo.VarFileInfo([versioninfo.VarStruct("Translation", [0x0809, 1200])]),
    ])
archive = PYZ(analysis.pure)
executable = EXE(
    archive, analysis.scripts, [],
    exclude_binaries=True,
    name="Pecunia",
    # Windowed bootloader: no console window. The interface is the browser; app._report_problem shows a startup
    # failure in a message box, and console tools are started without a window (CREATE_NO_WINDOW).
    console=False,
    debug=False,
    strip=False,
    upx=False,
    icon=str(icon),
    version=version,
)
# One build serves both distributions. The packaging step then adds pecunia-distribution.json next to Pecunia.exe
# (distribution.metadata_bytes("portable") in the ZIP, "installed" through the Inno Setup script): see
# docs/UPDATES.md. A copy without that file reports an unknown distribution and never downloads updates.
bundle = COLLECT(
    executable, analysis.binaries, analysis.datas,
    [("READ-ME.txt", str(root / "scripts" / "distribution-readme.txt"), "DATA")],
    name="Pecunia", strip=False, upx=False,
)
