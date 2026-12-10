"""Release discovery and authentication: GitHub Releases over HTTPS, the signed release manifest and ISSigTool.

Trust boundaries (docs/UPDATES.md):

- Everything received from the network is untrusted data: sizes are bounded, JSON is parsed strictly, and nothing
  received becomes a URL, a path, a command or HTML. Download URLs are rebuilt from the configured repository and
  the exact expected asset names, and the API's own URL must match them.
- HTTPS (with the system's certificate verification) protects the transport; it does not prove who published a
  release. A release is accepted only after `release-manifest.json` verifies with the official ISSigTool against
  the public key built into Pecunia. The manifest then binds version, platform, package names, sizes and SHA-256.
  The digest reported by GitHub is only cross-checked; it is never treated as proof.
- Only the 30 most recent releases are listed, drafts and prereleases are ignored, and only stable tags
  `vMAJOR.MINOR.PATCH` newer than the running version are candidates: no downgrade and no reinstall.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import secrets
import ssl
import stat
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from pecunia import distribution

API_HOST = "api.github.com"
DOWNLOAD_HOST = "github.com"
# GitHub answers an asset download with one redirect to its storage host (observed: release-assets.githubusercontent.com;
# objects.githubusercontent.com is the earlier host). No other host is ever contacted.
ASSET_STORAGE_HOSTS = frozenset(("release-assets.githubusercontent.com", "objects.githubusercontent.com"))
MAX_REDIRECTS = 3
RELEASES_PER_PAGE = 30
RELEASE_LIST_LIMIT = 1024 * 1024
MANIFEST_NAME = "release-manifest.json"
SIGNATURE_NAME = MANIFEST_NAME + ".issig"
MANIFEST_LIMIT = 16 * 1024
SIGNATURE_LIMIT = 4 * 1024
PACKAGE_LIMIT = 512 * 1024 * 1024
NOTES_LIMIT = 20000  # characters of release notes kept for display
SOCKET_TIMEOUT = 10.0  # seconds for each connect or read
CHECK_DEADLINE = 30.0  # seconds for a whole update check
BLOCK_SIZE = 64 * 1024
USER_AGENT = "Pecunia-update-check"  # GitHub requires a User-Agent; it carries no version or machine identifier
VERIFIER_TIMEOUT = 20.0

_TAG = re.compile(r"v(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})")
_LOCAL_VERSION = re.compile(r"(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})(-[0-9A-Za-z.-]{1,40})?")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_DIGEST = re.compile(r"sha256:([0-9a-f]{64})")


class ReleaseError(Exception):
    """A stable code for the interface (errors.update.<...>); never network text, URLs or paths."""
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


# Versions


def stable_tag_version(tag: object) -> tuple[int, int, int] | None:
    """(major, minor, patch) of a stable tag `vMAJOR.MINOR.PATCH`; None for anything else."""
    if type(tag) is not str:
        return None
    match = _TAG.fullmatch(tag)
    return tuple(int(part) for part in match.groups()) if match else None


def local_version(text: str) -> tuple[tuple[int, int, int], bool]:
    """The running version and whether it is a pre-release (`1.0.0-dev` comes before `1.0.0`)."""
    match = _LOCAL_VERSION.fullmatch(text)
    if not match:
        raise ReleaseError("update.not_configured")
    return tuple(int(part) for part in match.groups()[:3]), match.group(4) is not None


def is_newer(candidate: tuple[int, int, int], running: str) -> bool:
    """Numeric comparison by component (1.10.0 > 1.9.9); a stable release is newer than its own pre-release."""
    base, prerelease = local_version(running)
    return candidate > base or (candidate == base and prerelease)


def version_text(version: tuple[int, int, int]) -> str:
    return "%d.%d.%d" % version


def package_name(version: str, kind: str) -> str:
    suffix = {"portable": "portable.zip", "installed": "setup.exe"}[kind]
    return f"Pecunia-{version}-{distribution.PLATFORM}-{suffix}"


# Configuration


@dataclass(frozen=True)
class Channel:
    """The official release source. Built from pecunia.project for the product; tests pass synthetic values."""
    repository: str
    public_key: dict
    verifier: "IssigVerifier"

    def releases_url(self) -> str:
        return f"https://{API_HOST}/repos/{self.repository}/releases?per_page={RELEASES_PER_PAGE}"

    def asset_url(self, tag: str, name: str) -> str:
        return f"https://{DOWNLOAD_HOST}/{self.repository}/releases/download/{tag}/{name}"

    def changelog_url(self, tag: str) -> str:
        return f"https://{DOWNLOAD_HOST}/{self.repository}/releases/tag/{tag}"

    def releases_page_url(self) -> str:
        return f"https://{DOWNLOAD_HOST}/{self.repository}/releases"


# Transport


def default_connection(host: str) -> http.client.HTTPConnection:
    """HTTPS with the system's trusted certificates and host-name verification (ssl.create_default_context)."""
    return http.client.HTTPSConnection(host, 443, timeout=SOCKET_TIMEOUT, context=ssl.create_default_context())


