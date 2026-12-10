"""Update checks, verified downloads and the hand-over to the installer, for one running instance.

The service never holds the engine lock during network work: only the preference reads and writes go through the
SessionManager. One lock of its own protects the small state below; network transfers run outside it.

- A check (manual, or automatic at most once a calendar day when the user enabled it) asks GitHub Releases for the
  newest stable release and verifies its signed manifest (pecunia.releases). Concurrent callers share the check
  that is already running instead of starting another one.
- A newer verified release becomes an offer with a random identifier. Downloading, delivering and installing name
  that identifier only: the browser never chooses a URL, a file name, a path or installer arguments.
- A download is kept in memory and is usable only after its exact size and SHA-256 match the authenticated
  manifest. Portable copies are handed to the browser's ordinary download; nothing is extracted or started.
- An installed copy writes the verified installer to a private work folder, asks the runtime to stop through the
  ordinary shutdown and records the hand-over. `launch_installer` runs only after `app.run` returned cleanly
  (instance lock released, every connection closed) and checks the file again just before starting it.
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import threading
import time
from datetime import date
from pathlib import Path

from pecunia import distribution, project, releases, update_network
from pecunia.releases import ReleaseError
from pecunia.version import APP_VERSION

# Fixed: the same per-user install mode as the verified installation, never a silent install, never a restart.
# Only installations for the current user are handed over (see installation_scope); /DIR is never passed, so Setup
# reuses the folder recorded under the AppId.
INSTALLER_ARGUMENTS = ("/CURRENTUSER", "/NORESTART")
_OFFER = re.compile(r"[0-9a-f]{32}")


def product_channel() -> releases.Channel | None:
    """The build's own channel, or None while the maintainer has not configured repository and key."""
    if not project.valid_repository(project.REPOSITORY) or not project.valid_public_key(project.UPDATE_PUBLIC_KEY):
        return None
    return releases.Channel(project.REPOSITORY, dict(project.UPDATE_PUBLIC_KEY),
                            releases.IssigVerifier(releases.bundled_verifier_path()))


