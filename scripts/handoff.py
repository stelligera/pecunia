"""Project handoff: move the owner's private development material from one working copy to another.

A maintainer tool, run explicitly with Python; it is not part of Pecunia and never enters a package. Git carries the
code and the public documents, pushed and pulled by the owner by hand. This tool carries what Git must not hold: the
private register, checkpoints, reports and selected text evidence under `.local`, chosen by the reviewed allowlist
`.local/handoff-allowlist.txt` and tied to one exact commit of a clean working copy. The machine environment
(Python, wheels, virtual environments, Node, browsers, build tools, packages) is never carried: its pins are in the
repository.

    python scripts/handoff.py export --source work --checkpoint project-handoff/CHECKPOINT.md
    python scripts/handoff.py status [--archive .local/transfer/<archive>.zip]
    python scripts/handoff.py import --archive .local/transfer/<archive>.zip
        [--keep PATH] [--replace PATH] [--apply PLAN | --plan-json]

scripts/export-handoff.ps1 and scripts/import-handoff.ps1 are interactive Windows PowerShell front ends to the same
commands; all selection, checks and writing stay here. The tool only reads Git (it never stages, commits or contacts a remote) and never runs a file it carries. Procedure,
format and threat model: docs/DEVELOPMENT.md, "Project handoff".
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import io
import json
import os
import re
import secrets
import stat
import subprocess
import sys
import unicodedata
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[1]
PRIVATE = ".local"
TRANSFER = "transfer"
REVIEW = f"{TRANSFER}/review"
ALLOWLIST = "handoff-allowlist.txt"
MANIFEST = "handoff-manifest.json"
FILES_PREFIX = "files/"
FORMAT, SCHEMA = "pecunia-handoff", 1
SOURCES = ("home", "work")
# The repository files that pin the environment. The manifest names them; it never copies versions out of them.
TOOLCHAIN_PINS = ("scripts/dev-environment.json", "scripts/requirements-runtime.txt",
                  "scripts/requirements-build.txt", "package.json", "package-lock.json")

# Limits well above the private material seen so far (77 files, 1.3 MB, largest file 0.5 MB), checked while reading.
MAX_FILES = 2000
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_TOTAL_BYTES = 64 * 1024 * 1024
MAX_ARCHIVE_BYTES = 64 * 1024 * 1024
MAX_MANIFEST_BYTES = 1024 * 1024
MAX_PATH_CHARS = 200

# Whatever the allowlist says, only reviewed text types travel, and never from these folders or with these words in
# the name: tools, environments, packages, build output, data, review copies and other archives stay where they are.
TEXT_SUFFIXES = frozenset({".md", ".txt", ".json", ".log", ".py", ".iss", ".cjs", ".ps1"})
EXCLUDED_FOLDERS = frozenset({TRANSFER, "handoff-review", ".git", ".venv", "venv", "node_modules", "__pycache__", "tools",
                              "tool", "dist", "build", "work", "staging", "installer-staging", "originals",
                              "profiles", "collaudo-casa", "collaudo-e", "wheels"})
SENSITIVE_NAME_WORDS = frozenset({"key", "keys", "secret", "secrets", "password", "passwords", "passphrase", "token",
                                  "tokens", "credential", "credentials", "preferences", "instance", "session",
                                  "cookie", "cookies", "url", "env"})
# Marks of credentials in a candidate text. A hit stops the export: no scanner can prove that a file has no secret,
# so these only catch the obvious cases; the allowlist review remains the real control.
CREDENTIAL_MARKERS = {
    "private key block": re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY"),
    "GitHub token": re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})"),
    "AWS access key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "API secret key": re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{20,}"),
    "Slack token": re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    "authorization header": re.compile(r"(?i)\bauthorization:\s*(?:bearer|basic)\s+\S{8,}"),
    "Pecunia instance token": re.compile(r'"token"\s*:\s*"[0-9a-f]{32,}"'),
    "private key field": re.compile(r'(?i)"(?:private_?key|secret_?key)"\s*:'),
}
USER_FOLDER = re.compile(r"(?i)\b[a-z]:\\users\\[^\\\s]+|/(?:home|Users)/[^/\s]+")
# Names Windows reserves in every folder, with or without an extension.
RESERVED_NAME = re.compile(r"(?i)^(?:con|prn|aux|nul|conin\$|conout\$|(?:com|lpt)[0-9\u00b9\u00b2\u00b3])(?:\..*)?$")
FORBIDDEN_CHARACTERS = frozenset('<>:"|?*\\\x7f') | frozenset(chr(code) for code in range(32))
READ_ONLY_GIT = ("rev-parse", "symbolic-ref", "status", "check-ignore", "rev-list")
MANIFEST_KEYS = {"format", "schema", "archive_id", "created_utc", "source", "repository", "checkpoint", "toolchain",
                 "not_transferred", "files"}


class HandoffError(Exception):
    """A refusal: the message says what was found and nothing has been written for it."""


# --- Paths -----------------------------------------------------------------------------------------------------------

def check_relative(path, *, pattern: bool = False) -> str:
    """Return a path below the private folder if it means the same single file on Windows, Linux and macOS.

    Forward slashes only, canonical NFC, no empty, "." or ".." segment, no drive, UNC, stream (":"), reserved
    Windows name or trailing dot or space. A pattern may also hold "*" and "?" inside a segment.
    """
    if not isinstance(path, str) or not path or len(path) > MAX_PATH_CHARS:
        raise HandoffError(f"Unusable path: {path!r}")
    if path != unicodedata.normalize("NFC", path):
        raise HandoffError(f"Path not in canonical form: {path!r}")
    forbidden = FORBIDDEN_CHARACTERS - {"*", "?"} if pattern else FORBIDDEN_CHARACTERS
    for part in path.split("/"):
        if part in ("", ".", "..") or part[-1] in ". " or RESERVED_NAME.match(part) or forbidden & set(part):
            raise HandoffError(f"Unsafe or ambiguous path: {path!r}")
    return path


def excluded_folder(folder: str) -> bool:
    """True if a folder path below the private folder crosses an excluded folder. The top-level "work" folder holds
    reviewed activity records and may travel; a "work" folder anywhere deeper is build scratch and never does."""
    return any(part.lower() in EXCLUDED_FOLDERS and not (index == 0 and part == "work")
               for index, part in enumerate(folder.split("/")) if part)


def excluded_reason(path: str) -> str | None:
    """Why a private path may never travel, or None."""
    folder, _, name = path.rpartition("/")
    if excluded_folder(folder):
        return "excluded folder"
    if Path(name).suffix.lower() not in TEXT_SUFFIXES:
        return "not a reviewed text type"
    if SENSITIVE_NAME_WORDS & set(re.split(r"[^a-z0-9]+", name.lower())):
        return "sensitive name"
    return None


def matches(path: str, pattern: str) -> bool:
    """fnmatch segment by segment: "*" never crosses a folder."""
    parts, wanted = path.split("/"), pattern.split("/")
    return len(parts) == len(wanted) and all(fnmatch.fnmatchcase(p, w) for p, w in zip(parts, wanted))


def is_link(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0)
                                               & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def private_root(root: Path) -> Path:
    """The private folder, after checking that neither it nor any folder above it is a link or junction."""
    if os.path.normcase(os.path.realpath(root)) != os.path.normcase(os.path.abspath(root)):
        raise HandoffError("The repository folder is reached through a link or junction.")
    private = root / PRIVATE
    try:
        info = os.lstat(private)
    except FileNotFoundError:
        return private
    if is_link(info) or not stat.S_ISDIR(info.st_mode):
        raise HandoffError(f"{PRIVATE} is not an ordinary folder.")
    return private


def check_destination(private: Path, relative: str) -> os.stat_result | None:
    """Refuse a destination whose folders or file are links, junctions or not ordinary; return the file's lstat."""
    current = private
    parts = relative.split("/")
    for index, part in enumerate(parts):
        current = current / part
        try:
            info = os.lstat(current)
        except FileNotFoundError:
            return None
        last = index == len(parts) - 1
        if is_link(info):
            raise HandoffError(f"Link or junction on the way to {relative}")
        if not last and not stat.S_ISDIR(info.st_mode):
            raise HandoffError(f"Not a folder on the way to {relative}")
        if last:
            if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
                raise HandoffError(f"Not an ordinary single-link file: {relative}")
            return info
    return None