class Transport:
    """Bounded HTTPS GET with an explicit redirect policy. `connect(host)` is injected by tests only."""

    def __init__(self, connect=default_connection, clock=time.monotonic):
        self._connect = connect
        self._clock = clock

    def get(self, url: str, *, accept: str, limit: int, deadline: float, allowed_redirect_hosts=frozenset(),
            expected_size: int | None = None, progress=None, cancelled=lambda: False, sink=None) -> bytes:
        hops = 0
        while True:
            parts = _https_url(url)
            connection = None
            try:
                connection = self._connect(parts.hostname)
                connection.request("GET", parts.path + ("?" + parts.query if parts.query else ""), headers={
                    "Host": parts.hostname, "User-Agent": USER_AGENT, "Accept": accept,
                    "Accept-Encoding": "identity", "X-GitHub-Api-Version": "2022-11-28"})
                response = connection.getresponse()
                if response.status in (301, 302, 303, 307, 308):
                    location = response.getheader("Location")
                    response.close()
                    hops += 1
                    if hops > MAX_REDIRECTS or type(location) is not str:
                        raise ReleaseError("update.response_invalid")
                    target = _https_url(location)  # absolute https only: no relative, no downgrade
                    if target.hostname not in allowed_redirect_hosts:
                        raise ReleaseError("update.response_invalid")
                    url = location
                    continue
                if response.status in (403, 429) and (response.status == 429 or
                                                     response.getheader("X-RateLimit-Remaining") == "0"):
                    raise ReleaseError("update.rate_limited")
                if response.status != 200:
                    raise ReleaseError("update.response_invalid")
                if (response.getheader("Content-Encoding") or "identity").lower() != "identity":
                    raise ReleaseError("update.response_invalid")
                declared = response.getheader("Content-Length")
                if declared is not None:
                    if not declared.isascii() or not declared.isdecimal() or int(declared) > limit:
                        raise ReleaseError("update.response_invalid")
                    if expected_size is not None and int(declared) != expected_size:
                        raise ReleaseError("update.package_invalid")
                return self._read(response, limit, deadline, progress, cancelled, sink)
            except ReleaseError:
                raise
            except TimeoutError:
                raise ReleaseError("update.timeout") from None
            except (OSError, http.client.HTTPException, ssl.SSLError):
                # Name resolution, refused or reset connections and certificate failures all mean that the
                # service could not be reached safely. Being offline is not proven by any of them.
                raise ReleaseError("update.network") from None
            finally:
                if connection is not None:
                    connection.close()

    def _read(self, response, limit, deadline, progress, cancelled, sink=None):
        received = bytearray()
        count = 0
        while True:
            if cancelled():
                raise ReleaseError("update.cancelled")
            if self._clock() > deadline:
                raise ReleaseError("update.timeout")
            block = response.read(min(BLOCK_SIZE, limit + 1 - count))
            # A read can finish after the deadline, including an empty final read. Do not accept its result.
            if self._clock() > deadline:
                raise ReleaseError("update.timeout")
            if not block:
                return bytes(received)
            count += len(block)
            if count > limit:
                raise ReleaseError("update.response_invalid")
            if sink is None:
                received += block
            else:
                sink.write(block)
            if progress is not None:
                progress(count)


def _https_url(url: str):
    if type(url) is not str or len(url) > 2048 or not url.isascii() or any(c in url for c in "\\ \r\n\t"):
        raise ReleaseError("update.response_invalid")
    parts = urlsplit(url)
    if (parts.scheme != "https" or not parts.hostname or parts.username or parts.password
            or parts.fragment or parts.port is not None or not parts.path.startswith("/")
            or parts.hostname != parts.netloc):
        raise ReleaseError("update.response_invalid")
    return parts


# Strict JSON


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate key")
        result[key] = value
    return result


def _reject_constant(value):
    raise ValueError("Non-JSON constant")


