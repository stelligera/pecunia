"""The HTTP API: a fixed list of routes, each mapped to one SessionManager method. No database handles here.

Every request is admitted on its own (Host, Origin, token, session, body schema) before the engine is called; see
docs/API.md. One small mutex protects only the instance credentials and the browser presence timer. It is never
held during engine calls, socket I/O, browser opening or server shutdown. Results are mapped to JSON explicitly,
field by field: exact integers only, and the savings rate as a canonical decimal string.
"""
from __future__ import annotations

import hmac
import json
import math
import re
import secrets
import select
import threading
import time
import sys
import urllib.parse
from datetime import date, datetime, time as civil_time, timedelta
from decimal import Decimal
from http.server import BaseHTTPRequestHandler
from pathlib import Path

from pecunia import (file_backups, file_imports, import_commit, import_inspect, languages, ledger, notices, plans,
                     project, session, settings)
from pecunia.releases import ReleaseError
from pecunia.storage import StorageError

HOST = "127.0.0.1"
MAX_JSON_BYTES = 1024 * 1024
# POST /api/export and /api/transactions/print: the GUI sends the explicit list of selected ids. Each id costs 35 bytes in compact JSON
# ('"' + 32 hex + '",'), so 50,000 ids are about 1.75 MB; 4 MiB fits about 119,000 ids. The row cardinality limit stays
# the Excel one in exports.DATA_ROWS_MAX for XLSX. Every other JSON route keeps MAX_JSON_BYTES.
EXPORT_JSON_BYTES = 4 * 1024 * 1024
# POST /api/import/commit only: the GUI sends one choice object per selected row, and an import file may hold up to
# import_inspect.ROWS_MAX rows. A typical row with a category is about 121 bytes of compact JSON; the largest valid
# row (7-digit XLSX row number, category, link, planned match, accepted differences, group reference) is 294 bytes,
# 310 with Python's default ", "/": " separators. 320 bytes per row plus 64 KiB for the envelope gives about 15.3 MiB:
# a whole file always fits, and the parsed body stays bounded (the row count is checked again in _file_body).
IMPORT_COMMIT_ROW_BYTES = 320
IMPORT_COMMIT_JSON_BYTES = import_inspect.ROWS_MAX * IMPORT_COMMIT_ROW_BYTES + 64 * 1024
CODE_LIMIT = 64
CODE_SECONDS = 60
# An idle persistent connection looks for a stop this often: the same one-second step as the server loop
# (app.LOOP_TIMEOUT), so an idle browser connection never holds the shutdown longer than the loop itself.
IDLE_CHECK_SECONDS = 1.0
ABSENCE_SECONDS = 600
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self' blob:; connect-src 'self'; form-action 'none'; frame-ancestors 'none'; base-uri 'none'",
    "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store", "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}
# Static names are an explicit allowlist, never a path resolved from the request.
_WEB = Path(__file__).resolve().parent.parent / "web"
STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/css/foundation.css": ("css/foundation.css", "text/css; charset=utf-8"),
    "/css/layout.css": ("css/layout.css", "text/css; charset=utf-8"),
    "/css/components.css": ("css/components.css", "text/css; charset=utf-8"),
    "/css/tables.css": ("css/tables.css", "text/css; charset=utf-8"),
    "/css/screens.css": ("css/screens.css", "text/css; charset=utf-8"),
    "/css/print.css": ("css/print.css", "text/css; charset=utf-8"),
    "/fonts/InterVariable.woff2": ("fonts/InterVariable.woff2", "font/woff2"),
    "/fonts/Literata[opsz,wght].woff2": ("fonts/Literata[opsz,wght].woff2", "font/woff2"),
    **{"/assets/" + name: ("assets/" + name, "image/svg+xml") for name in (
        "add-circle-line.svg",
        "arrow-down-s-line.svg",
        "arrow-up-s-line.svg",
        "arrow-right-up-box-line.svg",
        "expand-width-line.svg",
        "arrow-left-down-line.svg",
        "arrow-left-s-line.svg",
        "arrow-right-s-line.svg",
        "arrow-right-up-line.svg",
        "bank-card-line.svg",
        "bank-line.svg",
        "cash-line.svg",
        "list-view.svg",
        "logo-light.svg",
        "logo-dark.svg",
        "calendar-2-line.svg",
        "calendar-schedule-line.svg",
        "camera-line.svg",
        "checkbox-circle-line.svg",
        "close-line.svg",
        "dashboard-line.svg",
        "delete-bin-line.svg",
        "download-2-line.svg",
        "draggable.svg",
        "edit-line.svg",
        "eye-line.svg",
        "eye-off-line.svg",
        "exchange-line.svg",
        "translate-2.svg",
        "palette-line.svg",
        "favicon.svg",
        "file-excel-2-line.svg",
        "printer-line.svg",
        "calculator-line.svg",
        "file-list-3-line.svg",
        "file-search-line.svg",
        "search-line.svg",
        "folder-open-line.svg",
        "hand-coin-line.svg",
        "history-line.svg",
        "information-fill.svg",
        "error-warning-line.svg",
        "alert-line.svg",
        "eu-flag.svg",
        "layout-column-line.svg",
        "line-chart-line.svg",
        "list-check-2.svg",
        "lock-line.svg",
        "money-euro-circle-line.svg",
        "moon-line.svg",
        "pie-chart-2-line.svg",
        "price-tag-3-line.svg",
        "refresh-line.svg",
        "save-3-line.svg",
        "settings-3-line.svg",
        "sort-alphabet-asc.svg",
        "sun-line.svg",
        "upload-2-line.svg",
        "user-settings-line.svg",
        "wallet-3-line.svg",
    )},
    **{"/" + name: (name, "text/javascript; charset=utf-8") for name in (
        "app.js", "api.js", "state.js", "profiles.js", "dashboard.js",
        "transactions.js", "plans.js", "tables.js", "settings.js", "imports.js", "exports.js",
        "backups.js", "ui.js", "layout.js", "theme.js", "i18n.js", "about.js",
    )},
    # The language registry and exactly one catalogue per registered code (pecunia.languages). The codes are
    # validated letters, so each name is a fixed file of web/locales/; no other locale file is ever served.
    **{"/locales/" + name: ("locales/" + name, "application/json; charset=utf-8")
       for name in ("languages.json", *(code + ".json" for code in languages.CODES))},
}


def _static_content(route):
    name, mime = STATIC_FILES[route]
    return (_WEB / name).read_bytes(), mime

STATE_ROUTE = "/api/state"
# The single operational interface (docs/SECURITY.md): one browser page holds it through an open connection.
INTERFACE_ROUTE = "/api/public/interface"
# Routes admitted without the interface: the claim itself, the bootstrap that lets a refused page speak the user's
# language, and the launch code that a second start of Pecunia requests from outside any browser page.
INTERFACE_FREE_ROUTES = frozenset((INTERFACE_ROUTE, "/api/public/bootstrap", "/api/instance/launch-code"))
POST_ROUTES = frozenset(("/api/public/handshake", INTERFACE_ROUTE, "/api/instance/launch-code", "/api/public/profiles/create",
    "/api/public/open", "/api/session/activity", "/api/session/close", "/api/presence", "/api/app/exit",
    # profile and preference routes
    "/api/public/preferences", "/api/public/profiles/forget", "/api/profile/rename", "/api/profile/protect",
    "/api/profile/password", "/api/profile/lock-minutes", "/api/profile/delete", "/api/backups/settings",
    "/api/backups/auto/run", "/api/profile/maintenance"))
# About and updates: no session; the update service never receives a URL, path or file name from the browser.
UPDATE_POST = frozenset(("/api/public/updates/check", "/api/public/updates/preference",
    "/api/public/updates/download", "/api/public/updates/cancel", "/api/public/updates/deliver",
    "/api/public/updates/install"))
UPDATE_GET = frozenset(("/api/public/updates", "/api/public/licences"))
POST_ROUTES = POST_ROUTES | UPDATE_POST
GET_ROUTES = frozenset(("/", "/api/public/bootstrap", STATE_ROUTE)) | UPDATE_GET
PROFILE_ROUTES = frozenset((STATE_ROUTE, "/api/public/preferences", "/api/public/profiles/forget",
    "/api/profile/rename", "/api/profile/protect", "/api/profile/password", "/api/profile/lock-minutes",
    "/api/profile/delete", "/api/backups/settings", "/api/backups/auto/run", "/api/profile/maintenance"))
_DOMAIN_CODES = frozenset(("internal", "storage.io", "storage.journal_present", "password.policy",
    "profile.unavailable", "profile.damaged", "profile.incompatible", "profile.credentials",
    "profile.name_conflict", "profile.avatar_invalid", "data.invalid", "data.conflict",
    "session.required", "session.stale", "session.expired", "session.unavailable", "instance.stopping",
    # codes of the state readers, profile protection, deletion and backups
    "amount.aggregate_limit", "profile.already_protected", "profile.not_protected",
    "profile.protection_unverified", "profile.password_change_unverified", "profile.deletion_incomplete",
    "backup.destination", "backup.destination_too_long", "backup.collision", "backup.verification",
    "backup.verification_failed",
    "backup.retention_incomplete", "backup.retention_unconfirmed", "backup.password"))
# Warning codes of the automatic backup: public codes, never paths.
_BACKUP_WARNINGS = frozenset(("backup.avatar_omitted", "backup.cleanup", "backup.outcome_unrecorded",
    "backup.retention_incomplete", "backup.retention_revoked", "backup.retention_unconfirmed"))

# Body schema of every POST route. Field types are exact: bool is never an integer.
TEXT, OPTIONAL_TEXT, BOOLEAN, INTEGER = "text", "optional text", "boolean", "integer"
BODY_FIELDS = {
    "/api/profile/maintenance": {"consent": BOOLEAN},
    "/api/public/handshake": {"code": TEXT},
    "/api/public/profiles/create": {"name": TEXT, "password": OPTIONAL_TEXT, "currency_code": TEXT},
    "/api/public/open": {"profile_id": TEXT, "password": OPTIONAL_TEXT},
    "/api/public/preferences": {"theme": TEXT, "language": TEXT, "sidebar_collapsed": BOOLEAN},
    "/api/public/profiles/forget": {"profile_id": TEXT},
    "/api/profile/rename": {"new_name": TEXT},
    "/api/profile/protect": {"new_password": TEXT},
    "/api/profile/password": {"current_password": TEXT, "new_password": TEXT},
    "/api/profile/lock-minutes": {"lock_minutes": INTEGER, "expected_revision": INTEGER},
    "/api/profile/delete": {"password": OPTIONAL_TEXT, "confirmation_name": TEXT, "consent": BOOLEAN},
    "/api/backups/settings": {"auto_enabled": BOOLEAN, "frequency": TEXT, "copies": INTEGER,
                              "folder": OPTIONAL_TEXT},
    "/api/public/updates/check": {"automatic": BOOLEAN},
    "/api/public/updates/preference": {"automatic": BOOLEAN},
    "/api/public/updates/download": {"offer_id": TEXT},
    "/api/public/updates/cancel": {"offer_id": TEXT},
    "/api/public/updates/deliver": {"offer_id": TEXT},
    "/api/public/updates/install": {"offer_id": TEXT, "consent": BOOLEAN},
}  # every other POST route takes exactly {}

