"""The single session of a running instance: opening, locking, closing and automatic backups. No HTTP.

Create exactly one SessionManager per runtime, while the runtime holds the InstanceLock. Every public method takes
the same engine lock, which is not re-entrant, so the engine runs one operation at a time. Operations passed to
execute() run entirely inside it and must return plain data, never connections, cursors, generators or context
managers. An operation must not keep the connection or call the manager again. The manager protects the data from
mistakes in trusted engine code; it is not a sandbox for hostile Python code.
"""

from __future__ import annotations

import hmac
import json
import os
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import TypeVar

import sqlcipher3

from pecunia import backup, exports, file_backups, file_imports, languages, profiles, settings, state as application_state, storage
from pecunia.private_folder import require_private_folder
from pecunia.storage import StorageError
from pecunia.version import APP_VERSION

T = TypeVar("T")
_SAFE_NOTES = (
    "ROLLBACK failed; the connection was closed.",
    "ROLLBACK failed; closing the connection also failed.",
    "The session was revoked; completed work is not undone.",
    "Closing the database connection also failed.",
    "Temporary database resources are uncertain; private files were retained.",
)


@dataclass(frozen=True)
class OpenedSession:
    profile_id: str
    session_id: str = field(repr=False)


@dataclass(frozen=True)
class SessionState:
    profile_id: str | None
    protected: bool
    lock_minutes: int | None


@dataclass(frozen=True)
class ProfileAccess:
    """Result of creating or opening a profile. A confirmed step survives a later failure; only `session` holds a
    token the caller may use.

    A created profile must not be created again merely because opening failed.
    backup_due=None means consultation failed, not that a backup is unnecessary.
    An opened profile can already have been revoked during consultation.
    """
    profile_id: str
    created: bool
    opened: bool
    session: OpenedSession | None
    backup_due: bool | None
    error_code: str | None = None
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class AccountingResult:
    """A completed write keeps its result even if the session is lost right after it."""
    value: object
    session_available: bool
    session_error_code: str | None = None
    session_warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class SessionBackup:
    """The backup outcome and whether the session is still available are reported separately."""
    backup_result: backup.AutoBackupResult
    session_available: bool
    session_error_code: str | None = None
    session_warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class SensitiveProfileResult:
    """Confirmed profile work and the availability of a new session are separate facts."""
    profile_id: str
    operation: str
    outcome: str
    session: OpenedSession | None = None
    error_code: str | None = None
    warnings: tuple[str, ...] = ()
    session_error_code: str | None = None
    session_warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class MissingReference:
    """Outcome of forgetting a missing profile. avatar_removed is the image state observed after the call (None:
    it could not be checked).

    Forgetting may remove the image and keep the reference: that is removed=False with avatar_removed=True, never
    success.
    """
    profile_id: str
    removed: bool
    avatar_removed: bool | None
    error_code: str | None = None


@dataclass(frozen=True)
class LockMinutesResult:
    """A confirmed COMMIT and the availability of the session afterwards are separate facts."""
    lock_minutes: int
    revision: int
    session_available: bool
    session_error_code: str | None = None
    session_warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class SessionBackupSettings:
    """Saved backup settings and whether the session is still available afterwards are reported separately."""
    backup_settings: backup.BackupSettings
    session_available: bool
    session_error_code: str | None = None
    session_warnings: tuple[str, ...] = ()


PREFERENCES_FILE = "preferences.json"
_PREFERENCE_UNSET = object()
PREFERENCES_LIMIT = 16384
THEMES = ("light", "dark", "system")
# Valid languages come from the single registry (web/locales/languages.json); "system" is the unsaved default.


def _iso_date(value) -> bool:
    if type(value) is not str or len(value) != 10:
        return False
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


class _SessionConnection(sqlcipher3.Connection):
    """The session's connection, which remembers when its state can no longer be trusted.

    After a failed ROLLBACK, `storage._rollback_after_error` may close the connection, and a caller may catch the
    exception. This class records the failure even when no exception leaves the operation, so the manager stops
    using the connection. Only the session connection uses this subclass; execute and close still do the work.
    """

    unreliable = False
    close_attempted = False
    closed = False

    def execute(self, sql, parameters=()):
        try:
            return super().execute(sql, parameters)
        except sqlcipher3.Error as error:
            statement = sql.strip().upper()
            if statement == "ROLLBACK" or (
                statement == "COMMIT" and not isinstance(error, sqlcipher3.IntegrityError)
            ):
                # A constraint refusal rolls back normally. After any other COMMIT error it is unknown whether
                # the write happened, so the connection is marked unreliable and the write is never retried.
                self.unreliable = True
            raise

    def close(self):
        self.close_attempted = True
        try:
            super().close()
        except BaseException:
            self.unreliable = True
            raise
        self.closed = True


def _error(code: str) -> StorageError:
    return StorageError(code, "The session operation could not complete safely; completed work is not undone.")


def _safe_error(error: Exception) -> StorageError:
    """Build the error to raise after the except block: a safe engine error, without the private original
    exception chained to it."""
    if isinstance(error, StorageError):
        safe = error
        safe.args = ("The operation could not complete safely; completed work is not undone.",)
    else:
        safe = _error("internal")
    notes = [note for note in getattr(error, "__notes__", ()) if note in _SAFE_NOTES]
    safe.__notes__ = notes
    safe.__traceback__ = None
    safe.__cause__ = None
    safe.__context__ = None
    safe.__suppress_context__ = True
    return safe