def _json(raw: bytes):
    try:
        if raw.startswith(b"\xef\xbb\xbf"):
            raise ValueError("BOM")
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs, parse_constant=_reject_constant)
    except (ValueError, UnicodeError, RecursionError):
        raise ReleaseError("update.response_invalid") from None


# Discovery


@dataclass(frozen=True)
class Package:
    distribution: str
    file_name: str
    size: int
    sha256: str
    url: str


@dataclass(frozen=True)
class Offer:
    """A newer release whose signed manifest verified. `packages` maps portable/installed to its package."""
    version: str
    tag: str
    notes: str
    changelog_url: str
    packages: dict = field(repr=False)
    published_at: str | None = None


def discover(channel: Channel, running_version: str, transport: Transport, scratch: Path, *,
             clock=time.monotonic, deadline=None) -> Offer | None:
    """Return the verified newest offer, or None when no stable release is newer than the running version."""
    deadline = clock() + CHECK_DEADLINE if deadline is None else deadline
    raw = transport.get(channel.releases_url(), accept="application/vnd.github+json", limit=RELEASE_LIST_LIMIT,
                        deadline=deadline, allowed_redirect_hosts=frozenset((API_HOST,)))
    releases = _json(raw)
    if type(releases) is not list or len(releases) > RELEASES_PER_PAGE:
        raise ReleaseError("update.response_invalid")
    best = None
    for release in releases:
        if (type(release) is not dict or type(release.get("draft")) is not bool
                or type(release.get("prerelease")) is not bool):
            raise ReleaseError("update.response_invalid")
        if release["draft"] or release["prerelease"]:
            continue
        version = stable_tag_version(release.get("tag_name"))
        if version is None:
            continue  # not a release of this convention: never guessed
        if best is None or version > best[0]:
            best = (version, release)
    if clock() >= deadline:
        raise ReleaseError("update.timeout")
    if best is None or not is_newer(best[0], running_version):
        return None
    version, release = version_text(best[0]), best[1]
    tag = "v" + version
    assets = _release_assets(channel, release, tag, version)
    manifest_raw = transport.get(assets[MANIFEST_NAME]["url"], accept="application/octet-stream",
                                 limit=MANIFEST_LIMIT, deadline=deadline, expected_size=assets[MANIFEST_NAME]["size"],
                                 allowed_redirect_hosts=ASSET_STORAGE_HOSTS)
    signature_raw = transport.get(assets[SIGNATURE_NAME]["url"], accept="application/octet-stream",
                                  limit=SIGNATURE_LIMIT, deadline=deadline,
                                  expected_size=assets[SIGNATURE_NAME]["size"],
                                  allowed_redirect_hosts=ASSET_STORAGE_HOSTS)
    if len(manifest_raw) != assets[MANIFEST_NAME]["size"] or len(signature_raw) != assets[SIGNATURE_NAME]["size"]:
        raise ReleaseError("update.response_invalid")
    # Authenticity first: nothing in the manifest is used before its exact bytes verify.
    remaining = deadline - clock()
    if remaining <= 0:
        raise ReleaseError("update.timeout")
    channel.verifier.verify(scratch, manifest_raw, signature_raw, channel.public_key,
                            timeout=min(VERIFIER_TIMEOUT, remaining))
    if clock() >= deadline:
        raise ReleaseError("update.timeout")
    packages = parse_manifest(manifest_raw, version)
    result = {}
    for kind, package in packages.items():
        asset = assets[package["file_name"]]
        if asset["size"] != package["size"]:
            raise ReleaseError("update.response_invalid")
        if asset["digest"] is not None and asset["digest"] != package["sha256"]:
            raise ReleaseError("update.response_invalid")
        result[kind] = Package(kind, package["file_name"], package["size"], package["sha256"], asset["url"])
    offer = Offer(version, tag, release_notes(release.get("body")), channel.changelog_url(tag), result,
                  release_published_at(release.get("published_at")))
    if clock() >= deadline:
        raise ReleaseError("update.timeout")
    return offer


def release_published_at(value: object) -> str | None:
    """Keep a valid GitHub UTC timestamp for display only; missing or invalid metadata cannot refuse an update."""
    if type(value) is not str or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", value):
        return None
    try:
        instant = datetime.fromisoformat(value)
    except ValueError:
        return None
    # Some ISO spellings normalise into a different day; retain only the native GitHub spelling.
    return value if instant.isoformat(timespec="seconds").replace("+00:00", "Z") == value else None