# GET /api/state query: only these names, each at most once. Values never need percent encoding.
STATE_QUERY = frozenset(("year", "month", "include_planned", "group_id", "product_id", "product_type",
                         "horizon_date"))
_QUERY_TEXT = re.compile(r"[A-Za-z0-9_=&-]*")
SAFE_INTEGER = ledger.JSON_SAFE_INTEGER_MAX  # 2**53 - 1: exactly representable in JavaScript


def _connection_ended(connection) -> bool:
    """True when the browser has closed or reset a held interface connection (readable, or no longer open)."""
    try:
        readable, _, _ = select.select([connection], [], [], 0)
    except (OSError, ValueError):  # already closed on this side
        return True
    return bool(readable)


def valid_credential(value: object) -> bool:
    return type(value) is str and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _failure(code: str) -> StorageError:
    return StorageError(code, "The HTTP operation could not complete safely.")


def _error_status(code):
    if code == "instance.stopping":
        return 503
    if code == "internal":
        return 500
    if code.startswith("auth.") or code == "profile.credentials":
        return 403
    if code.startswith(("session.", "interface.")) or code == "data.conflict":
        return 409
    return 400


class ApiContext:
    """State shared by all request handlers: credentials and presence. Only the SessionManager uses the engine."""
    def __init__(self, manager, stop_requested: threading.Event, token: str, *, clock=time.monotonic, updates=None):
        if not valid_credential(token):
            raise _failure("internal")
        self.manager = manager
        self.updates = updates
        self.stop_requested = stop_requested
        self._token = token
        self._clock = clock
        self._mutex = threading.Lock()
        self._codes: dict[str, float] = {}
        self._last_contact = self._last_check = clock()
        self._uploads = {"import": False, "restore": False}
        # (identifier, connection) of the page that holds the operational interface, or None.
        self._interface = None

    def claim_interface(self, connection):
        """Give the operational interface to the page on `connection`; return its identifier, or refuse.

        The check and the assignment happen under one lock, so of two simultaneous claims exactly one wins. The
        holder keeps the interface while its connection stays open (Handler._hold_interface). A holder connection
        that is already readable has been closed by its browser (a page never sends on it), so it no longer counts
        even if its thread has not yet released it: closing a tab, reloading or a crashed browser therefore never
        leaves a permanent refusal, and no timer or heartbeat decides who holds the interface.
        """
        with self._mutex:
            self._require_running()
            if self._interface is not None and not _connection_ended(self._interface[1]):
                raise _failure("interface.busy")
            identifier = secrets.token_hex(32)
            self._interface = (identifier, connection)
            return identifier

    def release_interface(self, identifier):
        with self._mutex:
            if self._interface is not None and self._interface[0] == identifier:
                self._interface = None

    def authorize_interface(self, value):
        """Admit a request only from the page that holds the interface, while one does.

        The identifier exists only in that page's memory: a duplicated tab copies session storage, never it. While no
        page holds the interface, requests without one are admitted on the token alone, as for clients that are not a
        browser page (the tests' HTTP clients). Every page of Pecunia claims the interface before anything else.
        """
        with self._mutex:
            held = self._interface
            if value is None and held is None:
                return
            if held is None or not valid_credential(value) or not hmac.compare_digest(value, held[0]):
                raise _failure("interface.required")

    def reserve_upload(self, kind):
        with self._mutex:
            self._require_running()
            if self._uploads[kind]:
                raise _failure("data.conflict")
            self._uploads[kind] = True

    def release_upload(self, kind):
        with self._mutex:
            self._uploads[kind] = False

    def uploads_idle(self):
        with self._mutex:
            return not any(self._uploads.values())

    def _require_running(self):
        if self.stop_requested.is_set():
            raise _failure("instance.stopping")

    def authorize_token(self, token):
        with self._mutex:
            self._require_running()
            if not valid_credential(token) or self._token is None or not hmac.compare_digest(token, self._token):
                raise _failure("auth.token")

    def _purge_codes(self, now):
        self._codes = {code: issued for code, issued in self._codes.items() if now - issued < CODE_SECONDS}

    def issue_launch_code(self):
        with self._mutex:
            self._require_running()
            now = self._clock()
            self._purge_codes(now)
            if len(self._codes) >= CODE_LIMIT:
                raise _failure("auth.launch_code")
            code = secrets.token_hex(32)
            self._require_running()
            self._codes[code] = now
            return code

    def handshake(self, code):
        with self._mutex:
            self._require_running()
            now = self._clock()
            self._purge_codes(now)
            match = next((candidate for candidate in self._codes
                          if valid_credential(code) and hmac.compare_digest(code, candidate)), None)
            if match is None:
                raise _failure("auth.launch_code")
            self._require_running()
            del self._codes[match]
            self._last_contact = max(self._last_contact, now)
            return self._token

    def contact(self):
        with self._mutex:
            self._require_running()
            self._last_contact = max(self._last_contact, self._clock())

    def contact_if_running(self):
        """Record browser contact for an accepted request, unless the server is stopping."""
        with self._mutex:
            if not self.stop_requested.is_set():
                self._last_contact = max(self._last_contact, self._clock())

    def request_stop(self):
        with self._mutex:
            self.stop_requested.set()

    def revoke(self):
        with self._mutex:
            self._token = None
            self._codes.clear()

    def check_timers(self):
        with self._mutex:
            if self.stop_requested.is_set():
                return
            now = self._clock()
            if now - self._last_check > 120:
                # A long gap may mean the computer was suspended, but that is not proven: only the browser-absence timer
                # restarts; the inactivity lock is unaffected.
                self._last_contact = max(self._last_contact, now)
            self._last_check = now
            if now - self._last_contact >= ABSENCE_SECONDS:
                self.stop_requested.set()
                return
        try:
            self.manager.try_expire()
        except StorageError as error:
            if error.code not in ("session.unavailable", "instance.stopping"):
                raise


class _Delivery(Exception):
    """A verified update package to send as a download instead of a JSON answer."""
    def __init__(self, data, filename):
        super().__init__("delivery")
        self.data, self.filename = data, filename


_UPDATE_CODES = frozenset(("update.not_configured", "update.network", "update.timeout", "update.rate_limited",
    "update.response_invalid", "update.manifest_invalid", "update.signature_invalid", "update.verifier_unavailable",
    "update.package_invalid", "update.cancelled", "update.storage", "update.offer_unavailable", "update.busy",
    "update.distribution_unsupported", "update.installation_unverified", "update.installation_shared",
    "update.launch_failed",
    "update.stopping"))


class HttpFailure(Exception):
    def __init__(self, status, code):
        super().__init__(code)
        self.status, self.code = status, code


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON member")
        result[key] = value
    return result


def _reject_constant(value):
    raise ValueError("Non-finite JSON number")


def _access_result(access):
    """Map an access result to JSON: only named public fields, including a partially completed outcome."""
    code = access.error_code if access.error_code in _DOMAIN_CODES else ("internal" if access.error_code else None)
    opened = access.session
    return {"profile_id": access.profile_id, "created": access.created, "opened": access.opened,
            "session": None if opened is None else {"profile_id": opened.profile_id, "session_id": opened.session_id},
            "backup_due": access.backup_due, "error_code": code,
            "warnings": [warning for warning in access.warnings if warning in session._SAFE_NOTES]}


# Result maps: named public fields only; unknown codes become "internal", unknown notes are dropped.


def _public_code(code):
    return None if code is None else code if code in _DOMAIN_CODES else "internal"


def _notes(notes):
    return [note for note in notes if note in session._SAFE_NOTES]


def _session_facts(available, code, notes):
    return {"session_available": available, "session_error_code": _public_code(code),
            "session_warnings": _notes(notes)}


def _profile_entry(entry):
    return {"id": entry.id, "name": entry.name, "status": entry.status, "currency_code": entry.currency_code,
            "created_at": entry.created_at, "protected": entry.protected, "has_avatar": entry.has_avatar}


def _sensitive_result(result):
    opened = result.session
    return {"profile_id": result.profile_id, "operation": result.operation, "outcome": result.outcome,
            "session": None if opened is None else {"profile_id": opened.profile_id, "session_id": opened.session_id},
            "error_code": _public_code(result.error_code), "warnings": _notes(result.warnings),
            "session_error_code": _public_code(result.session_error_code),
            "session_warnings": _notes(result.session_warnings)}


def _backup_settings(value):
    return _pick(value, ("auto_enabled", "frequency", "copies", "folder", "last_attempt_at", "last_success_at",
                         "last_error_code"))


def _auto_backup_result(result):
    native = result.backup_result
    return {"backup": {"status": native.status, "error_code": _public_code(native.error_code),
                       "warnings": [w for w in native.warnings if w in _BACKUP_WARNINGS or w in session._SAFE_NOTES]},
            **_session_facts(result.session_available, result.session_error_code, result.session_warnings)}


# Application state map: every public field is named here; no generic object serialization.


def _scalar(value):
    """None, bool, safe integer or valid text. Anything else (float, Decimal, unsafe integer...) is refused."""
    if value is None or type(value) is bool:
        return value
    if type(value) is int:
        if -SAFE_INTEGER <= value <= SAFE_INTEGER:
            return value
        raise _failure("internal")  # never an approximated number in the browser
    if type(value) is str:
        try:
            value.encode("utf-8")  # a lone surrogate is not transportable text
        except UnicodeError:
            raise _failure("internal") from None
        return value
    raise _failure("internal")


def _pick(item, names):
    return {name: _scalar(getattr(item, name)) for name in names}