class SessionManager:
    """Owner of the one session of the instance; the runtime keeps the operating-system lock.

    shutdown() only cleans up the session's resources; it does not stop the server. If closing a connection cannot
    be confirmed, the connection is set aside (quarantined) and ordinary methods are refused. Only shutdown may try
    to release it at the end; it never releases the operating-system lock and never retries a write.
    """

    def __init__(self, instance_lock: profiles.InstanceLock, *, clock: Callable[[], float] = time.monotonic,
                 stop_requested: threading.Event | None = None):
        self._instance_lock = instance_lock
        self._engine_lock = threading.Lock()
        self._clock = clock
        self._stop_requested = stop_requested
        self._connection: _SessionConnection | None = None
        self._quarantined: _SessionConnection | None = None
        self._terminal = False
        self._token: str | None = None
        self._expired_token: str | None = None
        self._profile_id: str | None = None
        self._protected = False
        self._lock_minutes: int | None = None
        self._last_activity = 0.0
        self._import_workspace = file_imports.ImportWorkspace()
        self._restore_upload = None

    def check_file_session(self, session_id: str | None) -> None:
        """Check the session before an upload starts; it is checked again after the bytes have arrived."""
        self._call(self._authorized, session_id)

    def file_operation(self, session_id: str | None, action: str, **arguments):
        """Run one file action (import, export, backup); the action name comes from the API's fixed route list."""
        return self._call(self._file_operation, session_id, action, arguments)

    def _file_operation(self, token, action, arguments):
        self._authorized(token)
        mutation = action in ("commit", "backup", "avatar_set", "avatar_remove")
        if mutation:
            self._last_activity = self._clock()

        def operation(connection):
            workspace = self._import_workspace
            if action == "upload":
                return workspace.upload(**arguments)
            if action == "inspect":
                return workspace.inspect(**arguments)
            if action == "preview":
                return workspace.preview(connection, **arguments)
            if action == "commit":
                return workspace.commit(connection, **arguments)
            if action == "model_test":
                return workspace.test(connection, **arguments)
            if action == "model_validate":
                resolve_name = arguments.pop("resolve_name", False)
                if type(resolve_name) is not bool:
                    raise _error("data.invalid")
                models = file_imports.validate_models(**arguments)
                if not resolve_name:
                    return models
                if len(models) != 1:
                    raise _error("data.invalid")
                # Use the stored settings and the engine's name key to detect a name conflict.
                snapshot = settings.read_settings(connection)
                key = storage.name_key_for(models[0].name)
                matching = next((model for model in snapshot.import_models
                                 if storage.name_key_for(model.name) == key), None)
                return {"models": models, "revision": snapshot.revision, "matching_model": matching}
            if action == "models_export":
                return file_imports.export_models(**arguments)
            if action == "models_import":
                return file_imports.import_models(**arguments)
            if action == "export":
                return exports.export_movements_xlsx(connection, **arguments)
            if action == "print":
                return exports.read_movement_print(connection, **arguments)
            if action == "backup":
                return file_backups.prepare_download(self._instance_lock, self._profile_id, connection)
            if action == "avatar_set":
                return profiles.set_profile_avatar(self._instance_lock, self._profile_id, **arguments)
            if action == "avatar_remove":
                return profiles.remove_profile_avatar(self._instance_lock, self._profile_id)
            raise _error("internal")

        result, failure = self._perform(operation)
        if mutation:
            return AccountingResult(result, failure is None and self._token is not None,
                                    failure.code if failure is not None else None,
                                    tuple(getattr(failure, "__notes__", ())))
        if failure is not None:
            raise failure
        return result

    def begin_backup_upload(self):
        return self._call(file_backups.new_upload, self._instance_lock)

    def publish_backup_upload(self, upload):
        return self._call(self._publish_backup_upload, upload)

    def _publish_backup_upload(self, upload):
        upload.finish(self._instance_lock)
        inspection = file_backups.inspect_upload(self._instance_lock, upload)
        if self._restore_upload is not None:
            self._restore_upload[1].close(self._instance_lock)
        identifier = secrets.token_hex(32)
        self._restore_upload = (identifier, upload)
        return identifier, inspection

    def discard_file_transfer(self, resource):
        # Cleaning up a request's file is still allowed while the runtime stops, before it waits for the request
        # threads and releases the lock. The file object itself still checks its ownership before deleting.
        return self._call(resource.close, self._instance_lock, stopping=True)

    def public_avatar(self, profile_id: str):
        return self._call(profiles.read_profile_avatar, self._instance_lock, profile_id)

    def restore_uploaded_backup(self, upload_id: str, name: str, password: str | None):
        return self._call(self._restore_uploaded_backup, upload_id, name, password)

    def _restore_uploaded_backup(self, upload_id, name, password):
        if self._restore_upload is None or not hmac.compare_digest(self._restore_upload[0], upload_id):
            raise _error("data.conflict")
        upload = self._restore_upload[1]
        entry, failure = None, None
        retain = False
        try:
            # Revalidate this exact owned copy; inspection is not authentication.
            file_backups.inspect_upload(self._instance_lock, upload)
            entry = backup.restore_profile(self._instance_lock, upload.path, name=name, password=password)
        except StorageError as error:
            failure = _safe_error(error)
            retain = error.code in ("backup.password", "profile.credentials", "profile.name_conflict",
                                    "password.policy", "data.invalid")
        except Exception as error:
            failure = _safe_error(error)
        authority_failure = self._post_authority(None)
        if not retain or authority_failure is not None:
            self._restore_upload = None  # consume before any fallible cleanup/response
            try:
                upload.close(self._instance_lock)
            except Exception as error:
                if failure is None:
                    failure = _safe_error(error)
        if authority_failure is not None and failure is None:
            failure = authority_failure
        # A cleanup error after publication carries no code that tells what happened. Its message is never parsed,
        # and storage.io is not taken as proof that nothing was published.
        outcome = "completed" if entry is not None else "rejected" if retain else "unconfirmed"
        return {"outcome": outcome, "profile": entry,
                "error_code": failure.code if failure is not None else None,
                "upload_available": retain and self._restore_upload is not None}

    def open(self, profile_id: str, password: str | None) -> OpenedSession:
        return self._call(self._open, profile_id, password)

    def create_and_open(self, name: str, password: str | None, currency_code: str, *,
                        avatar_png: bytes | None = None) -> ProfileAccess:
        return self._call(self._create_and_open, name, password, currency_code, avatar_png)

    def open_with_backup_status(self, profile_id: str, password: str | None, *,
                                only_if_idle: bool = False) -> ProfileAccess | None:
        """Open a profile on request, or (`only_if_idle`) make the automatic attempt at start-up, which never
        replaces a session.

        The automatic attempt returns None when it does not apply, and never reveals the token of an existing
        session. An ordinary opening returns its result as usual.
        """
        if type(only_if_idle) is not bool:
            raise _error("data.invalid")
        if only_if_idle:
            return self._call(self._open_only_if_idle, profile_id, password)
        return self._call(self._open_with_backup_status, profile_id, password)

    def run_auto_backup(self, session_id: str | None) -> SessionBackup:
        """Run an automatic backup on explicit request; this is not user activity. The backup code reads the
        current settings and due time again itself."""
        return self._call(self._run_auto_backup, session_id)

    def protect_profile(self, session_id: str | None, new_password: str) -> SensitiveProfileResult:
        return self._call(self._sensitive_profile, "protect", session_id, None, new_password, None, None)

    def change_password(self, session_id: str | None, current_password: str,
                        new_password: str) -> SensitiveProfileResult:
        return self._call(self._sensitive_profile, "password", session_id, current_password, new_password, None, None)

    def delete_profile(self, session_id: str | None, *, password: str | None,
                       confirmation_name: str, consent: bool) -> SensitiveProfileResult:
        return self._call(self._sensitive_profile, "delete", session_id, password, None, confirmation_name, consent)

    def close(self, session_id: str | None) -> None:
        self._call(self._close, session_id)

    def execute(self, session_id: str | None, operation: Callable[[sqlcipher3.Connection], T], *,
                user_activity: bool = True) -> T:
        """Run a trusted operation whose arguments are already validated; it must not return the connection.

        Callers validate their arguments before calling this. A domain error after a valid user request still counts
        as user activity. Work that the user did not start must pass user_activity=False.
        """
        return self._call(self._execute, session_id, operation, user_activity)

    def read_state(self, session_id: str | None, *, year: int, month: int | None = None,
                   include_planned: bool = False, group_id: str | None = None,
                   product_id: str | None = None, product_type: str | None = None,
                   horizon_date: str | None = None) -> application_state.ApplicationState:
        """Read the application state of the session's profile; this is not user activity. The caller cannot choose
        another profile or another clock."""
        return self._call(self._read_state, session_id, year, month, include_planned,
                          group_id, product_id, product_type, horizon_date)

    def _read_state(self, token, year, month, include_planned, group_id, product_id, product_type, horizon_date):
        self._authorized(token)  # recheck after waiting for the one engine_lock
        reference = application_state._now()
        result, failure = self._perform(lambda connection: application_state._read_state(
            connection, self._instance_lock, self._profile_id, self._protected,
            reference_time=reference, year=year, month=month, include_planned=include_planned,
            group_id=group_id, product_id=product_id, product_type=product_type, horizon_date=horizon_date))
        if failure is not None:
            raise failure
        return result

    def execute_accounting(self, session_id: str | None, operation: Callable[[sqlcipher3.Connection], T]) -> AccountingResult:
        """Run one accounting operation chosen by the API; it must not return the connection or a cursor."""
        return self._call(self._execute_accounting, session_id, operation)

    def _execute_accounting(self, token, operation):
        if not callable(operation):
            raise _error("data.invalid")
        self._authorized(token)
        self._last_activity = self._clock()
        result, failure = self._perform(operation)
        return AccountingResult(result, failure is None and self._token is not None,
                                failure.code if failure is not None else None,
                                tuple(getattr(failure, "__notes__", ())))

    def maintain_journal(self, session_id: str | None, *, consent: bool) -> dict:
        return self._call(self._maintain_journal, session_id, consent)

    def _maintain_journal(self, token, consent):
        self._authorized(token)
        if type(consent) is not bool or not consent:
            raise _error("data.invalid")
        self._last_activity = self._clock()
        try:
            result, failure = self._perform(lambda db: profiles.maintain_profile_journal(
                self._instance_lock, self._profile_id, db, protected=self._protected))
        except Exception as primary:
            safe = _safe_error(primary)
            result = dict(outcome="rejected", committed=False, error_code=safe.code, close_session=True)
            failure = safe
        close_session = result.pop("close_session")
        if close_session or failure is not None:
            try:
                self._retire()
            except Exception:
                # _retire keeps a connection whose closing is uncertain aside (quarantined), never reused.
                failure = _error("session.unavailable")
        return {**result, "session_available": self._token is not None and failure is None}

    def activity(self, session_id: str | None) -> None:
        self._call(self._activity, session_id)

    def expire(self) -> bool:
        return self._call(self._expire)

    def state(self) -> SessionState:
        return self._call(self._state)

    def shutdown(self) -> None:
        self._call(self._shutdown, stopping=True)

    def public_bootstrap(self) -> dict:
        """Public start-up data (profiles, preferences), read under the same engine lock as session operations."""
        return self._call(self._public_bootstrap)

    def save_public_preferences(self, theme=_PREFERENCE_UNSET, language=_PREFERENCE_UNSET, **changes) -> dict:
        """Merge global UI preferences atomically, without SQLite or session activity."""
        # Existing callers supply theme and language together. HTTP callers may change only one UI preference.
        if theme is not _PREFERENCE_UNSET:
            changes["theme"] = theme
        if language is not _PREFERENCE_UNSET:
            changes["language"] = language
        return self._call(self._save_public_preferences, changes)

    def save_update_preference(self, automatic: bool) -> dict:
        """Save whether update checks run automatically. Needs no session and is not user activity."""
        return self._call(self._save_update_preference, automatic)

    def update_check_preference(self) -> bool:
        """Whether the user enabled automatic update checks (False without a valid saved choice)."""
        return self._call(lambda: self._read_preferences()["update_check_automatic"])

    def claim_automatic_update_check(self, today: str) -> bool:
        """True, after recording `today` (local ISO date), if automatic checks are on and none was attempted today."""
        return self._call(self._claim_automatic_update_check, today)

    def forget_missing_profile(self, profile_id: str) -> MissingReference:
        """Remove, on request, the list entry of a profile whose database is missing. Needs no session."""
        return self._call(self._forget_missing_profile, profile_id)

    def rename_current_profile(self, session_id: str | None, new_name: str) -> profiles.ProfileEntry:
        """Rename the session's own profile only; counts as user activity when the request is accepted."""
        return self._call(self._rename_current_profile, session_id, new_name)

    def set_lock_minutes(self, session_id: str | None, lock_minutes: int, expected_revision: int) -> LockMinutesResult:
        """Write meta.lock_minutes with `storage.write`; the session uses the new value only after a confirmed
        COMMIT."""
        return self._call(self._set_lock_minutes, session_id, lock_minutes, expected_revision)

    def save_backup_settings(self, session_id: str | None, *, auto_enabled: bool, frequency: str, copies: int,
                             folder: str | None) -> SessionBackupSettings:
        """Save the automatic backup settings; never runs a backup or touches a destination folder."""
        return self._call(self._save_backup_settings, session_id, auto_enabled, frequency, copies, folder)

    def try_expire(self) -> bool:
        """Check the inactivity timers without waiting: if the engine is busy, try again on the next loop.

        Waiting here would block the server loop and delay the presence signals of the browser."""
        if not self._engine_lock.acquire(blocking=False):
            return False
        try:
            return self._call_locked(self._expire)
        finally:
            self._engine_lock.release()

    def terminal_resources_closed(self) -> bool:
        """True only if the session connection and the instance's temporary connections are all closed. A shutdown
        error that was caught proves nothing on its own."""
        return self._call(self._resources_closed, stopping=True)

    def _resources_closed(self):
        return (self._connection is None and self._quarantined is None
                and self._instance_lock.temporary_connections.can_release)

    def _public_bootstrap(self):
        try:
            entries = profiles.list_profiles(self._instance_lock)
            preferences = self._public_preferences()
        except OSError:
            raise _error("storage.io") from None
        return {"profiles": [{"id": entry.id, "name": entry.name, "status": entry.status,
                              "currency_code": entry.currency_code, "created_at": entry.created_at,
                              "protected": entry.protected, "has_avatar": entry.has_avatar} for entry in entries],
                "preferences": preferences, "app_version": APP_VERSION}

    def _public_preferences(self):
        """The global UI preferences, independent of any profile."""
        stored = self._read_preferences()
        return {key: stored[key] for key in ("theme", "language", "sidebar_collapsed")}

    def _read_preferences(self):
        # Without a valid saved choice both preferences are "system": the interface follows the system theme and
        # resolves the browser's languages itself (web/i18n.js), using the registry default only when none is
        # registered. Automatic update checks are off unless the user turned them on. The engine never guesses
        # from the server's locale and never rewrites an invalid preference.
        # The sidebar is expanded unless its saved value is exactly true, independently of appearance and updates.
        defaults = {"theme": "system", "language": "system", "sidebar_collapsed": False, "update_check_automatic": False,
                    "update_check_last_date": None}
        path = self._instance_lock.data_dir / PREFERENCES_FILE
        if profiles._path_kind(path) == "missing":
            return defaults
        info = os.lstat(path)
        if not profiles._is_plain_regular_file(info) or info.st_size > PREFERENCES_LIMIT:
            raise _error("storage.io")
        raw = profiles._read_plain_file(path, info, PREFERENCES_LIMIT)
        if len(raw) > PREFERENCES_LIMIT:
            raise _error("storage.io")
        def object_pairs(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("Duplicate preference key")
                result[key] = value
            return result
        def invalid_constant(value):
            raise ValueError("Invalid preference number")
        try:
            data = json.loads(raw.decode("utf-8"), object_pairs_hook=object_pairs, parse_constant=invalid_constant)
        except (ValueError, RecursionError):
            return defaults
        if (not isinstance(data, dict) or data.get("format") != "pecunia-preferences"
                or type(data.get("format_version")) is not int or data["format_version"] != 1):
            return defaults
        last = data.get("update_check_last_date")
        return {"theme": data.get("theme") if data.get("theme") in THEMES else "system",
                "language": data.get("language") if data.get("language") in ("system", *languages.CODES) else "system",
                "sidebar_collapsed": data.get("sidebar_collapsed") is True,
                "update_check_automatic": data.get("update_check_automatic") is True,
                "update_check_last_date": last if _iso_date(last) else None}

    def _save_public_preferences(self, changes):
        if not changes or changes.keys() - {"theme", "language", "sidebar_collapsed"}:
            raise _error("data.invalid")
        for key, value in changes.items():
            if key == "sidebar_collapsed":
                valid = type(value) is bool
            else:
                valid = type(value) is str and value in (THEMES if key == "theme" else ("system", *languages.CODES))
            if not valid:
                raise _error("data.invalid")
        # Read, merge and replace under the same manager lock. Unrelated UI changes cannot overwrite each other.
        stored = {**self._preferences_to_replace(), **changes}
        self._write_preferences(stored)
        return {key: stored[key] for key in ("theme", "language", "sidebar_collapsed")}

    def _save_update_preference(self, automatic):
        if type(automatic) is not bool:
            raise _error("data.invalid")
        self._write_preferences({**self._preferences_to_replace(), "update_check_automatic": automatic})
        return {"update_check_automatic": automatic}

    def _preferences_to_replace(self):
        # An explicit save replaces a preference file that cannot be read (oversized or not a plain file), as it
        # always did; the other values then start again from their defaults. Reading alone never repairs it.
        try:
            return self._read_preferences()
        except (StorageError, OSError):
            return {"theme": "system", "language": "system", "sidebar_collapsed": False, "update_check_automatic": False,
                    "update_check_last_date": None}

    def _claim_automatic_update_check(self, today):
        if not _iso_date(today):
            raise _error("data.invalid")
        try:
            stored = self._read_preferences()
        except OSError:
            raise _error("storage.io") from None
        if not stored["update_check_automatic"] or stored["update_check_last_date"] == today:
            return False
        # A clock set back to an earlier day allows one more attempt on that day; it never blocks checks forever.
        self._write_preferences({**stored, "update_check_last_date": today})
        return True

    def _write_preferences(self, values):
        """Only an explicit request writes; the reader above never repairs or rewrites the file.

        A temporary file in the same folder (exclusive create, flush, fsync, close); the instance lock and the kind
        of destination are checked again, then ONE os.replace. Before the replace the previous file stays; a failed replace is reported as
        storage.io without claiming the previous file is intact. Only this call's temporary file is ever removed.
        """
        data_dir = self._instance_lock.data_dir
        path = data_dir / PREFERENCES_FILE
        content = {"format": "pecunia-preferences", "format_version": 1, "theme": values["theme"],
                   "language": values["language"]}
        # Omit the default so existing preference files keep their bytes until the new choice is used.
        if values["sidebar_collapsed"]:
            content["sidebar_collapsed"] = True
        # The update-check keys are written only once they were used, so a file of a user who never enabled the
        # check keeps exactly its earlier content. Absent keys read as "off" and "no attempt yet".
        if values["update_check_automatic"] or values["update_check_last_date"] is not None:
            content.update(update_check_automatic=values["update_check_automatic"],
                           update_check_last_date=values["update_check_last_date"])
        content = json.dumps(content, ensure_ascii=True, separators=(",", ":")).encode("ascii")
        try:
            require_private_folder(data_dir)
            kind = profiles._path_kind(path)
            if kind == "other":  # never replace a folder, link or reparse point
                raise _error("storage.io")
            if kind == "regular":
                info = os.lstat(path)
                if info.st_size == len(content) and profiles._read_plain_file(path, info, len(content)) == content:
                    return  # already saved: no rewrite
            created = []
            try:
                temporary = profiles._write_temporary_file(path, content, created)
                self._require_instance()  # the instance lock is still held right before the replace
                if profiles._path_kind(path) == "other":
                    raise _error("storage.io")
                os.replace(temporary, path)
                created.remove(temporary)
            except BaseException as error:
                profiles._remove_own_files(created, error, owner=self._instance_lock.temporary_connections)
                raise
        except OSError:
            raise _error("storage.io") from None

    def _forget_missing_profile(self, profile_id):
        if not isinstance(profile_id, str) or not profiles.PROFILE_ID.fullmatch(profile_id):
            raise _error("profile.unavailable")
        if self._token is not None and profile_id == self._profile_id:
            raise _error("data.conflict")  # the session's own profile is closed or deleted only through its session
        avatar = profiles._avatar_path(self._instance_lock, profile_id)
        avatar_before = profiles._path_kind(avatar)
        failure = None
        try:
            profiles.remove_missing_profile_reference(self._instance_lock, profile_id)
        except Exception as primary:
            failure = _safe_error(primary)
        try:  # an observed fact, never deduced from an error message
            avatar_removed = avatar_before == "regular" and profiles._path_kind(avatar) == "missing"
        except StorageError:
            avatar_removed = None
        return MissingReference(profile_id, failure is None, avatar_removed,
                                failure.code if failure is not None else None)

    def _rename_current_profile(self, token, new_name):
        self._authorized(token)
        self._last_activity = self._clock()  # a user change counts as activity when accepted, not when finished
        return profiles.rename_profile(self._instance_lock, self._profile_id, new_name)

    def _set_lock_minutes(self, token, lock_minutes, expected_revision):
        self._authorized(token)
        self._last_activity = self._clock()  # accepted now; the new inactivity interval starts from here
        # A refusal or a confirmed rollback raises here with the old interval kept. An uncertain COMMIT or
        # ROLLBACK marks the connection unreliable: _perform then ends the session before raising.
        revision, failure = self._perform(lambda connection: settings.save_lock_minutes(
            connection, expected_revision, lock_minutes))
        # storage.write returned: the COMMIT is confirmed. Only a still owned session adopts the new interval.
        if failure is None and self._token is not None:
            self._lock_minutes = lock_minutes
        return LockMinutesResult(lock_minutes, revision, failure is None and self._token is not None,
                                 failure.code if failure is not None else None,
                                 tuple(getattr(failure, "__notes__", ())))

    def _save_backup_settings(self, token, auto_enabled, frequency, copies, folder):
        self._authorized(token)
        self._last_activity = self._clock()
        result, failure = self._perform(lambda connection: backup.save_profile_backup_settings(
            self._instance_lock, self._profile_id, connection,
            auto_enabled=auto_enabled, frequency=frequency, copies=copies, folder=folder))
        return SessionBackupSettings(result, failure is None and self._token is not None,
                                     failure.code if failure is not None else None,
                                     tuple(getattr(failure, "__notes__", ())))

    def _call(self, operation, *args, stopping=False):
        with self._engine_lock:
            return self._call_locked(operation, *args, stopping=stopping)

    def _call_locked(self, operation, *args, stopping=False):
        """The caller holds the engine lock exactly once; it is never acquired again here."""
        failure = None
        try:
            if not stopping and self._stop_requested is not None and self._stop_requested.is_set():
                raise _error("instance.stopping")
            if self._terminal and not stopping:
                raise _error("session.unavailable")
            self._require_instance(stopping=stopping)
            result = operation(*args)
        except Exception as error:
            failure = _safe_error(error)
        # Raising with 'from None' inside the except block would still keep the private original exception in
        # __context__. Raising here, after the block, keeps only safe data in the exception and its traceback.
        if failure is not None:
            raise failure
        return result

    def _require_instance(self, *, stopping=False):
        """Refuse when this manager no longer holds the instance lock; also used after a combined operation."""
        try:
            profiles._require_lock(self._instance_lock, allow_quarantine=stopping)
        except Exception as primary:
            self._terminal = True
            try:
                self._retire()
            except Exception:
                primary.add_note(_SAFE_NOTES[2])
            raise

    def _take_connection(self, *args, **kwargs):
        """Adopt the connection that will become the session's, under the engine lock, before the key and the
        settings are applied.

        It is adopted immediately, so an error in authentication, configuration or metadata cannot leave a
        connection that nobody owns when closing it cannot be confirmed.
        """
        if self._connection is not None or self._quarantined is not None:
            raise _error("session.unavailable")
        connection = _SessionConnection(*args, **kwargs)
        self._connection = connection
        return connection

    def _open(self, profile_id, password):
        # A malformed request is refused before the current session is touched. It uses the same profile id rule
        # and password checks as the rest of the engine.
        if not isinstance(profile_id, str) or not profiles.PROFILE_ID.fullmatch(profile_id):
            raise _error("profile.unavailable")
        password = storage.check_password_choice(password)
        self._expired_token = None
        self._retire()
        try:
            connection = profiles.open_profile(self._instance_lock, profile_id, password,
                                                _session_factory=self._take_connection)
            if connection is not self._connection:
                raise _error("internal")
            protected = connection.execute("PRAGMA cipher_status").fetchone()
            if protected not in (("0",), ("1",)) or (protected == ("1",)) != (password is not None):
                raise _error("profile.damaged")
            minutes = connection.execute("SELECT lock_minutes FROM meta WHERE singleton=1").fetchone()[0]
            if not settings.valid_lock_minutes(minutes):
                raise _error("profile.damaged")
            self._boundary()
            token = secrets.token_hex(32)
            now = self._clock()
            self._profile_id = profile_id
            self._protected = protected == ("1",)
            self._lock_minutes = minutes
            self._last_activity = now
            self._token = token
            return OpenedSession(profile_id, token)
        except BaseException as primary:
            try:
                self._retire()
            except Exception:
                primary.add_note(_SAFE_NOTES[2])
            raise

    def _create_and_open(self, name, password, currency_code, avatar_png):
        # Run the creator's checks that need no files before the current session is closed. The checks that read
        # files (name conflicts) stay in the creator itself, under this lock.
        name, avatar = profiles._creation_arguments(name, password, currency_code, avatar_png)
        self._expired_token = None
        self._retire()
        entry = profiles.create_profile(self._instance_lock, name, password, currency_code, avatar_png=avatar)
        try:
            opened = self._open(entry.id, password)
        except Exception as primary:
            failure = _safe_error(primary)
            return ProfileAccess(entry.id, True, False, None, None, failure.code,
                                 tuple(getattr(failure, "__notes__", ())))
        return self._backup_status(opened, created=True)

    def _open_with_backup_status(self, profile_id, password):
        return self._backup_status(self._open(profile_id, password), created=False)

    def _open_only_if_idle(self, profile_id, password):
        # Check under the same engine lock as the opening: another tab may have opened a session while this
        # request waited. That session is never expired or ended here.
        if (self._token is not None or self._connection is not None or self._profile_id is not None
                or self._quarantined is not None or password is not None):
            return None
        entries = profiles.list_profiles(self._instance_lock)
        if len(entries) != 1:
            return None
        entry = entries[0]
        if entry.id != profile_id or entry.status != "available" or entry.protected is not False:
            return None
        # The public file header only says whether an automatic opening may apply. The ordinary opening still
        # validates the database and reads the backup status under this one lock.
        return self._open_with_backup_status(profile_id, None)

    def _backup_status(self, opened, *, created):
        due, failure = None, None
        try:
            due, failure = self._perform(lambda connection: backup.is_auto_backup_due(
                backup.read_backup_settings(connection), now=backup._auto_now()))
        except Exception as primary:
            failure = _safe_error(primary)
        except BaseException as primary:
            # The new token has not been returned yet. If reading the backup status is interrupted, end the session
            # rather than leave one nobody knows about; a confirmed creation is not undone.
            try:
                self._retire()
            except Exception:
                primary.add_note(_SAFE_NOTES[2])
            raise
        failure = self._post_authority(failure)
        current = opened if self._token == opened.session_id else None
        return ProfileAccess(opened.profile_id, created, True, current, due,
                             failure.code if failure is not None else None,
                             tuple(getattr(failure, "__notes__", ())))

    def _run_auto_backup(self, token):
        self._authorized(token)  # checked now, under the lock; the due result of the opening is not reused
        result, failure = self._perform(lambda connection: backup.run_auto_backup(
            self._instance_lock, self._profile_id, connection))
        failure = self._post_authority(failure)
        return SessionBackup(result, self._token is not None and failure is None,
                             failure.code if failure is not None else None,
                             tuple(getattr(failure, "__notes__", ())))

    def _post_authority(self, failure):
        # Keep completed work even if the instance lock was lost meanwhile. Do not expire the session or refresh
        # its activity here: a long backup that was already accepted may finish.
        if self._token is not None:
            try:
                self._require_instance()
            except Exception as primary:
                if failure is None:
                    failure = _safe_error(primary)
                else:
                    failure.add_note(_SAFE_NOTES[2])
        return failure

    def _sensitive_profile(self, operation, token, current_password, new_password, confirmation_name, consent):
        self._authorized(token)
        admitted_at = self._clock()
        profile_id = self._profile_id
        minutes = self._lock_minutes
        # Checking the request's shape neither ends a healthy session nor renews its activity. Checking the
        # password itself stays in the profile function that does the work.
        if operation in ("protect", "password"):
            if operation == "password":
                storage.check_password(current_password)
            storage.check_password(new_password)
        else:
            if consent is not True:
                raise _error("data.invalid")
            entry = next((entry for entry in profiles.list_profiles(self._instance_lock)
                          if entry.id == profile_id), None)
            if entry is None or entry.status != "available":
                raise _error("profile.unavailable")
            if not isinstance(confirmation_name, str) or confirmation_name != entry.name:
                raise _error("data.invalid")
            storage.check_password_choice(current_password)
        self._last_activity = admitted_at
        self._expired_token = None
        self._retire()  # End the session and confirm that its connection is closed before changing the profile's files.
        self._require_instance()
        failure = None
        try:
            if operation == "protect":
                profiles.protect_profile(self._instance_lock, profile_id, new_password)
            elif operation == "password":
                profiles.change_password(self._instance_lock, profile_id, current_password, new_password)
            else:
                profiles.delete_profile(self._instance_lock, profile_id, password=current_password,
                                        confirmation_name=confirmation_name, consent=consent)
        except Exception as primary:
            failure = _safe_error(primary)
        except BaseException:
            if self._instance_lock.temporary_connections.blocked:
                self._terminal = True
            raise
        if failure is not None:
            if self._instance_lock.temporary_connections.blocked:
                self._terminal = True
            # Only the error codes and states set by the profile functions identify partial or unverified effects; a
            # message is never parsed.
            if failure.code == profiles.DELETION_INCOMPLETE:
                outcome = "partial"
            elif failure.code in (storage.PROTECTION_UNVERIFIED, storage.PASSWORD_CHANGE_UNVERIFIED) \
                    or failure.operation_state == "unverified" or failure.code == "internal":
                outcome = "unverified"
            else:
                outcome = "failed"
            return SensitiveProfileResult(profile_id, operation, outcome, error_code=failure.code,
                                          warnings=tuple(getattr(failure, "__notes__", ())),
                                          session_error_code="session.unavailable" if self._terminal else None)
        if operation == "delete":
            return SensitiveProfileResult(profile_id, operation, "completed")
        # Mutation is confirmed. Reopening cannot undo or repeat it, even on interruption.
        opened, opening_failure = None, None
        try:
            self._require_instance()
            if self._clock() - admitted_at >= minutes * 60:
                opening_failure = _error("session.expired")
            else:
                opened = self._open(profile_id, new_password)
                self._last_activity = admitted_at
                self._require_instance()
                if self._expire():
                    opened = None
                    opening_failure = _error("session.expired")
        except Exception as primary:
            opening_failure = _safe_error(primary)
            opened = None
            if self._instance_lock.temporary_connections.blocked:
                self._terminal = True
        except BaseException as primary:
            try:
                self._retire()
            except Exception:
                primary.add_note(_SAFE_NOTES[2])
            if self._instance_lock.temporary_connections.blocked:
                self._terminal = True
            raise
        return SensitiveProfileResult(profile_id, operation, "completed", opened,
                                      session_error_code=opening_failure.code if opening_failure else None,
                                      session_warnings=tuple(getattr(opening_failure, "__notes__", ())))

    def _retire(self):
        """Under engine_lock; revoke before close, never repeat an uncertain inner close."""
        self._import_workspace.clear()
        self._token = None
        self._profile_id = None
        self._protected = False
        self._lock_minutes = None
        connection, self._connection = self._connection, None
        if connection is None or connection.closed:
            return
        if not connection.close_attempted:
            try:
                connection.close()
            except BaseException as error:
                if not connection.closed:
                    self._terminal = True
                    self._quarantined = connection
                if not isinstance(error, Exception):
                    raise  # re-raise the interruption; the connection has already been set aside
                raise _error("session.unavailable") from None
        if not connection.closed:
            self._terminal = True
            self._quarantined = connection
            raise _error("session.unavailable")

    def _boundary(self):
        connection = self._connection
        if connection is None:
            raise _error("session.unavailable")
        if connection.unreliable or connection.close_attempted:
            self._retire()
            raise _error("session.unavailable")
        try:
            pending = connection.in_transaction
            if not pending:
                connection.execute("SELECT 1").fetchone()
        except sqlcipher3.Error:
            self._retire()
            raise _error("session.unavailable") from None
        if pending:
            # Closing rolls back any open transaction; an unexpected transaction is never committed.
            self._retire()
            raise _error("session.unavailable")

    def _authorized(self, token):
        if token is None:
            raise _error("session.required")
        if type(token) is not str or len(token) != 64 or any(c not in "0123456789abcdef" for c in token):
            raise _error("session.stale")
        if self._token is None or not hmac.compare_digest(token, self._token):
            if self._expired_token is not None and hmac.compare_digest(token, self._expired_token):
                raise _error("session.expired")
            raise _error("session.stale")
        if self._expire():
            raise _error("session.expired")
        self._boundary()

    def _expire(self):
        if self._token is None or not self._protected:
            return False
        if self._clock() - self._last_activity < self._lock_minutes * 60:
            return False
        self._expired_token = self._token
        self._retire()
        return True

    def _close(self, token):
        self._authorized(token)
        self._expired_token = None
        self._retire()

    def _activity(self, token):
        self._authorized(token)
        self._last_activity = self._clock()

    def _execute(self, token, operation, user_activity):
        if not callable(operation) or type(user_activity) is not bool:
            raise _error("data.invalid")
        self._authorized(token)
        if user_activity:
            self._last_activity = self._clock()
        result, failure = self._perform(operation)
        if failure is not None:
            raise failure
        return result

    def _perform(self, operation):
        """Run `operation` under the held lock and check the connection afterwards, keeping the result separate.

        Ordinary `execute` raises if that final check fails. Opening with a backup check and automatic backups can
        instead report a completed result together with the end of the session, so the result is not lost.
        """
        try:
            result = operation(self._connection)
        except BaseException as primary:
            try:
                self._require_instance()
                self._boundary()
            except Exception:
                primary.add_note(_SAFE_NOTES[2])
            raise
        failure = None
        try:
            self._require_instance()
            self._boundary()
        except Exception as primary:
            failure = _safe_error(primary)
        # Do not renew or expire here: a long operation that was already accepted may finish. The next check or
        # explicit expiry ends the session before any new data access.
        return result, failure

    def _state(self):
        self._expire()
        return SessionState(self._profile_id, self._protected, self._lock_minutes)

    def _shutdown(self):
        self._terminal = True
        self._import_workspace.clear()
        self._expired_token = None
        if self._instance_lock.temporary_connections.blocked:
            self._instance_lock.finish_connections()
        self._retire()
        if self._quarantined is not None:
            connection = self._quarantined
            connection.close()  # the final release of resources only; never a retry of an operation
            if connection.closed:
                self._quarantined = None
        if self._restore_upload is not None:
            upload = self._restore_upload[1]
            upload.close(self._instance_lock)
            self._restore_upload = None