def _release_assets(channel, release, tag, version):
    """The four expected assets of one release, each exactly once; other assets are ignored."""
    wanted = {MANIFEST_NAME, SIGNATURE_NAME, package_name(version, "portable"), package_name(version, "installed")}
    assets = release.get("assets")
    if type(assets) is not list or len(assets) > 100:
        raise ReleaseError("update.response_invalid")
    found = {}
    for asset in assets:
        if type(asset) is not dict or type(asset.get("name")) is not str:
            raise ReleaseError("update.response_invalid")
        name = asset["name"]
        if name not in wanted:
            continue
        if name in found:
            raise ReleaseError("update.response_invalid")
        size, digest, url = asset.get("size"), asset.get("digest"), channel.asset_url(tag, name)
        if (type(size) is not int or not 0 < size <= PACKAGE_LIMIT or asset.get("state") != "uploaded"
                or asset.get("browser_download_url") != url):
            raise ReleaseError("update.response_invalid")
        if digest is not None:
            match = _DIGEST.fullmatch(digest) if type(digest) is str else None
            if match is None:
                raise ReleaseError("update.response_invalid")
            digest = match.group(1)
        found[name] = {"size": size, "digest": digest, "url": url}
    if set(found) != wanted:
        raise ReleaseError("update.response_invalid")
    return found


def release_notes(body: object) -> str:
    """Plain text for display only: control characters removed, length bounded. Never parsed as HTML or Markdown."""
    if body is None:
        return ""
    if type(body) is not str:
        raise ReleaseError("update.response_invalid")
    text = body.replace("\r\n", "\n").replace("\r", "\n")
    text = "".join(c for c in text if c in "\n\t" or (c >= " " and not 0x7f <= ord(c) <= 0x9f
                                                      and c not in "  ‪‫‬‭‮"
                                                      "⁦⁧⁨⁩"))
    return text[:NOTES_LIMIT]


def parse_manifest(raw: bytes, version: str) -> dict:
    """Validate the authenticated manifest strictly: exact keys and types, one package of each distribution."""
    if len(raw) > MANIFEST_LIMIT:
        raise ReleaseError("update.manifest_invalid")
    try:
        data = _json(raw)
    except ReleaseError:
        raise ReleaseError("update.manifest_invalid") from None
    if (type(data) is not dict or set(data) != {"format", "format_version", "version", "platform", "packages"}
            or data["format"] != "pecunia-release-manifest" or type(data["format_version"]) is not int
            or data["format_version"] != 1 or data["version"] != version
            or data["platform"] != distribution.PLATFORM or type(data["packages"]) is not list
            or len(data["packages"]) != 2):
        raise ReleaseError("update.manifest_invalid")
    packages = {}
    for package in data["packages"]:
        if (type(package) is not dict or set(package) != {"distribution", "file_name", "size", "sha256"}
                or package["distribution"] not in ("portable", "installed") or package["distribution"] in packages
                or package["file_name"] != package_name(version, package["distribution"])
                or type(package["size"]) is not int or not 0 < package["size"] <= PACKAGE_LIMIT
                or type(package["sha256"]) is not str or not _HEX64.fullmatch(package["sha256"])):
            raise ReleaseError("update.manifest_invalid")
        packages[package["distribution"]] = package
    return packages


def manifest_bytes(version: str, packages: list[dict]) -> bytes:
    """The canonical manifest a release publishes (UTF-8, LF). Used by the release procedure and tests."""
    return (json.dumps({"format": "pecunia-release-manifest", "format_version": 1, "version": version,
                        "platform": distribution.PLATFORM, "packages": packages}, indent=1) + "\n").encode("utf-8")


# Verification with ISSigTool


def bundled_verifier_path() -> Path:
    """ISSigTool.exe as packaged next to the pecunia package (scripts/pecunia.spec); never found through PATH."""
    return Path(__file__).resolve().parent.parent / "issigtool" / "ISSigTool.exe"


# The qualified ISSigTool: Inno Setup 6.7.3 release asset (Authenticode publisher Pyrsys B.V.). A different file is
# refused even if it would run: only the qualified bytes are trusted to decide.
ISSIGTOOL_SHA256 = "aea490d45665a88c0c832d25647d21c1b87962efedb25668caec05678e0fd7c6"
ISSIGTOOL_SIZE = 919184