def _texts(values):
    """A list of texts (headers, sheet names): every item must be text."""
    if not all(type(value) is str for value in values):
        raise _failure("internal")
    return [_scalar(value) for value in values]


def _rate(value):
    """Savings rate: exact Decimal with one decimal digit, never "-0.0", as a canonical string; None stays null."""
    if value is None:
        return None
    if type(value) is not Decimal or not value.is_finite() or value.as_tuple().exponent != -1 or (
            value.is_zero() and value.is_signed()):
        raise _failure("internal")
    return format(value, "f")


def _instant(value):
    if type(value) is not datetime or value.tzinfo is None:
        raise _failure("internal")
    return value.isoformat(timespec="microseconds")


def _product(product):
    return _pick(product, ("id", "name", "type", "opening_date", "opening_balance_minor", "savings_mode",
                           "savings_bps", "savings_fixed_minor"))


def _import_model(model):
    if not all(type(key) is str and type(value) is str for key, value in model.columns.items()):
        raise _failure("internal")
    return {**_pick(model, ("id", "name", "product_type")),
            "columns": {key: _scalar(value) for key, value in model.columns.items()},
            "description_headers": _texts(model.description_headers),
            "currency_headers": _texts(model.currency_headers), "sheet_names": _texts(model.sheet_names),
            **_pick(model, ("header_row", "amount_mode", "delimiter", "decimal", "date_format"))}


def _flows(totals):
    return _pick(totals, ("income_minor", "expense_minor", "ordinary_net_minor", "transfer_in_minor",
                          "transfer_out_minor", "deduction_minor", "total_in_minor", "total_out_minor",
                          "total_net_minor"))


def _category_totals(totals):
    return {"categories": [_pick(flow, ("category_id", "category_name", "income_minor", "expense_minor",
                                        "income_count", "expense_count")) for flow in totals.categories],
            **_pick(totals, ("income_total_minor", "expense_total_minor", "income_count", "expense_count",
                             "unclassified_count"))}


def _goal_period(period):
    return {"flows": _flows(period.flows),
            **_pick(period, ("activity_count", "status", "target_minor", "spending_budget_minor",
                             "remaining_budget_minor")),
            "savings_rate": _rate(period.savings_rate)}


def _state_json(state):
    """The ApplicationState as JSON data. Nested snapshots repeat the revision and currency, which `state` has
    already proven equal, so they appear once at the top. Lists keep the engine order; null, 0, false and [] are kept distinct."""
    layout = state.settings.product_layout
    projected = state.projected_balances
    return {
        **_pick(state, ("revision", "currency_code", "global_deduction_minor")),
        "reference_time": _instant(state.reference_time),
        **_pick(state, ("as_of_date", "year", "month", "include_planned", "group_id", "product_id",
                        "product_type", "lock_minutes")),
        "profile": _pick(state.profile, ("id", "name", "currency_code", "protected", "has_avatar")),
        "settings": {
            "product_layout": {
                "groups": [{**_pick(group, ("id", "name")), "products": [_product(p) for p in group.products]}
                           for group in layout.groups],
                "ungrouped_products": [_product(p) for p in layout.ungrouped_products],
                "ungrouped_position": _scalar(layout.ungrouped_position)},
            "categories": [_pick(category, ("id", "name")) for category in state.settings.categories],
            "rules": [_pick(rule, ("id", "pattern", "category_id")) for rule in state.settings.rules],
            "import_models": [_import_model(model) for model in state.settings.import_models]},
        "balances": {
            **_pick(state.balances, ("as_of_date", "period_start", "period_end")),
            "product_balances": [_pick(item, ("product_id", "balance_minor"))
                                 for item in state.balances.product_balances],
            **_pick(state.balances, ("global_balance_minor", "income_total_minor", "expense_total_minor"))},
        "projected_balances": None if projected is None else {
            **_pick(projected, ("as_of_date", "horizon_date")),
            "product_balances": [_pick(item, ("product_id", "real_balance_minor", "projected_balance_minor"))
                                 for item in projected.product_balances],
            **_pick(projected, ("global_real_balance_minor", "global_projected_balance_minor"))},
        "movements": [_pick(movement, (
            "id", "date", "product_id", "kind", "amount_minor", "category_id", "description", "note",
            "deduction_minor", "bank_category", "import_batch_id", "source_row", "transfer_id", "transfer_leg",
            "transfer_peer_id", "matched_planned_id")) for movement in state.movements.movements],
        "plans": [_pick(plan, ("id", "product_id", "date", "kind", "amount_minor", "category_id", "description",
                               "transfer_id", "transfer_leg", "matched_transaction_id", "status"))
                  for plan in state.plans.items],
        "annual_report": {
            "months": [{"month": _scalar(month.month), "actual": _flows(month.actual),
                        "scenario": _flows(month.scenario)} for month in state.annual_report.months],
            "year_actual": _flows(state.annual_report.year_actual),
            "year_scenario": _flows(state.annual_report.year_scenario)},
        "category_report": {"month": _scalar(state.category_report.month),
                            "actual": _category_totals(state.category_report.actual),
                            "scenario": _category_totals(state.category_report.scenario)},
        "savings_reports": [{
            "product_id": _scalar(report.product_id),
            "goal": _pick(report.goal, ("mode", "bps", "fixed_minor")),
            "months": [{"month": _scalar(month.month), "actual": _goal_period(month.actual),
                        "scenario": _goal_period(month.scenario)} for month in report.months],
            "year_actual": _goal_period(report.year_actual),
            "year_scenario": _goal_period(report.year_scenario)} for report in state.savings_reports],
        "last_imports": [_pick(item, ("product_id", "last_import_at")) for item in state.last_imports.products],
        "backup_settings": _backup_settings(state.backup_settings),
        "backup_due": _scalar(state.backup_due),
        "journal_status": _scalar(state.journal_status),
    }


def _state_query(query):
    """Strict GET /api/state query -> read_state keyword arguments. Structural problems are request.invalid;
    values are then validated by `state` itself (data.invalid), never corrected here."""
    if not _QUERY_TEXT.fullmatch(query):
        raise HttpFailure(400, "request.invalid")  # no percent encoding, '+', ';', '#' or other separators
    try:
        pairs = urllib.parse.parse_qsl(query, keep_blank_values=True, strict_parsing=True,
                                       max_num_fields=len(STATE_QUERY), errors="strict")
    except ValueError:
        raise HttpFailure(400, "request.invalid") from None
    names = [name for name, _ in pairs]
    values = dict(pairs)
    if len(set(names)) != len(names) or not set(names) <= STATE_QUERY or "year" not in values \
            or any(value == "" for value in values.values()):
        raise HttpFailure(400, "request.invalid")
    arguments = {}
    for name in ("year", "month"):
        if name in values:
            text = values.pop(name)
            if not (text.isascii() and text.isdecimal() and len(text) <= 4):
                raise HttpFailure(400, "request.invalid")
            arguments[name] = int(text)
    if "include_planned" in values:
        text = values.pop("include_planned")
        if text not in ("true", "false"):
            raise HttpFailure(400, "request.invalid")
        arguments["include_planned"] = text == "true"
    arguments.update(values)  # ids, product type and horizon date stay text for the validators of `state`
    return arguments



# Accounting routes and their inputs. These are transport checks only; the engine validates the values.
OPENING_CALCULATION_ROUTE = "/api/settings/opening-balance/calculate"
_OPENING_CALCULATION_FIELDS = frozenset(("start_date", "reference_date", "reference_balance_minor",
                                        "opening_balance_minor"))
ACCOUNTING_POST = frozenset(("/api/settings/preview", "/api/settings/save", OPENING_CALCULATION_ROUTE,
    "/api/transactions/save",
    "/api/transactions/delete/preview", "/api/transactions/delete/confirm", "/api/transfers/save",
    "/api/transfers/link", "/api/transfers/unlink", "/api/plans/save", "/api/plans/delete",
    "/api/plans/confirm", "/api/plans/match", "/api/plans/unmatch", "/api/imports/delete/preview",
    "/api/imports/delete/confirm"))
ACCOUNTING_GET = frozenset(("/api/plans/candidates", "/api/imports"))
_NULL_TEXT = (str, type(None))
_NULL_INT = (int, type(None))
_PRODUCT_FIELDS = {"id": _NULL_TEXT, "name": str, "type": str, "opening_date": _NULL_TEXT,
    "opening_balance_minor": _NULL_INT, "savings_mode": str, "savings_bps": int, "savings_fixed_minor": int}


def _accounting_object(value, required, optional=None):
    """Closed object and exact JSON types; bool never passes as int. No coercion."""
    optional = {} if optional is None else optional
    if type(value) is not dict or not set(required) <= set(value) or set(value) - (set(required) | set(optional)):
        raise HttpFailure(400, "request.invalid")
    fields = required | optional
    for key, item in value.items():
        kind = fields[key]
        if type(item) not in (kind if type(kind) is tuple else (kind,)):
            raise HttpFailure(400, "request.invalid")
        if type(item) in (str, int):
            try:
                _scalar(item)
            except StorageError:
                raise HttpFailure(400, "request.invalid") from None
    return value


def _settings_body(body):
    _accounting_object(body, {"expected_revision": int}, {
        "product_layout": (dict, type(None)), "categories": (list, type(None)),
        "rules": (list, type(None)), "import_models": (list, type(None))})
    result = dict(body)
    def product(value):
        _accounting_object(value, {"name": str, "type": str}, _PRODUCT_FIELDS)
        return settings.ProductInput(**value)
    layout = body.get("product_layout")
    if layout is not None:
        _accounting_object(layout, {"groups": list, "ungrouped_products": list, "ungrouped_position": int})
        groups = []
        for group in layout["groups"]:
            _accounting_object(group, {"name": str, "products": list}, {"id": _NULL_TEXT})
            groups.append(settings.GroupInput(id=group.get("id"), name=group["name"],
                                             products=[product(p) for p in group["products"]]))
        result["product_layout"] = settings.ProductLayout(groups=groups,
            ungrouped_products=[product(p) for p in layout["ungrouped_products"]],
            ungrouped_position=layout["ungrouped_position"])
    for section, fields, constructor in (
        ("categories", {"name": str}, settings.CategoryInput),
        ("rules", {"pattern": str, "category_id": str}, settings.RuleInput)):
        if body.get(section) is not None:
            result[section] = [constructor(**_accounting_object(item, fields, {"id": _NULL_TEXT}))
                               for item in body[section]]
    if body.get("import_models") is not None:
        models = []
        for model in body["import_models"]:
            _accounting_object(model, {"name": str, "columns": dict, "description_headers": list,
                "currency_headers": list, "sheet_names": list, "header_row": _NULL_INT,
                "amount_mode": str, "delimiter": str, "decimal": str, "date_format": str},
                {"id": _NULL_TEXT, "product_type": _NULL_TEXT})
            _accounting_object(model["columns"], {}, {k:str for k in settings.MODEL_COLUMNS})
            for key in ("description_headers", "currency_headers", "sheet_names"):
                for text in model[key]:
                    if type(text) is not str:
                        raise HttpFailure(400, "request.invalid")
                    try:
                        _scalar(text)
                    except StorageError:
                        raise HttpFailure(400, "request.invalid") from None
            models.append(settings.ImportModelInput(**model))
        result["import_models"] = models
    return result


