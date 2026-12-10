"""Package one PyInstaller onedir build as the portable ZIP and the Inno Setup installer.

Both packages carry exactly the files of the same build; they differ only in the distribution label
`pecunia-distribution.json` (see pecunia/distribution.py) and in what Inno Setup adds itself. Packaging stops
unless the bundle holds exactly the qualified native files (NATIVE_FILES). The script also writes
the unsigned `release-manifest.json` that the maintainer signs with ISSigTool (docs/UPDATES.md) and a private
`packaging-manifest.json` listing every bundled file with its SHA-256.

Usage, from the repository root of the source the bundle was built from:

    python -I -B scripts/package.py --bundle <dist>/Pecunia --iscc <Inno Setup 6>/ISCC.exe --output <new folder>

The output folder must not exist yet, so earlier packages are never overwritten. Nothing is signed or published.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pecunia import distribution, releases  # noqa: E402
from pecunia.version import APP_VERSION  # noqa: E402

SCRIPT = ROOT / "scripts" / "pecunia.iss"
ENVIRONMENT = ROOT / "scripts" / "dev-environment.json"

# Every native file of the qualified bundle: the bootloader, the interpreter and its C runtime, the standard-library
# extension modules Pecunia uses, the sqlcipher3 module and ISSigTool. PyInstaller also bundles any DLL it happens to
# find on the build machine (see pecunia.spec), so the list is exact: one file more or one less stops packaging.
# Change it only together with the pinned interpreter or wheels recorded in dev-environment.json.
NATIVE_FILES = frozenset({
    "Pecunia.exe",
    "_internal/VCRUNTIME140.dll",
    "_internal/VCRUNTIME140_1.dll",
    "_internal/_bz2.pyd",
    "_internal/_ctypes.pyd",
    "_internal/_decimal.pyd",
    "_internal/_elementtree.pyd",
    "_internal/_hashlib.pyd",
    "_internal/_lzma.pyd",
    "_internal/_socket.pyd",
    "_internal/_ssl.pyd",
    "_internal/_uuid.pyd",
    "_internal/_wmi.pyd",
    "_internal/_zstd.pyd",
    "_internal/issigtool/ISSigTool.exe",
    "_internal/libcrypto-3.dll",
    "_internal/libffi-8.dll",
    "_internal/libssl-3.dll",
    "_internal/pyexpat.pyd",
    "_internal/python314.dll",
    "_internal/select.pyd",
    "_internal/sqlcipher3/_sqlite3.cp314-win_amd64.pyd",
    "_internal/unicodedata.pyd",
})
NATIVE_SUFFIXES = (".dll", ".pyd", ".exe")


def digest(path: Path) -> str:
    sha = hashlib.sha256()
    with open(path, "rb") as file:
        for block in iter(lambda: file.read(1024 * 1024), b""):
            sha.update(block)
    return sha.hexdigest()


def bundle_files(bundle: Path) -> dict[str, dict]:
    """Every regular file of the build, by its path relative to the bundle folder (forward slashes)."""
    files = {}
    for folder, directories, names in os.walk(bundle):
        for name in directories + names:
            info = os.lstat(Path(folder, name))
            # A link or junction could point outside the build; nothing of the kind belongs in a package.
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise SystemExit(f"Link or reparse point in the bundle: {Path(folder, name).relative_to(bundle)}")
        for name in names:
            path = Path(folder, name)
            files[path.relative_to(bundle).as_posix()] = {"size": path.stat().st_size, "sha256": digest(path)}
    return dict(sorted(files.items()))


def is_native(path: Path) -> bool:
    """True for a Windows executable or library, judged by its name or, whatever its name, by its PE header."""
    if path.name.lower().endswith(NATIVE_SUFFIXES):
        return True
    with open(path, "rb") as file:
        return file.read(2) == b"MZ"


def pinned_digests() -> dict[str, str]:
    """The SHA-256 recorded in dev-environment.json and releases.py for the native files that have one."""
    environment = json.loads(ENVIRONMENT.read_text(encoding="utf-8"))
    runtime = environment["python"]["runtime_files"]
    [sqlcipher] = [entry for entry in environment["dependencies"] if entry.get("package") == "sqlcipher3"]
    return {
        "_internal/python314.dll": runtime["python314.dll"],
        "_internal/VCRUNTIME140.dll": runtime["vcruntime140.dll"],
        "_internal/VCRUNTIME140_1.dll": runtime["vcruntime140_1.dll"],
        "_internal/libcrypto-3.dll": runtime["DLLs/libcrypto-3.dll"],
        "_internal/libssl-3.dll": runtime["DLLs/libssl-3.dll"],
        "_internal/sqlcipher3/_sqlite3.cp314-win_amd64.pyd": sqlcipher["wheel"]["native_extension_sha256"],
        "_internal/issigtool/ISSigTool.exe": releases.ISSIGTOOL_SHA256,
    }


def check_native_files(bundle: Path, files: dict) -> None:
    """Stop unless the bundle holds exactly the expected native files and each pinned one has its recorded bytes."""
    found = {relative for relative in files if is_native(bundle / relative)}
    unexpected, missing = sorted(found - NATIVE_FILES), sorted(NATIVE_FILES - found)
    if unexpected or missing:
        raise SystemExit("The native files differ from the qualified inventory. "
                         f"Unexpected: {', '.join(unexpected) or 'none'}. Missing: {', '.join(missing) or 'none'}.")
    different = sorted(name for name, sha256 in pinned_digests().items() if files[name]["sha256"] != sha256)
    if different:
        raise SystemExit(f"Native files without their recorded SHA-256: {', '.join(different)}.")


def numeric_version(version: str) -> str:
    """"1.2.3" or "1.2.3-dev" as the four numbers Windows file properties need."""
    core = version.split("-", 1)[0]
    parts = core.split(".")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        raise SystemExit(f"Unexpected product version: {version}")
    return core + ".0"


def write_zip(bundle: Path, files: dict, label: bytes, target: Path) -> None:
    # The archive holds one top folder, Pecunia, so that extraction keeps Pecunia.exe and _internal together.
    with zipfile.ZipFile(target, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for relative in files:
            archive.write(bundle / relative, "Pecunia/" + relative)
        archive.writestr("Pecunia/" + distribution.METADATA_FILE, label)


def compile_installer(iscc: Path, bundle: Path, label_file: Path, output: Path, base_name: str, log: Path) -> None:
    arguments = [str(iscc),
                 f"/DAppVersion={APP_VERSION}", f"/DNumericVersion={numeric_version(APP_VERSION)}",
                 f"/DBundleDir={bundle}", f"/DLabelFile={label_file}",
                 f"/DOutputDir={output}", f"/DOutputBaseFilename={base_name}", str(SCRIPT)]
    completed = subprocess.run(arguments, shell=False, cwd=str(ROOT), stdin=subprocess.DEVNULL,
                               capture_output=True, text=True, check=False)
    log.write_text(completed.stdout + completed.stderr, encoding="utf-8", newline="\n")
    if completed.returncode != 0:
        raise SystemExit(f"ISCC failed with exit code {completed.returncode}; see {log.name}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--bundle", type=Path, required=True, help="the PyInstaller onedir folder (dist/Pecunia)")
    parser.add_argument("--iscc", type=Path, required=True, help="ISCC.exe of Inno Setup 6")
    parser.add_argument("--output", type=Path, required=True, help="a folder that does not exist yet")
    arguments = parser.parse_args(argv)
    bundle, output = arguments.bundle.resolve(), arguments.output.resolve()
    if not (bundle / "Pecunia.exe").is_file() or not (bundle / "_internal").is_dir():
        raise SystemExit("The bundle must be a PyInstaller onedir folder with Pecunia.exe and _internal.")
    if (bundle / distribution.METADATA_FILE).exists():
        raise SystemExit("The bundle already has a distribution label; package an unlabelled build.")
    files = bundle_files(bundle)
    check_native_files(bundle, files)
    output.mkdir(parents=True, exist_ok=False)

    portable_name = releases.package_name(APP_VERSION, "portable")
    installer_name = releases.package_name(APP_VERSION, "installed")
    write_zip(bundle, files, distribution.metadata_bytes(distribution.PORTABLE), output / portable_name)

    # The installer's label lives in a private staging folder, never inside the bundle.
    staging = output / "installer-staging"
    staging.mkdir()
    label_file = staging / distribution.METADATA_FILE
    label_file.write_bytes(distribution.metadata_bytes(distribution.INSTALLED))
    compile_installer(arguments.iscc.resolve(), bundle, label_file, output, installer_name.removesuffix(".exe"),
                      output / "iscc.log")
    if bundle_files(bundle) != files:
        raise SystemExit("The bundle changed while it was packaged.")

    packages = [{"distribution": kind, "file_name": name, "size": (output / name).stat().st_size,
                 "sha256": digest(output / name)}
                for kind, name in (("portable", portable_name), ("installed", installer_name))]
    (output / releases.MANIFEST_NAME).write_bytes(releases.manifest_bytes(APP_VERSION, packages))
    record = {"version": APP_VERSION, "platform": distribution.PLATFORM, "iscc_sha256": digest(arguments.iscc),
              "script_sha256": digest(SCRIPT), "packages": packages, "bundle_files": files}
    (output / "packaging-manifest.json").write_text(json.dumps(record, indent=1) + "\n", encoding="utf-8",
                                                    newline="\n")
    for package in packages:
        print(f"{package['file_name']}  {package['size']} bytes  sha256 {package['sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