class UpdateService:
    def __init__(self, manager, data_dir: Path, stop_requested: threading.Event, *, channel=None,
                 kind: str | None = None, transport=None, today=date.today, running_version=APP_VERSION,
                 installation_scope=distribution.installation_scope, launch=subprocess.Popen,
                 start_thread=None):
        self._manager = manager
        self._data_dir = data_dir
        self._stop = stop_requested
        self._channel = channel
        self.distribution = kind if kind is not None else distribution.detect()
        self._transport = transport or update_network.ProcessTransport(data_dir)
        self._today = today
        self._version = running_version
        self._installation_scope = installation_scope
        self._launch = launch
        self._start_thread = start_thread or (lambda target: threading.Thread(target=target, daemon=True).start())
        self._lock = threading.Lock()
        self._running = None  # threading.Event of the check in progress
        self._result = None  # last finished check: dict for the interface
        self._offer = None  # (identifier, releases.Offer) of the last verified newer release
        self._download = None  # dict: state, offer, kind, received, total, data, cancel, error_code
        self._handoff = None  # (path, package) recorded once the runtime is asked to stop for the installer

    # Checks

    def configured(self) -> bool:
        return self._channel is not None

    def check(self, automatic: bool) -> dict:
        """Run or join one check. An automatic request checks only when the user enabled it and no automatic
        attempt was recorded today; the attempt is recorded before contacting the network, so reloads, other tabs
        and restarts on the same day never repeat it, even if the check fails."""
        if automatic:
            if self._channel is None or not self._manager.claim_automatic_update_check(self._today().isoformat()):
                return {"performed": False, **self.status()}
        with self._lock:
            self._require_running()
            if self._download is not None and self._download["state"] in ("downloading", "verified"):
                return {"performed": False, **self._status_locked()}
            if self._running is not None:
                return {"performed": False, **self._status_locked()}
            running, owner = self._running, False
            if running is None:
                running = self._running = threading.Event()
                owner = True
                self._deadline = time.monotonic() + releases.CHECK_DEADLINE
        if owner:
            try:
                result, offer = self._check_once()
            except Exception:  # an unexpected failure must still release the joiners; it is reported as a code
                result, offer = {"status": "failed", "error_code": "update.response_invalid"}, None
            with self._lock:
                self._result = result
                self._offer = offer
                if offer is None or (self._download and self._download["offer"] != offer[0]):
                    self._download = None
                self._running = None
            running.set()
        return {"performed": True, **self.status()}

    def _check_once(self):
        if self._channel is None:
            return {"status": "not_configured", "error_code": "update.not_configured"}, None
        try:
            scratch = releases.updates_folder(self._data_dir)
        except OSError:
            return {"status": "failed", "error_code": "update.storage"}, None
        try:
            found = releases.discover(self._channel, self._version, self._transport, scratch, deadline=self._deadline)
        except ReleaseError as error:
            return {"status": "failed", "error_code": error.code}, None
        if self._stop.is_set():
            return {"status": "failed", "error_code": "update.cancelled"}, None
        if found is None:
            return {"status": "current"}, None
        with self._lock:
            previous = self._offer
        identifier = previous[0] if previous and previous[1] == found else os.urandom(16).hex()
        return {"status": "available"}, (identifier, found)

    # Downloads

    def start_download(self, offer_id: str) -> dict:
        with self._lock:
            self._require_running()
            if self._running is not None or (self._download and self._download["cancel"].is_set()
                                             and not self._download["done"].is_set()):
                raise ReleaseError("update.busy")
            offer = self._current_offer(offer_id)
            kind = self.distribution
            if kind not in (distribution.PORTABLE, distribution.INSTALLED):
                raise ReleaseError("update.distribution_unsupported")
            if kind == distribution.INSTALLED:
                self._require_current_user_installation()
            if self._download is not None and self._download["offer"] == offer_id and \
                    self._download["state"] in ("downloading", "verified", "handoff"):
                return self._status_locked()  # a repeated click or another tab joins the same download
            package = offer.packages[kind]
            job = {"state": "downloading", "offer": offer_id, "package": package, "received": 0,
                   "data": None, "cancel": threading.Event(), "done": threading.Event(), "error_code": None}
            self._download = job
        try:
            self._start_thread(lambda: self._run_download(job))
        except RuntimeError:
            with self._lock:
                job.update(state="failed", data=None, error_code="update.network")
                job["done"].set()
        return self.status()

    def _run_download(self, job):
        package = job["package"]

        def progress(received):
            with self._lock:
                job["received"] = received

        try:
            data = self._transport.get(package.url, accept="application/octet-stream", limit=package.size,
                                       deadline=float("inf"), expected_size=package.size,
                                       allowed_redirect_hosts=releases.ASSET_STORAGE_HOSTS, progress=progress,
                                       cancelled=lambda: job["cancel"].is_set() or self._stop.is_set())
            if len(data) != package.size or hashlib.sha256(data).hexdigest() != package.sha256:
                raise ReleaseError("update.package_invalid")
        except ReleaseError as error:
            data, code = None, error.code
        except Exception:  # reported as a code; the partial bytes are dropped with the job
            data, code = None, "update.network"
        else:
            code = None
        with self._lock:
            if job["cancel"].is_set():
                job.update(state="cancelled", data=None)
            elif code is not None:
                job.update(state="failed", data=None, error_code=code)
            else:
                job.update(state="verified", data=data, received=package.size)
            job["done"].set()

    def cancel_download(self, offer_id: str) -> dict:
        with self._lock:
            job = self._download
            if job is None or job["offer"] != offer_id or job["state"] == "handoff":
                raise ReleaseError("update.offer_unavailable")
            job["cancel"].set()
            if job["state"] != "downloading":
                job.update(state="cancelled", data=None)
        # The state is terminal only after the network process is collected. No state/engine lock is held here.
        if not job["done"].wait(2.0):
            raise ReleaseError("update.busy")
        return self.status()

    def stop(self):
        """Prevent new jobs and collect the network process before the server joins its request threads."""
        with self._lock:
            if self._download is not None:
                self._download["cancel"].set()
        stop = getattr(self._transport, "stop", None)
        if stop is not None:
            stop()

    def verified_portable(self, offer_id: str) -> tuple[bytes, str]:
        """The verified ZIP bytes and their file name for the browser's download. May be asked again."""
        with self._lock:
            self._require_running()
            job = self._download
            if (self.distribution != distribution.PORTABLE or job is None or job["offer"] != offer_id
                    or job["state"] != "verified"):
                raise ReleaseError("update.offer_unavailable")
            return job["data"], job["package"].file_name

    # Hand-over to the installer

    def prepare_installation(self, offer_id: str, uploads_idle) -> None:
        """Write the verified installer privately and record the hand-over. The caller then stops the runtime."""
        with self._lock:
            self._require_running()
            job = self._download
            if (self.distribution != distribution.INSTALLED or job is None or job["offer"] != offer_id
                    or job["state"] != "verified" or self._handoff is not None):
                raise ReleaseError("update.offer_unavailable")
            self._require_current_user_installation()
            if not uploads_idle():
                raise ReleaseError("update.busy")
            package = job["package"]
            try:
                folder = releases.private_work_folder(releases.updates_folder(self._data_dir), "install")
                path = folder / package.file_name
                with open(path, "xb") as file:
                    file.write(job["data"])
                    file.flush()
                    os.fsync(file.fileno())
            except OSError:
                raise ReleaseError("update.storage") from None
            if not releases.file_matches(path, package.size, package.sha256):
                releases.remove_work_folder(path.parent)
                raise ReleaseError("update.package_invalid")
            job.update(state="handoff", data=None)
            self._handoff = (path, package)

    def handoff(self):
        with self._lock:
            return self._handoff

    def launch_installer(self) -> bool:
        """Start the recorded installer. Call only after the runtime stopped cleanly. False if nothing was started."""
        handoff = self.handoff()
        if handoff is None:
            return False
        path, package = handoff
        # Checked again here: the file must still be exactly the authenticated installer.
        if not releases.file_matches(path, package.size, package.sha256):
            raise ReleaseError("update.package_invalid")
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        try:
            self._launch([str(path), *INSTALLER_ARGUMENTS], shell=False, cwd=str(path.parent), close_fds=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=flags)
        except OSError:
            raise ReleaseError("update.launch_failed") from None
        return True

    def remove_residues(self) -> int:
        """Remove our own finished work folders from earlier runs; return how many were kept (for example an
        installer still running). Only folders named like ours and holding plain files are touched."""
        kept = 0
        folder = self._data_dir / "updates"
        try:
            entries = list(os.scandir(folder))
        except FileNotFoundError:
            return 0
        except OSError:
            return 1
        for entry in entries:
            if releases.WORK_FOLDER.fullmatch(entry.name) and not releases.remove_work_folder(Path(entry.path)):
                kept += 1
        return kept

    # State for the interface

    def status(self) -> dict:
        with self._lock:
            return self._status_locked()

    def _status_locked(self) -> dict:
        result = {"distribution": self.distribution, "version": self._version, "configured": self.configured(),
                  "checking": self._running is not None, "check": None, "download": None}
        if self.distribution == distribution.INSTALLED:
            result["installation"] = self._installation_scope()  # current-user, all-users or None
        if self._result is not None:
            check = {"status": self._result["status"], "error_code": self._result.get("error_code")}
            if self._offer is not None:
                identifier, offer = self._offer
                check.update(offer_id=identifier, version=offer.version, notes=offer.notes,
                             changelog_url=offer.changelog_url, published_at=offer.published_at)
            result["check"] = check
        elif self._channel is None:
            result["check"] = {"status": "not_configured", "error_code": "update.not_configured"}
        if self._channel is not None:
            result["releases_url"] = self._channel.releases_page_url()
        job = self._download
        if job is not None:
            result["download"] = {"offer_id": job["offer"], "state": job["state"], "received": job["received"],
                                  "total": job["package"].size, "error_code": job["error_code"]}
        return result

    def _current_offer(self, offer_id):
        if type(offer_id) is not str or not _OFFER.fullmatch(offer_id) or self._offer is None \
                or self._offer[0] != offer_id:
            raise ReleaseError("update.offer_unavailable")
        return self._offer[1]

    def _require_current_user_installation(self):
        """An installation for all users is never handed over: its Setup runs elevated, and the installer would be
        elevated from this account's writable data folder, verified only by this unelevated process. The user
        updates it with the installer from the official release page instead (docs/UPDATES.md)."""
        scope = self._installation_scope()
        if scope == distribution.ALL_USERS:
            raise ReleaseError("update.installation_shared")
        if scope != distribution.CURRENT_USER:
            raise ReleaseError("update.installation_unverified")

    def _require_running(self):
        if self._stop.is_set():
            raise ReleaseError("update.stopping")


def launch_failure_message(error: ReleaseError) -> str:
    return f"{error.code}: The update installer could not be started. Start Pecunia again."
