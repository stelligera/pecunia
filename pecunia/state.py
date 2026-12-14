"""The application state shown by the interface, read in one SQLite snapshot of the session's profile.

Every figure of one response (settings, balances, movements, plans, reports, backup status) comes from the same
read transaction, so the interface never mixes data from two revisions. Only the SessionManager calls this module.
It uses the internal `_read_*` functions of the other modules: their public readers open their own transaction and
must not be called inside this one. The public profile JSON and the avatar are files, not part of the database:
they are protected by the instance lock and the engine lock, which keep Pecunia's own writers out, not by SQLite
isolation.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import UTC, datetime

import sqlcipher3

from pecunia import backup, ledger, plans, profiles, reports, settings, storage
from pecunia._validation import check_date, invalid
from pecunia.storage import StorageError


@dataclass(frozen=True)
class CurrentProfile:
    id: str
    name: str
    currency_code: str
    protected: bool
    has_avatar: bool


@dataclass(frozen=True)
class ApplicationState:
    """The data read for one response. `api` converts it to JSON; nothing stores it.

    The annual and category reports follow the selected group, product or product type. The movement and plan
    lists and the balances always cover the whole profile. There is one savings report per product with a savings
    goal, because the dashboard shows every goal.
    """
    revision: int
    currency_code: str
    reference_time: datetime
    as_of_date: str
    year: int
    month: int | None
    include_planned: bool
    group_id: str | None
    product_id: str | None
    product_type: str | None
    lock_minutes: int
    profile: CurrentProfile
    settings: settings.SettingsSnapshot
    balances: ledger.BalancesSnapshot
    projected_balances: ledger.ProjectedBalancesSnapshot | None
    movements: ledger.MovementsSnapshot
    plans: plans.PlansSnapshot
    annual_report: reports.AnnualReport
    category_report: reports.CategoryReport
    savings_reports: tuple[reports.SavingsReport, ...]
    last_imports: ledger.LastImportsSnapshot
    backup_settings: backup.BackupSettings
    backup_due: bool
    journal_status: str
    global_deduction_minor: int


def _now() -> datetime:
    # Capture one instant, then resolve its local civil date; UTC may name another day.
    return datetime.now(UTC).astimezone()


def _read_state(connection: sqlcipher3.Connection, lock: profiles.InstanceLock,
                profile_id: str, protected: bool, *, reference_time: datetime, year: int,
                month: int | None, include_planned: bool, group_id: str | None,
                product_id: str | None, product_type: str | None,
                horizon_date: str | None) -> ApplicationState:
    """Read the application state. Called only by the SessionManager, which already holds the engine lock.

    Arguments are validated before BEGIN. A transaction the caller left open is refused, never ended here. After an
    error `storage._rollback_after_error` rolls back or closes the connection, and the SessionManager checks the
    connection before any result leaves it; a failed ROLLBACK is never retried.
    """
    as_of = reports._check_report_period(year, reference_time.date().isoformat(), include_planned)
    reports._check_month(month)
    reports._check_scope(group_id, product_id, product_type)
    horizon = None
    if horizon_date is not None:
        if not include_planned:
            raise invalid("horizon_date", "requires include_planned.")
        horizon = check_date(horizon_date, "horizon_date")
        if horizon < as_of:
            raise invalid("horizon_date", "must not be before as_of_date.")
    if month is None:
        period = (f"{year:04d}-01-01", f"{year:04d}-12-31")
    else:
        period = (f"{year:04d}-{month:02d}-01",
                  f"{year:04d}-{month:02d}-{calendar.monthrange(year, month)[1]:02d}")

    if connection.in_transaction:
        raise StorageError("internal", "A transaction is already open on this connection.")
    connection.execute("BEGIN")  # deferred: the snapshot starts with the first SELECT, on meta
    try:
        result = _compose(connection, lock, profile_id, protected, reference_time, as_of,
                          year, month, include_planned, group_id, product_id, product_type, horizon, period)
    except BaseException as primary:
        storage._rollback_after_error(connection, primary)
        raise
    # Outside the handler, so a failing ROLLBACK is not rolled back a second time. The SessionManager then closes
    # the connection or, if its state is uncertain, sets it aside and stops using it.
    connection.execute("ROLLBACK")
    return result


def _compose(db, lock, profile_id, protected, reference_time, as_of, year, month,
             include_planned, group_id, product_id, product_type, horizon, period) -> ApplicationState:
    row = db.execute("SELECT data_revision, currency_code, lock_minutes FROM meta WHERE singleton=1").fetchone()
    if row is None or not settings.valid_lock_minutes(row[2]):
        raise StorageError("profile.damaged", "The profile metadata is missing or invalid.")
    revision, currency, lock_minutes = row
    _, public_path = profiles._profile_paths(lock, profile_id)
    metadata = profiles._read_metadata_strict(public_path, profile_id)
    if metadata["currency_code"] != currency:
        raise StorageError("profile.damaged", "The public and database currencies differ.")
    avatar = metadata["avatar"] and profiles._usable_avatar(profiles._avatar_path(lock, profile_id)) is not None
    profile = CurrentProfile(profile_id, metadata["name"], currency, protected, avatar)

    configuration = settings._read_settings(db)
    balances = ledger._read_balances(db, as_of, period)
    projected = None if horizon is None else ledger._read_projected_balances(db, as_of, horizon)
    # The dashboard filters never remove rows from the general movement and plan lists.
    movements = ledger._read_movements(db, {name: None for name in (
        "period_start", "period_end", "product_id", "kind", "category_id", "group_id")})
    planned = plans._read_plans(db, as_of)
    global_deduction = reports._read_global_deduction(db, period)
    annual = reports._read_annual_report(db, year, as_of, include_planned, group_id, product_id, product_type)
    categories = reports._read_category_report(db, year, month, as_of, include_planned,
                                                group_id, product_id, product_type)
    layout = configuration.product_layout
    products = [product for group in layout.groups for product in group.products]
    products.extend(layout.ungrouped_products)
    savings = tuple(reports._read_savings_report(db, product.id, year, as_of, include_planned)
                    for product in products if product.savings_mode != "none")
    imports = ledger._read_last_imports(db)
    backup_settings = backup._read_backup_settings_row(db)
    backup_due = backup.is_auto_backup_due(backup_settings, now=reference_time.astimezone(UTC))

    # Defensive check on the values already read: every part must carry the same revision and currency. It never
    # reads again outside the snapshot and never retries.
    components = (configuration, balances, movements, planned, annual, categories, imports, *savings)
    if projected is not None:
        components += (projected,)
    for item in components:
        if item.revision != revision or getattr(item, "currency_code", currency) != currency:
            raise StorageError("internal", "The application state is inconsistent; nothing was returned.")
    return ApplicationState(revision, currency, reference_time, as_of, year, month, include_planned,
                            group_id, product_id, product_type, lock_minutes, profile, configuration,
                            balances, projected, movements, planned, annual, categories, savings,
                            imports, backup_settings, backup_due, profiles.read_journal_status(lock, profile_id),
                            global_deduction)