def _accounting_body(path, body):
    revision = {"expected_revision": int}
    if path in ("/api/settings/preview", "/api/settings/save"):
        return _settings_body(body)
    if path == "/api/transactions/save":
        _accounting_object(body, revision | {"product_id": str, "kind": str, "amount_minor": int,
            "date": str, "description": str}, {"transaction_id": _NULL_TEXT, "note": str,
            "category_id": _NULL_TEXT, "deduction_minor": _NULL_INT, "drop_plan_match": bool})
    elif path == "/api/transfers/save":
        if type(body.get("operation")) is not str:
            raise HttpFailure(400, "request.invalid")
        common = revision | {"operation": str}
        if body["operation"] == "create":
            _accounting_object(body, common | {"from_product_id": str, "to_product_id": str,
                "amount_minor": int, "date": str, "description": str}, {"note": str})
        elif body["operation"] == "update":
            _accounting_object(body, common | {"transfer_id": str}, {"out_date": str,
                "out_description": str, "out_note": str, "in_date": str, "in_description": str,
                "in_note": str, "amount_minor": int, "leg": str, "new_product_id": str})
        elif body["operation"] == "change_product":
            _accounting_object(body, common | {"transfer_id": str, "leg": str, "new_product_id": str})
        elif body["operation"] == "reverse":
            _accounting_object(body, common | {"transfer_id": str})
        else:
            raise HttpFailure(400, "request.invalid")
    elif path == "/api/plans/save":
        if type(body.get("operation")) is not str:
            raise HttpFailure(400, "request.invalid")
        operation = body["operation"]
        common = revision | {"operation": str}
        if operation in ("create", "update"):
            fields = common | {"product_id": str, "date": str, "kind": str, "amount_minor": int, "description": str}
            if operation == "update": fields |= {"planned_id": str}
            _accounting_object(body, fields, {"category_id": _NULL_TEXT})
        elif operation in ("create_transfer", "update_transfer"):
            fields = common | {"from_product_id": str, "to_product_id": str, "amount_minor": int,
                "out_date": str, "in_date": str, "out_description": str, "in_description": str}
            if operation == "update_transfer": fields |= {"planned_id": str}
            _accounting_object(body, fields)
        else:
            raise HttpFailure(400, "request.invalid")
    else:
        required, optional = {
            OPENING_CALCULATION_ROUTE: (revision | {"product_id": str, "start_date": str,
                                                     "reference_date": str, "reference_balance_minor": int}, {}),
            "/api/transactions/delete/preview": ({"ids": list}, {}),
            "/api/transactions/delete/confirm": (revision | {"ids": list, "as_of_date": str}, {}),
            "/api/transfers/link": (revision | {"a_id": str, "b_id": str}, {}),
            "/api/transfers/unlink": (revision | {"transfer_id": str}, {}),
            "/api/plans/delete": (revision | {"planned_id": str}, {}),
            "/api/plans/confirm": (revision | {"operation": str, "planned_id": str, "date": str,
                                                  "amount_minor": int, "description": str}, {}),
            "/api/plans/match": (revision | {"planned_id": str, "transaction_id": str, "accept_differences": bool}, {}),
            "/api/plans/unmatch": (revision | {"planned_id": str}, {}),
            "/api/imports/delete/preview": ({"batch_id": str}, {}),
            "/api/imports/delete/confirm": (revision | {"batch_id": str, "as_of_date": str}, {"confirm_modified": bool}),
        }[path]
        _accounting_object(body, required, optional)
        if "ids" in body:
            for item in body["ids"]:
                if type(item) is not str:
                    raise HttpFailure(400, "request.invalid")
                try: _scalar(item)
                except StorageError: raise HttpFailure(400, "request.invalid") from None
        if path == "/api/plans/confirm" and body["operation"] not in ("ordinary", "transfer"):
            raise HttpFailure(400, "request.invalid")
    return body


def _civil_day():
    """The local calendar day, read only inside an engine callback that has been accepted."""
    return datetime.now().astimezone().date()


def _candidates_query(query):
    if not query or not _QUERY_TEXT.fullmatch(query):
        raise HttpFailure(400, "request.invalid")
    try:
        pairs = urllib.parse.parse_qsl(query, keep_blank_values=True, strict_parsing=True, max_num_fields=1, errors="strict")
    except ValueError:
        raise HttpFailure(400, "request.invalid") from None
    if len(pairs) != 1 or pairs[0][0] != "planned_id" or not pairs[0][1]:
        raise HttpFailure(400, "request.invalid")
    return pairs[0][1]


def _delete_preview_json(preview):
    return {**_pick(preview, ("revision", "as_of_date", "income_total_delta_minor", "expense_total_delta_minor")),
        "movements_to_delete": [_pick(r, ("id", "product_id", "kind", "amount_minor", "date", "description", "transfer_id"))
                                for r in preview.movements_to_delete],
        "surviving_counterparts": [_pick(r, ("id", "product_id", "amount_minor", "date", "becomes", "category_id"))
                                    for r in preview.surviving_counterparts],
        "affected_plans": [_pick(r, ("id", "movement_id", "date", "status")) for r in preview.affected_plans],
        "balance_deltas_minor": [{"product_id": _scalar(p), "delta_minor": _scalar(v)}
                                  for p,v in preview.balance_deltas_minor]}


def _settings_preview_json(value):
    return {**_pick(value, ("revision", "currency_code", "as_of_date", "can_save", "global_balance_delta_minor",
                           "income_total_delta_minor", "expense_total_delta_minor")),
        "opening_changes": [{**_pick(c, ("field", "product_id", "name", "previous_date", "previous_minor",
            "proposed_date", "proposed_minor", "previous_balance_minor", "proposed_balance_minor", "balance_delta_minor")),
            "included_transaction_ids": _texts(c.included_transaction_ids),
            "excluded_transaction_ids": _texts(c.excluded_transaction_ids)} for c in value.opening_changes],
        "removed_products": [_pick(c, ("product_id", "movement_count", "forecast_count")) for c in value.removed_products],
        "removed_categories": [{"category_id": _scalar(c.category_id), "transaction_ids": _texts(c.transaction_ids),
            "planned_ids": _texts(c.planned_ids), "removed_rule_ids": _texts(c.removed_rule_ids),
            "previous_category_transaction_ids": _texts(c.previous_category_transaction_ids)} for c in value.removed_categories]}


def _accounting_operation(path, body):
    """Return the engine callback for an accounting route and its result kind. The request body only supplies
    arguments; it can never choose which code runs."""
    arguments = {k:v for k,v in body.items() if k not in ("operation", "expected_revision")}
    revision = body.get("expected_revision")
    if path == "/api/settings/save":
        return lambda db:settings.save_settings(db, revision, **arguments), "revision"
    if path == "/api/transactions/save":
        if "transaction_id" in arguments: arguments["movement_id"] = arguments.pop("transaction_id")
        def save_signed_movement(db):
            # The HTTP amount is signed, while ledger.save_movement takes a positive amount and applies the kind.
            # A sign that contradicts the kind is refused; abs() is never used to hide it.
            native_arguments = arguments
            if arguments["kind"] == "expense":
                if arguments["amount_minor"] >= 0:
                    raise _failure("data.invalid")
                native_arguments = arguments | {"amount_minor": -arguments["amount_minor"]}
            return ledger.save_movement(db, revision, **native_arguments)
        return save_signed_movement, "ordinary"
    if path == "/api/transfers/save":
        operation = body["operation"]
        if operation == "create": return lambda db:ledger.save_transfer(db, revision, **arguments), "transfer"
        if operation == "update": return lambda db:ledger.update_transfer(db, revision, **arguments), "revision"
        if operation == "change_product": return lambda db:ledger.change_transfer_product(db, revision, **arguments), "revision"
        return lambda db:ledger.reverse_transfer(db, revision, **arguments), "transfer"
    if path == "/api/transfers/link":
        return lambda db:ledger.link_transfer(db, revision, **arguments), "transfer"
    if path == "/api/transfers/unlink":
        return lambda db:ledger.unlink_transfer(db, revision, **arguments), "revision"
    if path == "/api/transactions/delete/confirm":
        return lambda db:ledger.confirm_delete_movements(db, revision, today=_civil_day(), **arguments), "revision"
    if path == "/api/imports/delete/confirm":
        return lambda db:ledger.confirm_delete_import_batch(db, revision, today=_civil_day(), **arguments), "revision"
    if path == "/api/plans/save":
        operation = body["operation"]
        if operation in ("create", "update"):
            return lambda db:plans.save_plan(db, revision, **arguments), "ordinary"
        if operation == "create_transfer":
            return lambda db:plans.save_planned_transfer(db, revision, **arguments), "planned_transfer"
        return lambda db:plans.update_planned_transfer(db, revision, **arguments), "planned_transfer"
    if path == "/api/plans/confirm":
        if body["operation"] == "ordinary":
            return lambda db:plans.confirm_plan(db, revision, **arguments), "ordinary"
        return lambda db:plans.confirm_transfer_plan(db, revision, **arguments), "transfer"
    if path == "/api/plans/delete": return lambda db:plans.delete_plan(db, revision, **arguments), "revision"
    if path == "/api/plans/match": return lambda db:plans.match_plan(db, revision, **arguments), "revision"
    if path == "/api/plans/unmatch": return lambda db:plans.unmatch_plan(db, revision, **arguments), "revision"
    raise _failure("internal")