def ensure_folders(private: Path, relative_folder: str) -> Path:
    """Create the folders of a destination one by one, refusing any link met on the way."""
    current = private
    if not current.exists():
        current.mkdir()
    for part in relative_folder.split("/") if relative_folder else []:
        current = current / part
        try:
            info = os.lstat(current)
        except FileNotFoundError:
            current.mkdir()
            info = os.lstat(current)
        if is_link(info) or not stat.S_ISDIR(info.st_mode):
            raise HandoffError(f"Not an ordinary folder: {relative_folder}")
    return current


def write_new(private: Path, relative: str, data: bytes, *, identical_ok: bool = False) -> None:
    """Create one file with exactly these bytes and never overwrite: a private temporary file in the same folder is
    linked to the final name, which fails if that name exists. A crash leaves at most the temporary file."""
    existing = check_destination(private, relative)
    target = private / relative
    if existing is not None:
        if identical_ok and target.read_bytes() == data:
            return
        raise HandoffError(f"File already present: {relative}")
    folder = ensure_folders(private, relative.rpartition("/")[0])
    temporary = folder / f".{target.name}.{secrets.token_hex(6)}.partial"
    try:
        with open(temporary, "xb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.link(temporary, target)
    except FileExistsError:
        raise HandoffError(f"File appeared during the operation: {relative}") from None
    finally:
        temporary.unlink(missing_ok=True)


def replace_existing(private: Path, relative: str, data: bytes, expected_sha256: str) -> None:
    """Replace one file atomically, only if it still has the bytes the approved plan saw."""
    target = private / relative
    folder = target.parent
    temporary = folder / f".{target.name}.{secrets.token_hex(6)}.partial"
    try:
        with open(temporary, "xb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if check_destination(private, relative) is None or sha256(target.read_bytes()) != expected_sha256:
            raise HandoffError(f"Changed since the preview: {relative}")
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# --- Git, read only --------------------------------------------------------------------------------------------------

def git(root: Path, *arguments: str) -> subprocess.CompletedProcess:
    # Only commands that read the local repository; no optional locks, so not even the index is refreshed.
    if arguments[0] not in READ_ONLY_GIT:
        raise AssertionError(f"git {arguments[0]} is not a read-only command")
    environment = dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0")
    try:
        return subprocess.run(["git", "-C", str(root), *arguments], capture_output=True, text=True,
                              encoding="utf-8", stdin=subprocess.DEVNULL, env=environment, check=False)
    except OSError as error:
        raise HandoffError(f"Git cannot be started: {error}") from None


def repository_state(root: Path) -> dict:
    """Branch, exact commit, local changes and the local origin reference (a hint only: no remote is contacted)."""
    top = git(root, "rev-parse", "--show-toplevel")
    if top.returncode != 0 or os.path.normcase(os.path.realpath(top.stdout.strip())) != \
            os.path.normcase(os.path.realpath(root)):
        raise HandoffError("Not run from the Pecunia repository.")
    # A linked private folder is refused before Git is asked to classify it.
    private_root(root)
    head = git(root, "rev-parse", "--verify", "HEAD^{commit}")
    if head.returncode != 0 or not re.fullmatch(r"[0-9a-f]{40}", head.stdout.strip()):
        raise HandoffError("Cannot verify the current Git commit.")
    branch = git(root, "symbolic-ref", "--quiet", "--short", "HEAD")
    changes = git(root, "status", "--porcelain=v1", "--untracked-files=all")
    ignored = git(root, "check-ignore", "-q", PRIVATE + "/")
    # A failed Git command must never read as "no changes" or "not ignored": refuse instead of guessing.
    if branch.returncode not in (0, 1) or changes.returncode != 0 or ignored.returncode not in (0, 1):
        raise HandoffError("Cannot establish the local Git state; nothing was transferred.")
    state = {"commit": head.stdout.strip(), "branch": branch.stdout.strip() if branch.returncode == 0 else None,
             "changes": len(changes.stdout.splitlines()), "private_ignored": ignored.returncode == 0,
             "origin": None}
    if state["branch"]:
        counts = git(root, "rev-list", "--left-right", "--count", f"refs/remotes/origin/{state['branch']}...HEAD")
        if counts.returncode == 0:
            behind, ahead = counts.stdout.split()
            state["origin"] = (int(behind), int(ahead))
    return state


def repository_problems(state: dict) -> list[str]:
    problems = []
    if not state["branch"]:
        problems.append("HEAD is detached: check out a branch.")
    if state["changes"]:
        problems.append(f"The working copy is not clean ({state['changes']} changed or untracked paths).")
    if not state["private_ignored"]:
        problems.append(f"{PRIVATE}/ is not ignored by Git.")
    return problems


# --- Selection ---------------------------------------------------------------------------------------------------

def read_allowlist(private: Path) -> dict:
    """Patterns to include, patterns to leave out ("!") and notes on material that must be kept separately."""
    if check_destination(private, ALLOWLIST) is None:
        raise HandoffError(f"No allowlist: create {PRIVATE}/{ALLOWLIST} (see docs/DEVELOPMENT.md).")
    allowlist = {"include": [], "exclude": [], "not_transferred": []}
    for number, raw in enumerate((private / ALLOWLIST).read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("not-transferred:"):
            allowlist["not_transferred"].append(line.partition(":")[2].strip())
            continue
        excluded = line.startswith("!")
        pattern = line[1:] if excluded else line
        try:
            check_relative(pattern, pattern=True)
        except HandoffError as error:
            raise HandoffError(f"{ALLOWLIST} line {number}: {error}") from None
        allowlist["exclude" if excluded else "include"].append(pattern)
    return allowlist


def expand(private: Path, pattern: str, links: set) -> list[str]:
    """Files matching one pattern, found folder by folder at the pattern's own depth: no recursive walk, no
    descent into excluded folders, and every link or junction met is reported instead of followed."""
    found = [""]
    parts = pattern.split("/")
    for index, part in enumerate(parts):
        last = index == len(parts) - 1
        following = []
        for prefix in found:
            try:
                names = sorted(entry.name for entry in os.scandir(private / prefix if prefix else private))
            except (FileNotFoundError, NotADirectoryError):
                continue
            for name in (n for n in names if fnmatch.fnmatchcase(n, part)):
                relative = f"{prefix}/{name}" if prefix else name
                info = os.lstat(private / relative)
                if is_link(info):
                    links.add(relative)
                elif last and stat.S_ISREG(info.st_mode):
                    following.append(relative)
                elif not last and stat.S_ISDIR(info.st_mode) and not excluded_folder(relative):
                    following.append(relative)
        found = following
    return found


def select(private: Path, allowlist: dict) -> dict:
    """Read every allowed candidate once. Skipped: allowed by a pattern but never carried (type, folder, name,
    size, not UTF-8 text). Blocked: must be resolved before any export (links, hard links, credential marks)."""
    links: set = set()
    candidates = sorted({path for pattern in allowlist["include"] for path in expand(private, pattern, links)})
    selection = {"files": {}, "skipped": [], "blocked": [(path, "link or junction") for path in sorted(links)],
                 "user_folders": []}
    folded = {}
    for path in candidates:
        if any(matches(path, pattern) for pattern in allowlist["exclude"]):
            continue
        try:
            check_relative(path)
        except HandoffError as error:
            selection["blocked"].append((path, str(error)))
            continue
        reason = excluded_reason(path)
        info = os.lstat(private / path)
        if reason is None and info.st_size > MAX_FILE_BYTES:
            reason = "larger than the file limit"
        if reason:
            selection["skipped"].append((path, reason))
            continue
        if info.st_nlink > 1:
            selection["blocked"].append((path, "hard link"))
            continue
        data = (private / path).read_bytes()
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            text = None
        if text is None or "\x00" in text:
            selection["skipped"].append((path, "not UTF-8 text"))
            continue
        marks = [name for name, marker in CREDENTIAL_MARKERS.items() if marker.search(text)]
        if marks:
            selection["blocked"].append((path, "credential mark: " + ", ".join(marks)))
            continue
        if path.casefold() in folded:
            selection["blocked"].append((path, f"same name as {folded[path.casefold()]} on Windows"))
            continue
        folded[path.casefold()] = path
        if USER_FOLDER.search(text):
            selection["user_folders"].append(path)
        selection["files"][path] = (data, info)
    if len(selection["files"]) > MAX_FILES:
        selection["blocked"].append(("(selection)", f"more than {MAX_FILES} files"))
    if sum(len(data) for data, _ in selection["files"].values()) > MAX_TOTAL_BYTES:
        selection["blocked"].append(("(selection)", f"more than {MAX_TOTAL_BYTES} bytes"))
    return selection


# --- Archive -----------------------------------------------------------------------------------------------------

def no_duplicate_keys(pairs):
    keys = [key for key, _ in pairs]
    if len(keys) != len(set(keys)):
        raise HandoffError("Manifest with a repeated key.")
    return dict(pairs)


def parse_manifest(data: bytes) -> dict:
    try:
        manifest = json.loads(data.decode("utf-8"), object_pairs_hook=no_duplicate_keys)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise HandoffError("The manifest is not valid JSON.") from None
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
        raise HandoffError("Not a Pecunia handoff manifest.")
    if manifest.get("schema") != SCHEMA or type(manifest.get("schema")) is not int:
        raise HandoffError(f"Unsupported manifest schema {manifest.get('schema')!r}; this tool reads schema {SCHEMA}.")
    hexadecimal = lambda value, length: isinstance(value, str) and re.fullmatch(f"[0-9a-f]{{{length}}}", value)
    repository, toolchain, files = manifest.get("repository"), manifest.get("toolchain"), manifest.get("files")
    valid = (set(manifest) == MANIFEST_KEYS and hexadecimal(manifest["archive_id"], 32)
             and isinstance(manifest["created_utc"], str)
             and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", manifest["created_utc"])
             and manifest["source"] in SOURCES
             and isinstance(repository, dict) and set(repository) == {"commit", "branch"}
             and hexadecimal(repository["commit"], 40) and isinstance(repository["branch"], str)
             and re.fullmatch(r"[A-Za-z0-9._/-]{1,100}", repository["branch"]) and ".." not in repository["branch"]
             and isinstance(toolchain, dict) and set(toolchain) == {"pins", "note"}
             and isinstance(toolchain["pins"], list) and all(isinstance(pin, str) for pin in toolchain["pins"])
             and isinstance(toolchain["note"], str)
             and isinstance(manifest["not_transferred"], list)
             and all(isinstance(note, str) and len(note) <= 500 for note in manifest["not_transferred"])
             and isinstance(files, list) and len(files) <= MAX_FILES)
    if not valid:
        raise HandoffError("The manifest does not follow schema 1.")
    paths = []
    for entry in files:
        if not (isinstance(entry, dict) and set(entry) == {"path", "size", "sha256"}
                and type(entry["size"]) is int and 0 <= entry["size"] <= MAX_FILE_BYTES
                and hexadecimal(entry["sha256"], 64)):
            raise HandoffError("A manifest file entry does not follow schema 1.")
        check_relative(entry["path"])
        if excluded_reason(entry["path"]):
            raise HandoffError(f"The manifest lists a path that never travels: {entry['path']}")
        paths.append(entry["path"])
    if paths != sorted(set(paths)) or len({path.casefold() for path in paths}) != len(paths):
        raise HandoffError("Manifest paths are repeated, unsorted or collide on Windows.")
    if sum(entry["size"] for entry in files) > MAX_TOTAL_BYTES:
        raise HandoffError("The archive declares more than the total limit.")
    if manifest["checkpoint"] not in paths:
        raise HandoffError("The manifest's checkpoint is not among its files.")
    return manifest


def read_member(archive: zipfile.ZipFile, info: zipfile.ZipInfo, limit: int) -> bytes:
    """The real bytes of one member, read in blocks and stopped as soon as they exceed the limit."""
    chunks, size = [], 0
    try:
        with archive.open(info) as stream:
            while chunk := stream.read(64 * 1024):
                size += len(chunk)
                if size > limit:
                    raise HandoffError(f"Member larger than declared or allowed: {info.orig_filename}")
                chunks.append(chunk)
    except (zipfile.BadZipFile, zipfile.LargeZipFile, EOFError, ValueError, NotImplementedError) as error:
        raise HandoffError(f"Damaged member {info.orig_filename}: {error}") from None
    return b"".join(chunks)


def read_archive(path: Path) -> dict:
    """Validate an archive completely in memory and return its manifest, files and SHA-256; nothing is extracted."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        raise HandoffError(f"No such archive: {path}") from None
    if is_link(info) or not stat.S_ISREG(info.st_mode):
        raise HandoffError("The archive is not an ordinary file.")
    if info.st_size > MAX_ARCHIVE_BYTES:
        raise HandoffError("The archive is larger than the limit.")
    data = path.read_bytes()  # hashed and parsed from the same bytes
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise HandoffError("Not a valid ZIP archive.") from None
    members = archive.infolist()
    names = [member.orig_filename for member in members]
    if MANIFEST not in names:
        if "SHA256SUMS.txt" in names:
            raise HandoffError("Legacy continuation archive without a schema 1 manifest: it cannot be imported. "
                               "Recover it by hand as before (verify SHA256SUMS.txt, copy without overwriting).")
        raise HandoffError("No handoff manifest in the archive.")
    if len(members) > MAX_FILES + 1:
        raise HandoffError("Too many members.")
    by_name, folded = {}, set()
    for member in members:
        name = member.orig_filename
        mode = member.external_attr >> 16
        if member.flag_bits & 0x1:
            raise HandoffError(f"Encrypted member: {name}")
        if member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise HandoffError(f"Unsupported compression: {name}")
        # Only a declared file type counts: many ZIP writers store permission bits without one.
        if member.is_dir() or stat.S_IFMT(mode) not in (0, stat.S_IFREG):
            raise HandoffError(f"Not an ordinary file: {name}")
        check_relative(name)
        if name in by_name or name.casefold() in folded:
            raise HandoffError(f"Repeated or colliding member: {name}")
        by_name[name] = member
        folded.add(name.casefold())
    manifest = parse_manifest(read_member(archive, by_name[MANIFEST], MAX_MANIFEST_BYTES))
    expected = {MANIFEST} | {FILES_PREFIX + entry["path"] for entry in manifest["files"]}
    missing, extra = sorted(expected - set(by_name)), sorted(set(by_name) - expected)
    if missing or extra:
        raise HandoffError(f"Members differ from the manifest. Missing: {', '.join(missing) or 'none'}. "
                           f"Extra: {', '.join(extra) or 'none'}.")
    files = {}
    for entry in manifest["files"]:
        content = read_member(archive, by_name[FILES_PREFIX + entry["path"]], entry["size"])
        if len(content) != entry["size"] or sha256(content) != entry["sha256"]:
            raise HandoffError(f"Size or SHA-256 differs from the manifest: {entry['path']}")
        files[entry["path"]] = content
    return {"manifest": manifest, "files": files, "sha256": sha256(data), "size": len(data)}


# --- Commands ----------------------------------------------------------------------------------------------------

def export(root: Path, source: str, checkpoint: str) -> Path:
    state = repository_state(root)
    problems = repository_problems(state)
    if problems:
        raise HandoffError("Export refused: " + " ".join(problems))
    private = private_root(root)
    allowlist = read_allowlist(private)
    selection = select(private, allowlist)
    if selection["blocked"]:
        raise HandoffError("Export refused; resolve or leave out with '!' in the allowlist:\n"
                           + "\n".join(f"  {path}: {reason}" for path, reason in selection["blocked"]))
    if checkpoint not in selection["files"]:
        raise HandoffError(f"The checkpoint {checkpoint} is not among the selected files.")
    created = datetime.now(timezone.utc).replace(microsecond=0)
    archive_id = uuid.uuid4().hex
    manifest = {
        "format": FORMAT, "schema": SCHEMA, "archive_id": archive_id,
        "created_utc": created.strftime("%Y-%m-%dT%H:%M:%SZ"), "source": source,
        "repository": {"commit": state["commit"], "branch": state["branch"]}, "checkpoint": checkpoint,
        "toolchain": {"pins": [pin for pin in TOOLCHAIN_PINS if (root / pin).is_file()],
                      "note": "Required and qualified versions are in these files at the commit; observations are in "
                              "the private reports carried here. Nothing in this archive qualifies a machine."},
        "not_transferred": allowlist["not_transferred"],
        "files": [{"path": path, "size": len(data), "sha256": sha256(data)}
                  for path, (data, _) in sorted(selection["files"].items())],
    }
    transfer = ensure_folders(private, TRANSFER)
    name = f"pecunia-handoff-{created:%Y%m%dT%H%M%SZ}-{state['commit'][:12]}-{source}-{archive_id[:8]}.zip"
    final = transfer / name
    if final.exists() or (transfer / (name + ".sha256")).exists():
        raise HandoffError(f"Archive already present: {name}")
    temporary = transfer / f".{name}.partial"
    stamp = created.timetuple()[:6]
    try:
        with open(temporary, "xb") as handle:
            with zipfile.ZipFile(handle, "w", zipfile.ZIP_DEFLATED) as archive:
                entries = [(MANIFEST, (json.dumps(manifest, indent=1, ensure_ascii=False) + "\n").encode("utf-8"))]
                entries += [(FILES_PREFIX + path, data) for path, (data, _) in sorted(selection["files"].items())]
                for member, data in entries:
                    info = zipfile.ZipInfo(member, date_time=stamp)
                    info.compress_type = zipfile.ZIP_DEFLATED
                    info.external_attr = (stat.S_IFREG | 0o644) << 16
                    archive.writestr(info, data)
            handle.flush()
            os.fsync(handle.fileno())
        # A file that changed while it was read, or a commit made meanwhile, makes the export invalid.
        for path, (_, before) in selection["files"].items():
            after = os.lstat(private / path)
            if (after.st_size, after.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
                raise HandoffError(f"Export invalid: {path} changed while it was exported.")
        if repository_state(root) != state:
            raise HandoffError("Export invalid: the repository changed during the export.")
        written = read_archive(temporary)
        if written["files"] != {path: data for path, (data, _) in selection["files"].items()}:
            raise HandoffError("Export invalid: the archive does not hold the selected bytes.")
        os.link(temporary, final)
    finally:
        temporary.unlink(missing_ok=True)
    digest = sha256(final.read_bytes())
    with open(transfer / (name + ".sha256"), "x", encoding="utf-8", newline="\n") as sidecar:
        sidecar.write(f"{digest}  {name}\n")
    print(f"Archive {PRIVATE}/{TRANSFER}/{name}")
    print(f"  {len(selection['files'])} files, commit {state['commit']} on {state['branch']}, source {source}")
    print(f"  SHA-256 {digest} (also in {name}.sha256)")
    print("Copy it through a private channel and check this SHA-256 on the other PC before importing.")
    return final


def build_plan(root: Path, archive: dict, keep: list, replace: list) -> dict:
    """Compare the archive with this working copy without writing anything."""
    manifest = archive["manifest"]
    state = repository_state(root)
    problems = repository_problems(state)
    if state["commit"] != manifest["repository"]["commit"]:
        problems.append(f"The archive is for commit {manifest['repository']['commit']}; "
                        f"this working copy is at {state['commit']}.")
    if state["branch"] != manifest["repository"]["branch"]:
        problems.append(f"The archive is for branch {manifest['repository']['branch']}; "
                        f"this working copy is on {state['branch']}.")
    private = private_root(root)
    entries = []
    for path, data in sorted(archive["files"].items()):
        existing = check_destination(private, path)
        local = sha256((private / path).read_bytes()) if existing else None
        if local is None:
            action = "add"
        elif local == sha256(data):
            action = "identical"
        else:
            action = "replace" if path in replace else "keep" if path in keep else "undecided"
        entries.append({"path": path, "action": action, "local": local, "incoming": sha256(data)})
    conflicts = {entry["path"] for entry in entries if entry["local"] not in (None, entry["incoming"])}
    for path in set(keep) | set(replace):
        if path not in conflicts:
            problems.append(f"{path} is not a conflict in this plan.")
    for path in set(keep) & set(replace):
        problems.append(f"{path} cannot be both kept and replaced.")
    canonical = json.dumps({"archive": archive["sha256"], "commit": state["commit"], "entries": entries},
                           sort_keys=True).encode("utf-8")
    return {"state": state, "problems": problems, "entries": entries, "digest": sha256(canonical)[:16]}


def print_plan(archive: dict, plan: dict, label: str) -> None:
    manifest = archive["manifest"]
    print(f"Archive {label}: SHA-256 {archive['sha256']}, valid (schema {SCHEMA}, {len(archive['files'])} files)")
    print(f"  from {manifest['source']}, {manifest['created_utc']}, commit {manifest['repository']['commit']} "
          f"on {manifest['repository']['branch']}, checkpoint {manifest['checkpoint']}")
    counts = {}
    for entry in plan["entries"]:
        counts[entry["action"]] = counts.get(entry["action"], 0) + 1
    print("  plan: " + ", ".join(f"{action} {count}" for action, count in sorted(counts.items())))
    for entry in plan["entries"]:
        if entry["action"] == "add":
            print(f"    add        {entry['path']}  {entry['incoming'][:12]}")
        elif entry["action"] != "identical":
            print(f"    {entry['action']:<10} {entry['path']}  here {entry['local'][:12]}  "
                  f"archive {entry['incoming'][:12]}")
    for note in manifest["not_transferred"]:
        print(f"  not transferred: {note}")
    print(f"  environment pins in the repository: {', '.join(manifest['toolchain']['pins'])}")
    print("  The archive qualifies nothing on this PC: check the environment with scripts/dev.ps1 check.")
    for problem in plan["problems"]:
        print(f"  BLOCKED: {problem}")


def status(root: Path, archive_path: Path | None) -> int:
    state = repository_state(root)
    origin = ("no local origin reference" if state["origin"] is None else
              f"local origin/{state['branch']}: behind {state['origin'][0]}, ahead {state['origin'][1]} "
              "(local reference only; no remote contacted)")
    print(f"Repository: branch {state['branch'] or '(detached)'}, commit {state['commit']}, "
          f"{'clean' if not state['changes'] else str(state['changes']) + ' changed or untracked paths'}; {origin}")
    private = private_root(root)
    try:
        selection = select(private, read_allowlist(private))
    except HandoffError as error:
        print(f"Private material: {error}")
        selection = None
    if selection is not None:
        size = sum(len(data) for data, _ in selection["files"].values())
        print(f"Private material: {len(selection['files'])} files, {size} bytes selected by {ALLOWLIST}")
        for path, reason in selection["skipped"]:
            print(f"  skipped  {path}: {reason}")
        for path, reason in selection["blocked"]:
            print(f"  BLOCKED  {path}: {reason}")
        if selection["user_folders"]:
            print(f"  note: {len(selection['user_folders'])} selected files mention a user folder path")
    blocks = repository_problems(state) + (["allowlist"] if selection is None else [])
    blocks += ["blocked files"] if selection and selection["blocked"] else []
    print("Export: " + ("possible (give --source and --checkpoint)" if not blocks else
                        "not possible now: " + " ".join(blocks)))
    transfer = private / TRANSFER
    names = sorted(p.name for p in transfer.glob("*.zip")) if transfer.is_dir() else []
    print(f"Archives in {PRIVATE}/{TRANSFER} (none is chosen automatically): {', '.join(names) or 'none'}")
    if archive_path is not None:
        try:
            archive = read_archive(archive_path)
        except HandoffError as error:
            print(f"Archive {archive_path.name}: REFUSED: {error}")
            return 1
        print_plan(archive, build_plan(root, archive, [], []), archive_path.name)
    return 0


def import_archive(root: Path, archive_path: Path, keep: list, replace: list, approved: str | None,
                   *, plan_json: bool = False) -> int:
    if plan_json and approved is not None:
        raise HandoffError("JSON output is available only for a read-only preview.")
    archive = read_archive(archive_path)
    plan = build_plan(root, archive, keep, replace)
    if plan_json:
        # Front ends read the actions and the exact plan identifier from here instead of parsing the text preview.
        manifest = archive["manifest"]
        print(json.dumps({"archive_sha256": archive["sha256"], "repository": manifest["repository"],
                          "checkpoint": manifest["checkpoint"], "source": manifest["source"],
                          "created_utc": manifest["created_utc"], "not_transferred": manifest["not_transferred"],
                          "plan": plan}, ensure_ascii=True))
        return 1 if plan["problems"] else 0
    if approved is None:
        print_plan(archive, plan, archive_path.name)
        undecided = [entry["path"] for entry in plan["entries"] if entry["action"] == "undecided"]
        if undecided:
            print(f"  {len(undecided)} conflicts: add --keep PATH (keep this PC's file, save the archive's copy for "
                  "review) or --replace PATH (take the archive's file, save this PC's copy) for each.")
        if plan["problems"] or undecided:
            print("Preview only: this plan cannot be applied.")
            return 1 if plan["problems"] else 0
        print(f"Preview only, nothing written. Plan {plan['digest']}: to apply exactly this plan, repeat the "
              f"command with --apply {plan['digest']}")
        return 0
    if approved != plan["digest"]:
        raise HandoffError(f"The plan changed since the preview (now {plan['digest']}); preview again.")
    if plan["problems"] or any(entry["action"] == "undecided" for entry in plan["entries"]):
        raise HandoffError("The plan has blocks or undecided conflicts; preview again.")
    private = ensure_folders(private_root(root), "")
    review = f"{REVIEW}/{archive['manifest']['archive_id']}"
    pending = [entry for entry in plan["entries"] if entry["action"] != "identical"]
    done = []
    try:
        for entry in pending:
            path, data = entry["path"], archive["files"][entry["path"]]
            if entry["action"] == "add":
                write_new(private, path, data)
            elif entry["action"] == "replace":
                write_new(private, f"{review}/previous/{path}", (private / path).read_bytes(), identical_ok=True)
                replace_existing(private, path, data, entry["local"])
            else:  # keep: this PC's file stays; the archive's version waits for a manual reconciliation
                write_new(private, f"{review}/incoming/{path}", data, identical_ok=True)
            done.append(entry)
    except (OSError, HandoffError) as error:
        print(f"Stopped at {entry['path']}: {error}")
        print(f"Applied {len(done)} of {len(pending)}: " + (", ".join(e["path"] for e in done) or "none"))
        print("Not applied: " + ", ".join(e["path"] for e in pending[len(done):]))
        print("Originals and saved copies are kept. Preview again to continue: applied files now show as identical.")
        return 1
    for entry in done:
        print(f"  {entry['action']:<8} {entry['path']}")
    if any(entry["action"] in ("keep", "replace") for entry in done):
        print(f"Copies kept in {PRIVATE}/{review}/ (incoming: archive versions to reconcile; previous: replaced files)")
    print(f"Applied plan {plan['digest']}: {len(done)} files written, "
          f"{len(plan['entries']) - len(pending)} already identical. Nothing was deleted.")
    return 0


def main(argv=None, root: Path = REPOSITORY) -> int:
    parser = argparse.ArgumentParser(prog="handoff.py", description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    exporting = commands.add_parser("export", help="write a new archive of the allowed private material")
    exporting.add_argument("--source", required=True, choices=SOURCES, help="the PC you are leaving")
    exporting.add_argument("--checkpoint", required=True,
                           help=f"the current checkpoint, as a path below {PRIVATE} (for example "
                                "project-handoff/CHECKPOINT.md)")
    showing = commands.add_parser("status", help="show the state of this PC and, optionally, check an archive")
    showing.add_argument("--archive", type=Path, help="an archive to check (read only)")
    importing = commands.add_parser("import", help="preview, then apply, an archive")
    importing.add_argument("--archive", type=Path, required=True, help="the archive to import")
    importing.add_argument("--keep", action="append", default=[], metavar="PATH",
                           help="conflict: keep this PC's file; the archive's copy is saved for review")
    importing.add_argument("--replace", action="append", default=[], metavar="PATH",
                           help="conflict: take the archive's file; this PC's copy is saved first")
    importing.add_argument("--apply", metavar="PLAN", help="apply the previewed plan with this identifier")
    importing.add_argument("--plan-json", action="store_true",
                           help="print the read-only preview as JSON (for scripts/import-handoff.ps1)")
    arguments = parser.parse_args(argv)
    try:
        if arguments.command == "export":
            export(root, arguments.source, arguments.checkpoint)
            return 0
        if arguments.command == "status":
            return status(root, arguments.archive)
        return import_archive(root, arguments.archive, arguments.keep, arguments.replace, arguments.apply,
                              plan_json=arguments.plan_json)
    except HandoffError as error:
        print(f"handoff: refused: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