class IssigVerifier:
    """Runs `ISSigTool --key-file=<key> verify <file>` on private copies; only exit code 0 authorises."""

    def __init__(self, tool: Path, sha256: str = ISSIGTOOL_SHA256, size: int = ISSIGTOOL_SIZE, *, run=subprocess.run):
        self.tool, self.sha256, self.size, self._run = tool, sha256, size, run

    def available(self) -> bool:
        try:
            return _file_digest(self.tool, self.size) == self.sha256
        except OSError:
            return False

    def verify(self, scratch: Path, content: bytes, signature: bytes, public_key: dict, *, timeout=VERIFIER_TIMEOUT) -> None:
        deadline = time.monotonic() + min(timeout, VERIFIER_TIMEOUT)
        if not self.available():
            raise ReleaseError("update.verifier_unavailable")
        folder = private_work_folder(scratch, "verify")
        try:
            target = folder / MANIFEST_NAME
            key = folder / "trusted.ispublickey"
            _write_new(target, content)
            _write_new(folder / SIGNATURE_NAME, signature)
            # The same text ISSigTool's export-public-key writes (CRLF). The key comes from the build, never the release.
            _write_new(key, ("format issig-public-key\r\nkey-id %s\r\npublic-x %s\r\npublic-y %s\r\n" % (
                public_key["key-id"], public_key["public-x"], public_key["public-y"])).encode("ascii"))
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ReleaseError("update.timeout")
            try:
                completed = self._run([str(self.tool), "--key-file=" + str(key), "--quiet", "verify", str(target)],
                                      shell=False, cwd=str(folder), stdin=subprocess.DEVNULL,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                      timeout=remaining, check=False,
                                      creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except subprocess.TimeoutExpired:
                raise ReleaseError("update.timeout") from None
            except (OSError, subprocess.SubprocessError):
                raise ReleaseError("update.verifier_unavailable") from None
            # Exit 1 is a failed check (wrong hash, size, name or key, missing or invalid signature file); 2 is a
            # fatal error such as a malformed key file. Both refuse, as does any other code.
            if completed.returncode != 0:
                raise ReleaseError("update.signature_invalid")
            # The verified bytes must still be the ones parsed next.
            if target.read_bytes() != content:
                raise ReleaseError("update.signature_invalid")
            if time.monotonic() >= deadline:
                raise ReleaseError("update.timeout")
        finally:
            remove_work_folder(folder)


# Private work folders under <data>/updates


WORK_FOLDER = re.compile(r"(verify|install|network)-[0-9a-f]{32}")


def updates_folder(data_dir: Path) -> Path:
    """<data>/updates: a subfolder of the private data folder, created on demand; never a link or junction."""
    folder = data_dir / "updates"
    try:
        os.mkdir(folder, 0o700)
    except FileExistsError:
        pass
    info = os.lstat(folder)
    if not stat.S_ISDIR(info.st_mode) or distribution._is_reparse_point(info):
        raise OSError("The updates folder is not a plain folder")
    return folder


def private_work_folder(scratch: Path, purpose: str) -> Path:
    folder = scratch / f"{purpose}-{secrets.token_hex(16)}"
    os.mkdir(folder, 0o700)  # exclusive: never adopts an existing folder
    return folder


def remove_work_folder(folder: Path) -> bool:
    """Remove one of our own work folders and the plain files in it. Returns False and keeps it otherwise
    (for example while a started installer still has its file open)."""
    try:
        info = os.lstat(folder)
        if not stat.S_ISDIR(info.st_mode) or distribution._is_reparse_point(info) or not WORK_FOLDER.fullmatch(folder.name):
            return False
        with os.scandir(folder) as entries:
            for entry in entries:
                entry_info = entry.stat(follow_symlinks=False)
                if not stat.S_ISREG(entry_info.st_mode) or distribution._is_reparse_point(entry_info):
                    return False
        with os.scandir(folder) as entries:
            for entry in entries:
                os.unlink(entry.path)
        os.rmdir(folder)
        return True
    except OSError:
        return False


def _write_new(path: Path, content: bytes) -> None:
    with open(path, "xb") as file:
        file.write(content)
        file.flush()
        os.fsync(file.fileno())


def _file_digest(path: Path, size: int) -> str:
    info = os.lstat(path)
    if not stat.S_ISREG(info.st_mode) or distribution._is_reparse_point(info) or info.st_size != size:
        raise OSError("Unexpected file")
    digest = hashlib.sha256()
    with open(path, "rb") as file:
        opened = os.fstat(file.fileno())
        if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
            raise OSError("The file changed while it was opened")
        for block in iter(lambda: file.read(BLOCK_SIZE), b""):
            digest.update(block)
    return digest.hexdigest()


def file_matches(path: Path, size: int, sha256: str) -> bool:
    try:
        return _file_digest(path, size) == sha256
    except OSError:
        return False