def _accounting_mutation_json(result, kind):
    facts = {"outcome": "completed", **_session_facts(result.session_available,
        result.session_error_code, result.session_warnings)}
    try:
        if kind == "revision": payload = {"revision": _scalar(result.value)}
        elif kind == "ordinary": payload = _pick(result.value, ("id", "revision"))
        elif kind == "transfer": payload = _pick(result.value, ("transfer_id", "out_id", "in_id", "revision"))
        elif kind == "planned_transfer": payload = _pick(result.value, ("transfer_id", "out_planned_id", "in_planned_id", "revision"))
        else: raise _failure("internal")
    except (StorageError, AttributeError, TypeError):
        # The COMMIT was confirmed. A failure while mapping the response cannot undo it or justify a retry;
        # report only that the work was done, without partial data.
        return 500, {"error": {"code": "internal", "field": None, "params": {}}, **facts}
    return 200, {**payload, **facts}


POST_ROUTES = POST_ROUTES | ACCOUNTING_POST
GET_ROUTES = GET_ROUTES | ACCOUNTING_GET
_ACCOUNTING_CODES = frozenset(("product.in_use", "movement.plan_match_conflict", "transfer.has_deduction",
    "transfer.incompatible", "transfer.same_product", "plan.match_differences", "import.batch_not_found",
    "import.confirmation_required", "import.unsafe"))

# File routes (upload, import, models, export, backups, avatar): a fixed list, handled by the same router.
FILE_POST = frozenset(("/api/files", "/api/import/inspect", "/api/import/preview", "/api/import/commit",
    "/api/models/validate", "/api/models/test", "/api/models/export", "/api/models/import-preview",
    "/api/export", "/api/transactions/print", "/api/backups/download", "/api/public/backups/inspect", "/api/public/backups/restore",
    "/api/profile/avatar"))
FILE_GET = frozenset(("/api/public/avatar",))
POST_ROUTES = POST_ROUTES | FILE_POST
GET_ROUTES = GET_ROUTES | FILE_GET
# The import settings a file preview or a model test can refuse because the file gives no single answer for them on
# "auto" (date order, separator, decimal separator, header row) or because the sheet cannot be chosen. Only these
# field names reach the interface, which marks that control; any other `data.invalid` keeps `field` null.
_IMPORT_SETTING_FIELDS = frozenset(("model.date_format", "model.delimiter", "model.decimal", "model.header_row",
                                    "sheet_name"))
_FILE_CODES = frozenset(("import.header_invalid", "import.limits", "import.unreadable", "import.model_invalid", "import.sheet_required",
    "import.sheet_not_found", "import.columns_missing", "import.currency_mismatch", "import.currency_missing",
    "import.preview_stale", "import.confirmation_required", "import.unsafe", "backup.invalid_archive",
    "profile.restore_unverified", "export.limits", "export.unrepresentable", "import.currency_column_dates"))


def _file_body(path, body):
    if path == "/api/import/inspect":
        _accounting_object(body, {"file_id": str}, {"delimiter": str, "sheet_name": _NULL_TEXT, "header_row": _NULL_INT})
    elif path in ("/api/import/preview", "/api/models/test"):
        required = {"file_id": str, "model": dict}
        if path == "/api/import/preview":
            required["product_id"] = str
        optional = {"sheet_name": _NULL_TEXT}
        if path == "/api/import/preview":
            optional["auto_create_categories"] = bool
        _accounting_object(body, required, optional)
        # Only applied to the uploaded file, never saved: the current-import amount modes are allowed here.
        body = {**body, "model": file_imports.model_from_object(body["model"], current_import=True)}
    elif path == "/api/import/commit":
        _accounting_object(body, {"preview_id": str, "expected_revision": int, "rows": list,
                                  "confirm_missing_currency": bool})
        # A preview never has more rows than a file, and a row may be chosen once: more choices cannot be valid.
        if len(body["rows"]) > import_inspect.ROWS_MAX:
            raise HttpFailure(400, "request.invalid")
        choices = []
        for row in body["rows"]:
            _accounting_object(row, {"source_row": int, "category_id": _NULL_TEXT,
                "confirm_possible": bool, "confirm_contended": bool},
                {"link_transaction_id": _NULL_TEXT, "match_planned_id": _NULL_TEXT, "accept_differences": bool,
                 "create_category_group": _NULL_TEXT})
            choices.append(import_commit.ImportRowChoice(**row))
        body = {**body, "rows": choices}
    elif path == "/api/models/validate":
        _accounting_object(body, {"model": dict}, {"resolve_name": bool})
        body = {"models": [file_imports.model_from_object(body["model"])],
                "resolve_name": body.get("resolve_name", False)}
    elif path == "/api/models/export":
        _accounting_object(body, {"models": list})
        if not 1 <= len(body["models"]) <= settings.IMPORT_MODELS_MAX:
            raise HttpFailure(400, "request.invalid")
        body = {"models": [file_imports.model_from_object(value) for value in body["models"]]}
    elif path == "/api/export":
        _accounting_object(body, {"ids": list, "expected_revision": int, "language": str})
        for identifier in body["ids"]:
            _accounting_object({"id": identifier}, {"id": str})
    elif path == "/api/transactions/print":
        _accounting_object(body, {"ids": list, "expected_revision": int})
        for identifier in body["ids"]:
            _accounting_object({"id": identifier}, {"id": str})
    elif path == "/api/public/backups/restore":
        _accounting_object(body, {"upload_id": str, "name": str, "password": _NULL_TEXT})
    elif path == "/api/profile/avatar":
        _accounting_object(body, {"remove": bool})
        if body["remove"] is not True:
            raise HttpFailure(400, "request.invalid")
    else:
        _accounting_object(body, {})
    for key in ("file_id", "preview_id", "upload_id"):
        if key in body and not valid_credential(body[key]):
            raise HttpFailure(400, "request.invalid")
    return body


def _sample_cell(value):
    # Inspection cells are shown to the user as found in the file; they are not amounts. Numbers keep their
    # OOXML meaning, and import_mapping later reads the original bytes again.
    if type(value) is float:
        if not math.isfinite(value):
            raise _failure("internal")
        return {"type": "number", "text": repr(value)}
    if type(value) is int and not -SAFE_INTEGER <= value <= SAFE_INTEGER:
        return {"type": "integer", "text": str(value)}
    if type(value) in (date, datetime, civil_time):
        return {"type": type(value).__name__, "text": value.isoformat()}
    if type(value) is timedelta:
        microseconds = (value.days * 86400 + value.seconds) * 1000000 + value.microseconds
        return {"type": "duration", "microseconds": str(microseconds)}
    return _scalar(value)


def _inspection_json(value):
    return {**_pick(value, ("file_name", "file_format", "sha256", "size", "encoding", "delimiter")),
            "delimiter_candidates": _texts(value.delimiter_candidates), "warnings": _texts(value.warnings),
            "tables": [{**_pick(table, ("name", "row_count", "empty_row_count", "max_columns")),
                        "sample": [{**_pick(row, ("row", "line")),
                                    "values": [_sample_cell(cell) for cell in row.values]} for row in table.sample]}
                       for table in value.tables]}


def _application_json(value):
    return {**_pick(value, ("file_name", "file_format", "sha256", "sheet_name", "encoding", "delimiter",
                            "header_row", "date_format", "decimal", "empty_row_count")),
            "columns": [[_scalar(cell) for cell in column] for column in value.columns],
            "candidates": [_pick(row, ("source_row", "date", "kind", "amount_minor", "description", "note",
                                       "bank_category", "currency")) for row in value.candidates],
            "row_issues": [_pick(issue, ("source_row", "field", "problem")) for issue in value.row_issues],
            "warnings": _texts(value.warnings)}


def _import_preview_json(identifier, value):
    rows = []
    for row in value.rows:
        rows.append({**_pick(row, ("source_row", "import_key", "classification", "transaction_id", "matched_by",
            "selected", "selectable", "needs_confirmation", "matching_contended", "suggested_category_id", "matched_rule_id", "category_group", "suggested_creation_group")),
            "candidate": _pick(row.candidate, ("source_row", "date", "kind", "amount_minor", "description", "note",
                                               "bank_category", "currency")),
            "contended_transaction_ids": _texts(row.contended_transaction_ids),
            "transfer_suggestions": [_pick(item, ("transaction_id", "product_id", "date", "amount_minor", "days_apart"))
                                     for item in row.transfer_suggestions],
            "plan_suggestions": [_pick(item, ("planned_id", "date", "amount_minor", "days_apart",
                                               "amount_difference_minor", "has_differences")) for item in row.plan_suggestions]})
    return {"preview_id": identifier, **_pick(value, ("product_id", "revision", "existing_count", "possible_count",
        "new_count", "invalid_row_count", "has_importable_rows", "contended_row_count")),
        "auto_create_categories": value.auto_create_categories,
        "categories": [{"id": identifier, "name": name} for identifier, name in value.categories],
        "category_groups": [{**_pick(group, ("reference", "count", "existing_category_id", "creation_name", "invalid_name")),
                             "variants": list(group.variants)} for group in value.category_groups],
        "application": _application_json(value.application), "rows": rows,
        "key_counts": [_pick(item, ("import_key", "first_source_row", "file_count", "database_count", "possible_count"))
                       for item in value.key_counts]}


class RequestHandler(BaseHTTPRequestHandler):
    """One thread per TCP connection (ThreadingHTTPServer); each request is admitted on its own.

    HTTP/1.1 lets a browser send its next request on the same connection (RFC 9112 §9.3). A connection stays
    open only after a successful (2xx), complete response to an admitted GET from an HTTP/1.1 client, with no
    request body and no "close" connection option; every other case (POST, refusal, error, download, HTTP/1.0,
    stopping server) answers with "Connection: close" and closes, as HTTP/1.0 did. So bytes that a refused
    request left unread are never parsed as a next request. Authorization never belongs to the connection:
    token, session, Host and Origin are checked again for every request.
    """
    protocol_version = "HTTP/1.1"
    server_version = "Pecunia"
    sys_version = ""
    timeout = 10  # seconds per socket read; also how long an idle persistent connection is kept

    def log_message(self, format, *args):
        """No request log: request targets and credentials must not reach stderr."""

    def handle(self):
        # The library loop, except that the wait between two requests can see a stop (_next_request_started).
        self.close_connection = True
        self.handle_one_request()
        while not self.close_connection and self._next_request_started():
            self.handle_one_request()

    def handle_one_request(self):
        # Per-request state: nothing decided for the previous request on this connection may carry over.
        self.keep_alive = False
        self.route = self.query = None
        # True from the moment this request's status line is written (_send, _download_headers): after that,
        # its bytes may already be on the socket, so no second response may follow (see _send).
        self._response_started = False
        super().handle_one_request()

    def _next_request_started(self):
        """Wait as an idle connection; True once the client has sent bytes of its next request.

        Returns False, and the connection closes, after `timeout` seconds without a request, when the client
        closed or reset the connection, or as soon as the server is stopping: on Windows, closing or shutting
        down a socket does not wake a thread blocked in recv(), so an idle connection would otherwise hold
        server_close() and the instance lock for up to `timeout` seconds (app.run). A request that has already
        started is never cut here: handle_one_request() serves it as before.

        Bytes already received are checked before the stop on purpose. Such a request is answered like one
        queued before the stop: admission refuses every engine request with "instance.stopping" (503), and
        _send closes the connection, so a stopping server answers at most one more request per connection
        and the client gets a definite refusal, not a silent close.
        """
        if self._next_bytes_waiting():  # already read ahead by rfile: select() cannot see those bytes
            return True
        deadline = time.monotonic() + self.timeout
        while not self.server.context.stop_requested.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            readable, _, _ = select.select([self.connection], [], [], min(remaining, IDLE_CHECK_SECONDS))
            if readable:
                return self._next_bytes_waiting()  # readable without bytes means closed or reset
        return False

    def _next_bytes_waiting(self):
        # A non-blocking peek returns bytes buffered in rfile or already in the socket, and b"" both when nothing
        # has arrived and at end of stream; it never consumes them. The read timeout is restored at once.
        self.connection.setblocking(False)
        try:
            return bool(self.rfile.peek(1))
        except OSError:
            return False  # a reset idle connection: close it, there is no request to answer
        finally:
            self.connection.settimeout(self.timeout)

    def send_error(self, code, message=None, explain=None):
        if code == 501 and hasattr(self, "headers"):
            self._handle()
        else:
            self._error(code if code in (400, 414, 431, 505) else 400, "request.invalid")

    def handle_expect_100(self):
        self._error(400, "request.invalid")
        return False

    def do_GET(self):
        self._handle()

    def do_POST(self):
        self._handle()

    def do_HEAD(self):
        self._handle()

    def do_OPTIONS(self):
        self._handle()

    def _one(self, name, *, required=False):
        values = self.headers.get_all(name, [])
        if len(values) > 1 or (required and not values):
            raise HttpFailure(400, "request.invalid")
        return values[0] if values else None

    def _admit_http(self):
        host = f"{HOST}:{self.server.server_address[1]}"
        hosts = self.headers.get_all("Host", [])
        if hosts != [host]:
            raise HttpFailure(403, "request.host")
        origins = self.headers.get_all("Origin", [])
        if (self.command == "POST" and origins != ["http://" + host]) or (
            self.command != "POST" and origins and origins != ["http://" + host]
        ):
            raise HttpFailure(403, "request.origin")
        # BaseHTTPRequestHandler normalizes a leading // before dispatch. Refuse
        # that ambiguous original target instead of treating it as the root.
        target = self.raw_requestline.split(b" ", 2)[1]
        if target.startswith(b"//"):
            raise HttpFailure(404, "request.invalid")
        # A query is allowed on GET /api/state only; the path itself is compared exactly, never decoded.
        route, separator, query = self.path.partition("?")
        if separator and route not in (STATE_ROUTE, "/api/plans/candidates", "/api/public/avatar"):
            raise HttpFailure(404, "request.invalid")
        self.route, self.query = route, query if separator else None
        if route not in GET_ROUTES | POST_ROUTES | STATIC_FILES.keys():
            raise HttpFailure(404, "request.invalid")
        if self.command not in ("GET", "POST") or (
            self.command == "GET" and route not in GET_ROUTES | STATIC_FILES.keys()
        ) or (self.command == "POST" and route not in POST_ROUTES):
            raise HttpFailure(405, "request.invalid")
        for name in ("Content-Length", "Content-Type", "Transfer-Encoding", "Content-Encoding", "Expect",
                     "X-Pecunia-Session", "X-Pecunia-Interface"):
            self._one(name)
        if len(self.headers.get_all("X-Pecunia-Token", [])) > 1:
            raise HttpFailure(403, "auth.token")
        if any(self._one(name) is not None for name in ("Transfer-Encoding", "Content-Encoding", "Expect")):
            raise HttpFailure(400, "request.invalid")
        if route not in STATIC_FILES and route != "/api/public/handshake":
            self.server.context.authorize_token(self._one("X-Pecunia-Token"))
            if route not in INTERFACE_FREE_ROUTES:
                self.server.context.authorize_interface(self._one("X-Pecunia-Interface"))
        elif route not in STATIC_FILES:
            self.server.context._require_running()
        length = self._one("Content-Length")
        if self.command == "GET":
            if length not in (None, "0"):
                raise HttpFailure(400, "request.invalid")
            # Admitted GET without a body: its framing is certain and nothing is left unread, so the connection
            # may serve the next request after a successful response (_send), unless the client is not HTTP/1.1
            # or asked to close.
            self.keep_alive = self.request_version == "HTTP/1.1" and not self._client_asked_to_close()
            return 0
        media = self._one("Content-Type")
        allowed_media = {"application/json"}
        limit = MAX_JSON_BYTES
        if route == "/api/files":
            allowed_media, limit = {"application/octet-stream"}, import_inspect.FILE_MAX_BYTES
        elif route == "/api/public/backups/inspect":
            allowed_media, limit = {"application/octet-stream"}, file_backups.MAX_BACKUP_UPLOAD
        elif route == "/api/profile/avatar" and media == "image/png":
            allowed_media, limit = {"image/png"}, 2 * 1024 * 1024
        elif route in ("/api/models/import-preview", "/api/models/export"):
            limit = file_imports.MAX_MODEL_BYTES
        elif route in ("/api/export", "/api/transactions/print"):
            limit = EXPORT_JSON_BYTES
        elif route == "/api/import/commit":
            limit = IMPORT_COMMIT_JSON_BYTES
        if media not in allowed_media:
            raise HttpFailure(415, "request.media_type")
        if length is None or not length.isascii() or not length.isdecimal():
            raise HttpFailure(400, "request.invalid")
        if len(length) > len(str(limit)) or int(length) > limit:
            raise HttpFailure(413, "request.too_large")
        return int(length)

    def _client_asked_to_close(self):
        # Connection is a comma-separated list of case-insensitive options, possibly split over several fields
        # (RFC 9110 §7.6.1); the library only recognizes a single field whose whole value is "close".
        options = ",".join(self.headers.get_all("Connection", [])).split(",")
        return any(option.strip().lower() == "close" for option in options)

    def _body(self, length):
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise HttpFailure(400, "request.invalid")
        if self.route == "/api/models/import-preview":
            # file_imports checks the model file's own JSON schema and size.
            return {"rawbytes": raw}
        try:
            body = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object, parse_constant=_reject_constant)
            if type(body) is not dict:
                raise ValueError("Object required")
        except (ValueError, UnicodeError, RecursionError):
            raise HttpFailure(400, "request.invalid") from None
        if self.route in ACCOUNTING_POST:
            return _accounting_body(self.route, body)
        if self.route in FILE_POST:
            return _file_body(self.route, body)
        fields = BODY_FIELDS.get(self.route, {})
        if self.route == "/api/public/preferences":
            # A non-empty patch preserves unrelated preferences, also across admitted tabs.
            if not body or body.keys() - fields.keys():
                raise HttpFailure(400, "request.invalid")
            fields = {key: fields[key] for key in body}
        if self.route == "/api/public/open" and "only_if_idle" in body:
            fields = fields | {"only_if_idle": BOOLEAN}
        if set(body) != set(fields):
            raise HttpFailure(400, "request.invalid")
        for key, value in body.items():
            kind = fields[key]
            if value is None and kind == OPTIONAL_TEXT:
                continue
            if kind == BOOLEAN:
                if type(value) is not bool:
                    raise HttpFailure(400, "request.invalid")
                continue
            if kind == INTEGER:
                if type(value) is not int:  # true/false are refused: bool is not an integer here
                    raise HttpFailure(400, "request.invalid")
                continue
            if type(value) is not str:
                raise HttpFailure(400, "request.invalid")
            try:
                value.encode("utf-8")
            except UnicodeError:
                raise HttpFailure(400, "request.invalid") from None
        return body

    def _handle(self):
        try:
            length = self._admit_http()
            if self.route in STATIC_FILES:
                content, mime = _static_content(self.route)
                self._send(200, content, mime)
                return
            if self.route in FILE_POST | FILE_GET:
                self._handle_files(length)
                return
            body = self._body(length) if self.command == "POST" else {}
            if self.route == INTERFACE_ROUTE:
                self._hold_interface()
                return
            try:
                status, response = self._dispatch(body)
            except _Delivery as delivery:
                self._send_download(delivery.data, delivery.filename, "application/zip")
                return
            self._json(status, response)
        except HttpFailure as error:
            self._error(error.status, error.code)
        except ReleaseError as error:
            code = error.code if error.code in _UPDATE_CODES else "internal"
            self._error(409 if code in ("update.offer_unavailable", "update.busy") else
                        503 if code == "update.stopping" else 500 if code == "internal" else 400, code)
        except StorageError as error:
            allowed_codes = _DOMAIN_CODES | {"auth.token", "auth.launch_code", "interface.busy", "interface.required"}
            if getattr(self, "route", None) in ACCOUNTING_POST | ACCOUNTING_GET:
                allowed_codes |= _ACCOUNTING_CODES
            if getattr(self, "route", None) in FILE_POST | FILE_GET:
                allowed_codes |= _FILE_CODES | _ACCOUNTING_CODES
            code = error.code if error.code in allowed_codes else "internal"
            if code == "profile.credentials":
                # Valid instance request and ordinary profile-authentication refusal
                # count as contact; stale/missing session and invalid inputs do not.
                self.server.context.contact_if_running()
            if getattr(self, "route", None) in ("/api/import/commit", "/api/profile/avatar") and code in (
                    "internal", "storage.io", "session.unavailable"):
                self._json(_error_status(code), {"error": {"code": code, "field": None, "params": {}},
                                                "outcome": "unconfirmed"})
                return
            if getattr(self, "route", None) in ACCOUNTING_POST and isinstance(error, settings.ProductInUseError):
                try:
                    params = _pick(error, ("product_id", "movement_count", "forecast_count"))
                except StorageError:
                    code, params = "internal", {}
                self._json(_error_status(code), {"error": {"code": code, "field": None, "params": params}})
            else:
                field = (error.field if code == "data.invalid" and error.field in _IMPORT_SETTING_FIELDS
                         and getattr(self, "route", None) in ("/api/import/preview", "/api/models/test") else None)
                if (getattr(self, "route", None) == OPENING_CALCULATION_ROUTE and code == "data.invalid"
                        and error.field in _OPENING_CALCULATION_FIELDS):
                    field = error.field
                self._error(_error_status(code), code, field)
        except (OSError, TimeoutError):
            # No operation is retried after a truncated body or lost response.
            self._error(400, "request.invalid")
        except Exception:
            self._error(500, "internal")

    def _hold_interface(self):
        """Hold the operational interface for this page until its connection closes or Pecunia stops.

        The answer carries the identifier in a header and then sends no body: the browser keeps reading until the
        connection closes. The page closes it when it is unloaded, the browser's network process when the browser
        exits or crashes, and this thread when Pecunia stops. Any of these ends the hold.
        """
        context = self.server.context
        identifier = context.claim_interface(self.connection)
        self._response_started = True
        self.close_connection = True
        try:
            self.send_response(200)
            for name, value in SECURITY_HEADERS.items():
                self.send_header(name, value)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("X-Pecunia-Interface", identifier)
            self.send_header("Connection", "close")
            self.end_headers()
            # A page never sends on this connection, so readable means closed, reset or misused: all end the hold.
            while not context.stop_requested.is_set():
                readable, _, _ = select.select([self.connection], [], [], IDLE_CHECK_SECONDS)
                if readable:
                    break
        except (OSError, TimeoutError, ValueError):
            # The connection is already gone, which ends the hold exactly as a close does; nothing is left to answer.
            return
        finally:
            context.release_interface(identifier)

    def _handle_files(self, length):
        if self.route in ("/api/models/export", "/api/models/import-preview"):
            context = self.server.context
            context.reserve_upload("import")
            try:
                context.manager.check_file_session(self._one("X-Pecunia-Session"))
                self._handle_file_command(length)
            finally:
                context.release_upload("import")
        else:
            self._handle_file_command(length)

    def _handle_file_command(self, length):
        context = self.server.context
        manager = context.manager
        path = self.route
        token = self._one("X-Pecunia-Session")
        if path == "/api/public/avatar":
            if self.query is None or re.fullmatch(r"profile_id=[0-9a-f]{32}", self.query) is None:
                raise HttpFailure(400, "request.invalid")
            image = manager.public_avatar(self.query[len("profile_id="):])
            self._send(204 if image is None else 200, b"" if image is None else image, "image/png")
            return
        if path in ("/api/files", "/api/public/backups/inspect"):
            self._receive_file(length, token)
            return
        if path == "/api/profile/avatar" and self._one("Content-Type") == "image/png":
            manager.check_file_session(token)
            image = self.rfile.read(length)
            if len(image) != length:
                raise HttpFailure(400, "request.invalid")
            body, action = {"png_bytes": image}, "avatar_set"
        else:
            body = self._body(length)
            actions = {"/api/import/inspect": "inspect", "/api/import/preview": "preview",
                "/api/import/commit": "commit", "/api/models/validate": "model_validate",
                "/api/models/test": "model_test", "/api/models/export": "models_export",
                "/api/models/import-preview": "models_import", "/api/export": "export", "/api/transactions/print": "print",
                "/api/backups/download": "backup", "/api/profile/avatar": "avatar_remove"}
            action = actions.get(path)
        if path == "/api/public/backups/restore":
            result = manager.restore_uploaded_backup(**body)
            try:
                response = {**result, "error_code": result["error_code"] if result["error_code"] in
                    _DOMAIN_CODES | _FILE_CODES else ("internal" if result["error_code"] else None),
                    "profile": None if result["profile"] is None else _profile_entry(result["profile"])}
            except (StorageError, AttributeError, TypeError):
                entry = result["profile"]
                identifier = entry.id if entry is not None and type(entry.id) is str else None
                self._json(500, {"error": {"code": "internal", "field": None, "params": {}},
                    "outcome": result["outcome"], "profile_id": identifier,
                    "upload_available": result["upload_available"]})
                return
            self._json(200 if result["error_code"] is None else 409, response)
            if result["outcome"] == "completed":
                context.contact_if_running()
            return
        if action == "avatar_remove":
            body = {}
        result = manager.file_operation(token, action, **body)
        mutation = action in ("commit", "backup", "avatar_set", "avatar_remove")
        value = result.value if mutation else result
        facts = ({"outcome": "completed", **_session_facts(result.session_available,
            result.session_error_code, result.session_warnings)} if mutation else {})
        if action == "backup":
            try:
                if not result.session_available:
                    self._json(409, {**facts, "download_available": False})
                    return
                with value.open_reader() as reader:
                    self._stream(reader, value.size, value.filename, "application/octet-stream",
                                 {"X-Pecunia-Session-Available": "true",
                                  "X-Pecunia-Warnings": json.dumps([w for w in value.warnings if w in _BACKUP_WARNINGS])})
            finally:
                self._cleanup_transfer(value)
        elif action == "print":
            self._json(200, {"revision": value.revision, "currency_code": value.currency_code,
                "money_in_minor": str(value.money_in_minor), "money_out_minor": str(value.money_out_minor),
                "deduction_minor": str(value.deduction_minor),
                "rows": [{"date": row.date.isoformat(), "group_name": row.group_name,
                    "product_type": row.product_type, "product_name": row.product_name, "kind": row.kind,
                    "category_name": row.category_name, "description": row.description,
                    "amount_minor": row.amount_minor, "deduction_minor": row.deduction_minor, "note": row.note}
                    for row in value.rows]})
        elif action == "export":
            self._send_download(value.file_bytes, value.file_name,
                                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        elif action == "models_export":
            self._send_download(value, "pecunia-models.json", "application/json")
        else:
            try:
                if action == "inspect":
                    response = {"inspection": _inspection_json(value)}
                elif action == "preview":
                    response = _import_preview_json(*value)
                elif action == "model_test":
                    response = {"application": _application_json(value)}
                elif action == "model_validate" and type(value) is dict:
                    response = {"models": [_import_model(model) for model in value["models"]],
                                "revision": _scalar(value["revision"]),
                                "matching_model": None if value["matching_model"] is None else
                                    _pick(value["matching_model"], ("id", "name"))}
                elif action in ("model_validate", "models_import"):
                    response = {"models": [_import_model(model) for model in value]}
                elif action == "commit":
                    response = {**_pick(value, ("batch_id", "created_count", "revision")), **facts}
                else:
                    response = {"profile": _profile_entry(value), **facts}
            except (StorageError, AttributeError, TypeError):
                if not mutation:
                    raise
                # The change was confirmed even if mapping its response failed.
                self._json(500, {"error": {"code": "internal", "field": None, "params": {}}, **facts})
                return
            self._json(200, response)
        if mutation:
            context.contact_if_running()

    def _receive_file(self, length, token):
        context = self.server.context
        manager = context.manager
        kind = "import" if self.route == "/api/files" else "restore"
        context.reserve_upload(kind)
        upload = None
        published = False
        try:
            if kind == "import":
                manager.check_file_session(token)
                encoded_name = self._one("X-Pecunia-File-Name", required=True)
                try:
                    if not encoded_name.isascii() or len(encoded_name) > 3060:
                        raise ValueError("name")
                    name = urllib.parse.unquote_to_bytes(encoded_name).decode("utf-8")
                    if urllib.parse.quote(name, safe="") != encoded_name:
                        raise ValueError("name")
                    import_inspect._check_file_name(name)
                except (ValueError, UnicodeError):
                    raise HttpFailure(400, "request.invalid") from None
                raw = self.rfile.read(length)
                if len(raw) != length:
                    raise HttpFailure(400, "request.invalid")
                identifier = manager.file_operation(token, "upload", data=raw, file_name=name)
                self._json(200, {"file_id": identifier, "size": length})
            else:
                upload = manager.begin_backup_upload()
                remaining = length
                while remaining:
                    block = self.rfile.read(min(remaining, file_backups.BLOCK_SIZE))
                    if not block:
                        raise HttpFailure(400, "request.invalid")
                    upload.write(block)
                    remaining -= len(block)
                identifier, inspection = manager.publish_backup_upload(upload)
                published = True
                self._json(200, {"upload_id": identifier, "inspection": _pick(inspection,
                    ("name", "currency_code", "protected", "created_at", "database_file", "database_size",
                     "database_sha256", "has_avatar", "suggested_name")), "authenticated": False})
        finally:
            if upload is not None and not published:
                self._cleanup_transfer(upload)
            context.release_upload(kind)

    def _cleanup_transfer(self, resource):
        try:
            self.server.context.manager.discard_file_transfer(resource)
        except Exception:
            # Headers may already have been sent. Report a fixed error and leave the temporary file in place (its owner
            # could not confirm a safe deletion); never retry the deletion or send a second body.
            print("storage.io: Private transfer cleanup could not complete.", file=sys.stderr)

    def _download_headers(self, size, filename, media, extra=None):
        if type(filename) is not str or any(c in filename for c in "/\\\r\n\0"):
            raise _failure("internal")
        self.close_connection = True
        self._response_started = True
        self.send_response(200)
        for name, value in SECURITY_HEADERS.items():
            self.send_header(name, value)
        self.send_header("Content-Type", media)
        self.send_header("Content-Length", str(size))
        self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + urllib.parse.quote(filename, safe=""))
        self.send_header("Connection", "close")
        for name, value in (extra or {}).items():
            self.send_header(name, value)
        self.end_headers()

    def _stream(self, reader, size, filename, media, extra=None):
        try:
            self._download_headers(size, filename, media, extra)
            remaining = size
            while remaining:
                block = reader.read(min(remaining, file_backups.BLOCK_SIZE))
                if not block:
                    raise OSError("Incomplete private transfer")
                self.wfile.write(block)
                remaining -= len(block)
        except (OSError, TimeoutError):
            self.close_connection = True  # no replay or second error after response headers

    def _send_download(self, data, filename, media):
        try:
            self._download_headers(len(data), filename, media)
            self.wfile.write(data)
        except (OSError, TimeoutError):
            self.close_connection = True

    def _dispatch(self, body):
        context = self.server.context
        manager = context.manager
        path = self.route
        if path in ACCOUNTING_POST | ACCOUNTING_GET:
            status, result = self._dispatch_accounting(manager, path, body)
            context.contact_if_running()
            return status, result
        if path in PROFILE_ROUTES:
            status, result = self._dispatch_profile(manager, path, body)
            # A confirmed outcome stays confirmed if the stop came after the request was accepted.
            context.contact_if_running()
            return status, result
        if path in UPDATE_POST | UPDATE_GET:
            status, result = self._dispatch_updates(context, path, body)
            context.contact_if_running()
            return status, result
        if path == "/api/public/handshake":
            return 200, {"token": context.handshake(body["code"])}
        if path == "/api/instance/launch-code":
            code = context.issue_launch_code()
            context.contact()
            return 200, {"code": code}
        if path == "/api/presence":
            context.contact()
            return 200, {}
        if path == "/api/app/exit":
            context.request_stop()
            return 202, {}
        if path == "/api/public/bootstrap":
            result = manager.public_bootstrap()
            # The About dialog's facts: how this copy was packaged and the maintainer's donation link, if any.
            result["about"] = {"distribution": context.updates.distribution if context.updates else "unknown",
                               "donation_url": project.donation_url(),
                               "website_url": project.WEBSITE_URL,
                               "update_check_automatic": manager.update_check_preference()}
        elif path == "/api/public/profiles/create":
            result = {"access": _access_result(manager.create_and_open(body["name"], body["password"], body["currency_code"]))}
        elif path == "/api/public/open":
            if "only_if_idle" in body:
                opened = manager.open_with_backup_status(body["profile_id"], body["password"],
                                                        only_if_idle=body["only_if_idle"])
                result = {"access": None if opened is None else _access_result(opened)}
            else:
                result = {"access": _access_result(manager.open_with_backup_status(body["profile_id"], body["password"]))}
        elif path == "/api/session/activity":
            manager.activity(self._one("X-Pecunia-Session"))
            result = {}
        else:  # the route admission leaves only session/close here
            manager.close(self._one("X-Pecunia-Session"))
            result = {}
        # A confirmed engine outcome stays confirmed if the stop came after the request was accepted. It is never
        # erased, so the client is never asked to repeat completed work.
        context.contact_if_running()
        return (409 if result.get("access") and result["access"]["error_code"] else 200), result

    def _dispatch_updates(self, context, path, body):
        """About and update routes. The offer identifier is the only reference the browser can send back."""
        if path == "/api/public/licences":
            return 200, {"documents": notices.documents()}
        updates = context.updates
        if updates is None:
            raise _failure("internal")
        if path == "/api/public/updates":
            return 200, {"updates": updates.status()}
        if path == "/api/public/updates/check":
            return 200, {"updates": updates.check(body["automatic"])}
        if path == "/api/public/updates/preference":
            return 200, {"about": context.manager.save_update_preference(body["automatic"])}
        if path == "/api/public/updates/download":
            return 200, {"updates": updates.start_download(body["offer_id"])}
        if path == "/api/public/updates/cancel":
            return 200, {"updates": updates.cancel_download(body["offer_id"])}
        if path == "/api/public/updates/deliver":
            data, filename = updates.verified_portable(body["offer_id"])
            raise _Delivery(data, filename)
        # install: explicit consent, a verified installer and idle uploads; then the ordinary stop.
        if body["consent"] is not True:
            raise _failure("data.invalid")
        updates.prepare_installation(body["offer_id"], context.uploads_idle)
        context.request_stop()
        return 202, {}

    def _dispatch_profile(self, manager, path, body):
        """One SessionManager entry per route; the profile always comes from the admitted session, never the body.

        The manager builds the results under the engine lock; only plain data is mapped here, and the
        socket write happens after this returns. A refusal before the primitive raises and uses the error envelope;
        a primitive outcome with facts (partial, unverified, session lost) is a result with status 200 or 409.
        """
        session_id = self._one("X-Pecunia-Session")
        if path == STATE_ROUTE:
            arguments = _state_query(self.query or "")
            return 200, {"state": _state_json(manager.read_state(session_id, **arguments))}
        if path == "/api/public/preferences":
            return 200, {"preferences": manager.save_public_preferences(**body)}
        if path == "/api/public/profiles/forget":
            result = manager.forget_missing_profile(body["profile_id"])
            return (200 if result.removed else 409), {"reference": {
                "profile_id": result.profile_id, "removed": result.removed, "avatar_removed": result.avatar_removed,
                "error_code": _public_code(result.error_code)}}
        if path == "/api/profile/rename":
            return 200, {"profile": _profile_entry(manager.rename_current_profile(session_id, body["new_name"]))}
        if path == "/api/profile/maintenance":
            result = manager.maintain_journal(session_id, consent=body["consent"])
            return 200, {"result": {"outcome": _scalar(result["outcome"]),
                "committed": _scalar(result["committed"]), "error_code": _public_code(result["error_code"]),
                "session_available": _scalar(result["session_available"])}}
        if path in ("/api/profile/protect", "/api/profile/password", "/api/profile/delete"):
            if path == "/api/profile/protect":
                result = manager.protect_profile(session_id, body["new_password"])
            elif path == "/api/profile/password":
                result = manager.change_password(session_id, body["current_password"], body["new_password"])
            else:
                result = manager.delete_profile(session_id, password=body["password"],
                                                confirmation_name=body["confirmation_name"], consent=body["consent"])
            return (200 if result.outcome == "completed" else 409), {"result": _sensitive_result(result)}
        if path == "/api/profile/lock-minutes":
            result = manager.set_lock_minutes(session_id, body["lock_minutes"], body["expected_revision"])
            return 200, {"lock_minutes": _scalar(result.lock_minutes), "revision": _scalar(result.revision),
                         **_session_facts(result.session_available, result.session_error_code,
                                          result.session_warnings)}
        if path == "/api/backups/settings":
            result = manager.save_backup_settings(session_id, auto_enabled=body["auto_enabled"],
                                                  frequency=body["frequency"], copies=body["copies"],
                                                  folder=body["folder"])
            return 200, {"backup_settings": _backup_settings(result.backup_settings),
                         **_session_facts(result.session_available, result.session_error_code,
                                          result.session_warnings)}
        # The route admission leaves only /api/backups/auto/run here.
        return 200, _auto_backup_result(manager.run_auto_backup(session_id))

    def _dispatch_accounting(self, manager, path, body):
        session_id = self._one("X-Pecunia-Session")
        if path == "/api/plans/candidates":
            planned_id = _candidates_query(self.query)
            result = manager.execute(session_id, lambda db:plans.read_candidates(
                db, planned_id=planned_id, today=_civil_day()), user_activity=False)
            return 200, {**_pick(result, ("revision", "as_of_date")),
                "planned": _pick(result.planned, ("id", "product_id", "date", "kind", "amount_minor", "description")),
                "candidates": [_pick(r, ("id", "date", "product_id", "kind", "amount_minor", "description"))
                               for r in result.candidates]}
        if path == "/api/imports":
            result = manager.execute(session_id, ledger.list_import_batches, user_activity=False)
            return 200, {"revision": _scalar(result.revision), "batches": [_pick(r, (
                "id", "created_at", "file_name", "sheet_name", "created_count", "remaining_count", "modified_count"))
                for r in result.batches]}
        if path == OPENING_CALCULATION_ROUTE:
            result = manager.execute(session_id, lambda db: ledger.calculate_opening_balance(db, **body),
                                     user_activity=False)
            return 200, _pick(result, ("revision", "product_id", "currency_code", "start_date", "reference_date",
                                       "incoming_minor", "outgoing_minor", "net_minor", "opening_balance_minor"))
        if path == "/api/settings/preview":
            result = manager.execute(session_id, lambda db:settings.preview_settings(
                db, today=_civil_day(), **body), user_activity=False)
            return 200, {"preview": _settings_preview_json(result)}
        if path == "/api/transactions/delete/preview":
            result = manager.execute(session_id, lambda db:ledger.preview_delete_movements(
                db, body["ids"], today=_civil_day()), user_activity=False)
            return 200, {"preview": _delete_preview_json(result)}
        if path == "/api/imports/delete/preview":
            result = manager.execute(session_id, lambda db:ledger.preview_delete_import_batch(
                db, batch_id=body["batch_id"], today=_civil_day()), user_activity=False)
            return 200, {"preview": {**_pick(result, ("batch_id", "file_name", "sheet_name", "imported_at", "needs_second_confirmation")),
                "effects": _delete_preview_json(result.effects),
                "modified_movements": [_pick(r, ("id", "date", "description", "source_row", "change_count"))
                                       for r in result.modified_movements]}}
        operation, kind = _accounting_operation(path, body)
        result = manager.execute_accounting(session_id, operation)
        return _accounting_mutation_json(result, kind)

    def _error(self, status, code, field=None):
        self._json(status, {"error": {"code": code, "field": field, "params": {}}})

    def _json(self, status, data):
        self._send(status, json.dumps(data, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode("ascii"), "application/json")

    def _send(self, status, body, content_type):
        # One request, one response. Every error answer of _handle comes here, so this is the one place that can
        # refuse a second response: a download whose headers or body were already (partly) written can still fail
        # afterwards (for example while its file reader closes). A second status line would follow on the socket
        # and the client would read it as part of the first body. Closing is the only signal left: a body shorter
        # than its Content-Length is a visible truncation.
        if self._response_started:
            self.close_connection = True
            print("http: a response had already started; the later error was not sent and the connection closes.",
                  file=sys.stderr)
            return
        self._response_started = True
        # body is bytes, so Content-Length counts bytes, and the client knows exactly where this response ends.
        # The connection is kept only after a successful (2xx) response to a request admitted for reuse
        # (keep_alive), and never while stopping: an error, even after admission, closes as with HTTP/1.0.
        self.close_connection = (not (self.keep_alive and 200 <= status < 300)
                                 or self.server.context.stop_requested.is_set())
        try:
            self.send_response(status)
            for name, value in SECURITY_HEADERS.items():
                self.send_header(name, value)
            self.send_header("Content-Type", content_type)
            if status != 204:  # a 204 has no content, so no Content-Length either (RFC 9110 §8.6)
                self.send_header("Content-Length", str(len(body)))
            if self.close_connection:
                self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        except (OSError, TimeoutError):
            # The response may be lost after confirmed work; close without replay.
            self.close_connection = True
