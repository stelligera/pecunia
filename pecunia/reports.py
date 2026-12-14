"""Reports of one open profile: monthly and annual money flows, savings goals and categories.

The caller passes the session connection of the open profile; `state` calls these readers inside its snapshot.

`read_annual_report(connection, year=..., as_of_date=..., include_planned=..., group_id=..., product_id=...,
product_type=...)` adds up the money that flowed in one calendar year, month by month, for the whole profile, one
product group, one product or the products of one type. It is a report of FLOWS, not of balances: opening
balances are never flows, and the balance rules (opening day, `as_of_date`) do not apply
(balances are `ledger.read_balances` and `ledger.read_projected_balances`). Nothing is stored or cached.

    report = read_annual_report(connection, year=2026, as_of_date="2026-11-25", include_planned=True)
    december = report.months[11]   # MonthFlows(month=12, actual=FlowTotals(...), scenario=FlowTotals(...))

`read_savings_report(connection, product_id=..., year=..., as_of_date=..., include_planned=...)` applies the
product's savings goal to those same single-product flows: goal, spending budget, remaining budget, savings rate
and status for each month and for the year, from the same rows in one snapshot.

`read_category_report(connection, year=..., as_of_date=..., month=..., include_planned=..., group_id=..., product_id=...,
product_type=...)` splits the same ordinary income and expense by current category for one
month or the year, with row counts.

How it stays safe: inputs are checked first; all reads run in one read transaction (BEGIN, only SELECT, ROLLBACK),
as in the ledger readers; amounts are exact integers (SQLite SUM of integers, Python additions); every value
returned must fit in 2^53 - 1 (`amount.aggregate_limit`), or nothing is returned.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from decimal import Decimal

import sqlcipher3

from pecunia import ledger, settings, storage
from pecunia._validation import FIRST_DATE, LAST_DATE, check_date, check_id, invalid, is_integer
from pecunia.storage import StorageError

FIRST_YEAR, LAST_YEAR = FIRST_DATE.year, LAST_DATE.year  # the approved date domain, 1900-2199
UNGROUPED_SCOPE = "ungrouped"  # read-only scope, never a valid 32-character hexadecimal group ID
# Annual/category reports and application state accept this group_id value without
# creating a group. An empty ungrouped scope returns zeros, not global totals.


@dataclass(frozen=True)
class FlowTotals:
    """The money flows of one month or of the year, in minor units; every value but the nets is never negative.

    - `income_minor`, `expense_minor`: ordinary Income and the size of ordinary Expense (transfers never count).
    - `ordinary_net_minor`: income - expense, signed.
    - `transfer_in_minor`, `transfer_out_minor`: the sizes of the transfer sides (positive side in, negative side out)
      of the products in the scope, each on its own date, kept apart from the ordinary flows.
    - `deduction_minor`: the tax deductions stored on the Expense movements; it never reduces `expense_minor`.
    - `total_in_minor`, `total_out_minor`, `total_net_minor`: only for a single-product report (None otherwise):
      income + transfers in, expense + transfers out, and their signed difference. For a group, a product type or the
      whole profile a transfer between two of its products would count in and out at once, so these are not given
      there.
    """

    income_minor: int
    expense_minor: int
    ordinary_net_minor: int
    transfer_in_minor: int
    transfer_out_minor: int
    deduction_minor: int
    total_in_minor: int | None
    total_out_minor: int | None
    total_net_minor: int | None


@dataclass(frozen=True)
class MonthFlows:
    """One month (1-12) of the report: `actual` from the real movements only; `scenario` adds the pending planned
    items when the report asks for them (otherwise it equals `actual`)."""

    month: int
    actual: FlowTotals
    scenario: FlowTotals


@dataclass(frozen=True)
class AnnualReport:
    """Result of `read_annual_report`, every value from ONE read snapshot of the profile.

    `months` has exactly twelve items, January to December, also when nothing happened. `year_actual` and
    `year_scenario` are the exact sums of the twelve months. The scope is the whole profile (all three None), one
    group (`group_id`), one product (`product_id`) or the products of one type (`product_type`).
    """

    revision: int
    currency_code: str
    year: int
    as_of_date: str
    include_planned: bool
    group_id: str | None
    product_id: str | None
    product_type: str | None
    months: tuple[MonthFlows, ...]
    year_actual: FlowTotals
    year_scenario: FlowTotals


def read_annual_report(
    connection: sqlcipher3.Connection,
    *,
    year: int,
    as_of_date: str,
    include_planned: bool = False,
    group_id: str | None = None,
    product_id: str | None = None,
    product_type: str | None = None,
) -> AnnualReport:
    """Return the money flows of the calendar year `year` (1 January to 31 December, both included), month by month,
    without writing anything.

    Real flows of each month (flow rules, not balance rules): every stored movement dated in the month
    counts, also one dated after `as_of_date` or before its product's opening day; opening balances never count.
    Income and Expense by their CURRENT kind; transfer sides only in `transfer_in_minor` / `transfer_out_minor`;
    deductions as stored on Expense movements.

    Scope: the whole profile (ungrouped products included), a group (the products that belong to it NOW), one
    product, or every product whose CURRENT `products.type` is `product_type` (in any group or none); at most
    one of `group_id`, `product_id`, `product_type`. A transfer side counts only when its own product is in the
    scope, on its own date; a transfer between two products of the scope counts in and out, never as ordinary flow.

    Scenario (`include_planned=True`): the real flows plus the planned items that are dated in the year, on or after
    `as_of_date`, not matched (no `plan_matches` row) and in the scope, each in the month of its date and with its
    own kind and sign; each side of a planned transfer alone. The opening day does not limit them (flows, not
    balances). Planned items carry no deduction, so the scenario's deductions are the real ones.

    `year` is an int from 1900 to 2199 (not a bool or a text); `as_of_date` is a YYYY-MM-DD day given by the caller
    (no clock is read); `include_planned` is a real bool; `product_type` None or exactly one of
    `settings.PRODUCT_TYPES`. Errors: `data.invalid` naming the field (also for a group or product id that matches
    nothing: a report needs an existing scope; an existing empty group, or a valid type without products, gives zeros);
    `internal` for a transaction already open on the connection (left as it is); `amount.aggregate_limit` if any
    returned value is beyond 2^53 - 1 in absolute value, or a SUM overflows SQLite's 64-bit integers. No partial
    result.
    """
    # 1. Check the input. Nothing is read yet.
    as_of = _check_report_period(year, as_of_date, include_planned)
    _check_scope(group_id, product_id, product_type)

    # 2. Read everything in one snapshot. A read transaction holds SQLite's shared lock until ROLLBACK, so no other
    # connection can commit between the revision, the scope and the sums.
    if connection.in_transaction:
        raise StorageError("internal", "A transaction is already open on this connection.")
    connection.execute("BEGIN")
    try:
        return _read_annual_report(connection, year, as_of, include_planned, group_id, product_id, product_type)
    finally:
        if connection.in_transaction:
            connection.execute("ROLLBACK")  # nothing was written: this only ends the snapshot


# One fixed filter for the four scopes, shared by every report query: a NULL parameter switches its clause off. The
# group and type clauses use IN (a subquery), never a JOIN, so no movement or planned row is counted twice; both read
# the CURRENT products of the same snapshot. The type is a bound parameter, never text put into the SQL.
SCOPE_FILTER = """
           AND (:product_id IS NULL OR product_id = :product_id)
           AND (:group_id IS NULL OR product_id IN (
               SELECT id FROM products WHERE group_id = :group_id
                  OR (:group_id = 'ungrouped' AND group_id IS NULL)))
           AND (:product_type IS NULL OR product_id IN (SELECT id FROM products WHERE type = :product_type))"""

# Real flows by month (substr(date, 6, 2) is the month of a stored YYYY-MM-DD date). Both ends of the year are
# included with BETWEEN, so no day outside 1900-2199 is ever built.
REAL_FLOWS_SQL = """
        SELECT substr(date, 6, 2),
               sum(CASE WHEN kind = 'income' THEN amount_minor END),
               sum(CASE WHEN kind = 'expense' THEN -amount_minor END),
               sum(CASE WHEN kind = 'transfer' AND amount_minor > 0 THEN amount_minor END),
               sum(CASE WHEN kind = 'transfer' AND amount_minor < 0 THEN -amount_minor END),
               sum(CASE WHEN kind = 'expense' THEN deduction_minor END),
               count(*)
          FROM transactions
         WHERE date BETWEEN :first_day AND :last_day""" + SCOPE_FILTER + """
         GROUP BY substr(date, 6, 2)"""

# Pending planned items by month: not matched, dated on or after the reference day and inside the year.
PLANNED_FLOWS_SQL = """
        SELECT substr(date, 6, 2),
               sum(CASE WHEN kind = 'income' THEN amount_minor END),
               sum(CASE WHEN kind = 'expense' THEN -amount_minor END),
               sum(CASE WHEN kind = 'transfer' AND amount_minor > 0 THEN amount_minor END),
               sum(CASE WHEN kind = 'transfer' AND amount_minor < 0 THEN -amount_minor END),
               count(*)
          FROM planned
         WHERE date BETWEEN :first_day AND :last_day
           AND date >= :as_of
           AND NOT EXISTS (SELECT 1 FROM plan_matches AS m WHERE m.planned_id = planned.id)""" + SCOPE_FILTER + """
         GROUP BY substr(date, 6, 2)"""


def _read_annual_report(db: sqlcipher3.Connection, year: int, as_of: str, include_planned: bool,
                        group_id: str | None, product_id: str | None, product_type: str | None) -> AnnualReport:
    """The reads and the arithmetic of `read_annual_report`, inside its read transaction."""
    revision = storage.read_revision(db)
    (currency_code,) = db.execute("SELECT currency_code FROM meta WHERE singleton = 1").fetchone()
    _check_scope_exists(db, group_id, product_id)  # a type needs no row: a valid type without products gives zeros

    single_product = product_id is not None  # a type, like a group, may hold several products: no total_* there
    monthly = _monthly_flows(db, year, as_of, include_planned, group_id, product_id, product_type)
    months = [MonthFlows(month, actual, scenario) for month, (actual, scenario, _, _) in enumerate(monthly, start=1)]
    year_actual = _year_totals([m.actual for m in months], single_product)
    year_scenario = _year_totals([m.scenario for m in months], single_product)

    totals = [*(m.actual for m in months), *(m.scenario for m in months), year_actual, year_scenario]
    _check_amount_limit(value for item in totals for value in vars(item).values())
    return AnnualReport(revision, currency_code, year, as_of, include_planned, group_id, product_id, product_type,
                        tuple(months), year_actual, year_scenario)


def _check_report_period(year: object, as_of_date: object, include_planned: object) -> str:
    """The checks shared by the report readers: `year` an int 1900-2199 (not a bool or a text), `as_of_date` a
    YYYY-MM-DD day, `include_planned` a real bool. Returns the day as validated."""
    if not is_integer(year) or not FIRST_YEAR <= year <= LAST_YEAR:
        raise invalid("year", f"must be a whole number from {FIRST_YEAR} to {LAST_YEAR}.")
    as_of = check_date(as_of_date, "as_of_date")
    if not isinstance(include_planned, bool):
        raise invalid("include_planned", "must be true or false.")
    return as_of


def _check_month(month: object) -> None:
    """The optional calendar month, shared by category reports and application state."""
    if month is not None and (not is_integer(month) or not 1 <= month <= 12):
        raise invalid("month", "must be None for the whole year or a whole number from 1 to 12.")


def _check_scope(group_id: object, product_id: object, product_type: object) -> None:
    """The scope of a report: the whole profile (all None), one group, one product or one product type, never two of
    them (no combined filter, even a consistent one); ids well formed; the type exactly one of the schema's types,
    with no alias, trimming or change of case (the single list is `settings.PRODUCT_TYPES`)."""
    if group_id is not None and product_id is not None:
        raise invalid("product_id", "cannot be given together with group_id: choose one scope.")
    if product_type is not None and (group_id is not None or product_id is not None):
        raise invalid("product_type", "cannot be given together with group_id or product_id: choose one scope.")
    # The reserved scope selects SQL NULL membership; None still means all groups.
    if group_id is not None and group_id != UNGROUPED_SCOPE:
        check_id(group_id, "group_id")
    if product_id is not None:
        check_id(product_id, "product_id")
    if product_type is not None and (not isinstance(product_type, str) or product_type not in settings.PRODUCT_TYPES):
        raise invalid("product_type", "must be 'checking', 'prepaid_card', 'wallet' or 'cash'.")


def _check_scope_exists(db: sqlcipher3.Connection, group_id: str | None, product_id: str | None) -> None:
    """The scope must exist in the caller's snapshot; an existing group without products is a valid scope."""
    if group_id is not None and group_id != UNGROUPED_SCOPE and db.execute(
            "SELECT 1 FROM product_groups WHERE id = ?", (group_id,)).fetchone() is None:
        raise invalid("group_id", "no group has this identifier.")
    if product_id is not None and db.execute("SELECT 1 FROM products WHERE id = ?", (product_id,)).fetchone() is None:
        raise invalid("product_id", "no product has this identifier.")


def _monthly_flows(db: sqlcipher3.Connection, year: int, as_of: str, include_planned: bool, group_id: str | None,
                   product_id: str | None, product_type: str | None) -> list[tuple[FlowTotals, FlowTotals, int, int]]:
    """The twelve months of the scope as (actual flows, scenario flows, real rows, planned rows), from the two
    aggregate queries, inside the caller's read transaction. Shared by `read_annual_report` and
    `read_savings_report`, so both use exactly the same rows. Planned rows are 0 when not asked for."""
    parameters = {"first_day": f"{year:04d}-01-01", "last_day": f"{year:04d}-12-31", "as_of": as_of,
                  "group_id": group_id, "product_id": product_id, "product_type": product_type}
    # month -> (income, expense, transfer in, transfer out, deduction, rows); a month without rows is all zeros.
    real = {int(month): tuple(value or 0 for value in sums)
            for month, *sums in ledger._fetch_sums(db, REAL_FLOWS_SQL, parameters)}
    planned = {}
    if include_planned:
        planned = {int(month): tuple(value or 0 for value in sums)
                   for month, *sums in ledger._fetch_sums(db, PLANNED_FLOWS_SQL, parameters)}

    single_product = product_id is not None
    months = []
    for month in range(1, 13):
        income, expense, transfer_in, transfer_out, deduction, real_rows = real.get(month, (0, 0, 0, 0, 0, 0))
        actual = _flow_totals(income, expense, transfer_in, transfer_out, deduction, single_product)
        plan_income, plan_expense, plan_in, plan_out, planned_rows = planned.get(month, (0, 0, 0, 0, 0))
        scenario = _flow_totals(income + plan_income, expense + plan_expense, transfer_in + plan_in,
                                transfer_out + plan_out, deduction, single_product)  # no planned deduction
        months.append((actual, scenario, real_rows, planned_rows))
    return months


def _check_amount_limit(values) -> None:
    """Every returned amount must fit in 2^53 - 1 (the largest integer a JSON number keeps exactly in the browser);
    None (a value that does not apply) is skipped. Exact Python intermediates may be larger."""
    for value in values:
        if value is not None and abs(value) > ledger.JSON_SAFE_INTEGER_MAX:
            raise StorageError("amount.aggregate_limit", "A total of the report is too large to be shown exactly;"
                               " nothing was returned.")


def _read_global_deduction(db: sqlcipher3.Connection, period: tuple[str, str]) -> int:
    """Sum declared actual expense deductions across the profile in the caller's snapshot."""
    amount = ledger._fetch_sums(db,
        "SELECT COALESCE(SUM(deduction_minor), 0) FROM transactions"
        " WHERE kind = 'expense' AND date BETWEEN :first_day AND :last_day",
        {"first_day": period[0], "last_day": period[1]})[0][0]
    _check_amount_limit((amount,))
    return amount


def _flow_totals(income: int, expense: int, transfer_in: int, transfer_out: int, deduction: int,
                 single_product: bool) -> FlowTotals:
    """The metrics of one period from its five sums; the transfer-inclusive totals only for one product."""
    if single_product:
        total_in, total_out = income + transfer_in, expense + transfer_out
        return FlowTotals(income, expense, income - expense, transfer_in, transfer_out, deduction, total_in,
                          total_out, total_in - total_out)
    return FlowTotals(income, expense, income - expense, transfer_in, transfer_out, deduction, None, None, None)


def _year_totals(months: list[FlowTotals], single_product: bool) -> FlowTotals:
    """The year as the exact sum of its twelve months (the nets follow from the sums)."""
    return _flow_totals(sum(m.income_minor for m in months), sum(m.expense_minor for m in months),
                        sum(m.transfer_in_minor for m in months), sum(m.transfer_out_minor for m in months),
                        sum(m.deduction_minor for m in months), single_product)


# Savings goals and spending budgets of one product: read only

GOAL_STATUSES = ("no_data", "not_applicable", "no_income", "over_budget", "on_track")


@dataclass(frozen=True)
class SavingsGoal:
    """The product's savings goal as configured in the snapshot read: `mode` none | percentage | fixed,
    `bps` (1-10000 for a percentage, else 0) and `fixed_minor` (1-10^13 for a fixed goal, else 0). The current
    configuration applies to every month of the report: there is no history of past goals."""

    mode: str
    bps: int
    fixed_minor: int


@dataclass(frozen=True)
class GoalPeriod:
    """The savings result of one month or of the year, for one scenario.

    - `flows`: the annual-report flows of the product; its `total_in_minor` (I), `total_out_minor` (U) and
      `total_net_minor` (N = I - U) are the figures the goal uses, transfers included, the deduction never
      subtracted.
    - `activity_count` (C): the rows counted in the period (real movements; plus the pending planned items in the
      scenario). C = 0 means no data, whatever N is.
    - `status`: one of GOAL_STATUSES.
    - `target_minor` (T), `spending_budget_minor` (B = I - T), `remaining_budget_minor` (R = B - U = N - T): None
      when the goal does not apply to the period (no_data, not_applicable, no_income); 0 is a real amount.
    - `savings_rate`: N / I * 100 with one decimal (a `Decimal`, half away from zero) when a goal is configured, the
      period has activity and I > 0; otherwise None. It is not the share of the goal reached.
    """

    flows: FlowTotals
    activity_count: int
    status: str
    target_minor: int | None
    spending_budget_minor: int | None
    remaining_budget_minor: int | None
    savings_rate: Decimal | None


@dataclass(frozen=True)
class MonthGoal:
    """One month (1-12): `actual` from the real movements; `scenario` with the pending planned items when asked
    (otherwise equal to `actual`)."""

    month: int
    actual: GoalPeriod
    scenario: GoalPeriod


@dataclass(frozen=True)
class SavingsReport:
    """Result of `read_savings_report`, every value from ONE read snapshot: twelve months and the year."""

    revision: int
    currency_code: str
    year: int
    as_of_date: str
    include_planned: bool
    product_id: str
    goal: SavingsGoal
    months: tuple[MonthGoal, ...]
    year_actual: GoalPeriod
    year_scenario: GoalPeriod


def read_savings_report(
    connection: sqlcipher3.Connection,
    *,
    product_id: str,
    year: int,
    as_of_date: str,
    include_planned: bool = False,
) -> SavingsReport:
    """Return the savings goal, spending budget, remaining budget, savings rate and status of one product for each
    month of `year` and for the year, without writing anything.

    Flows: exactly the single-product flows of `read_annual_report` (same rows, same rules, same snapshot): I =
    income + transfers in, U = expense + transfers out, N = I - U; real movements of the year also after
    `as_of_date` or before the opening day; in the scenario the unmatched planned items dated in the year on or after
    `as_of_date`. The deduction never reduces U. The goal is the product's CURRENT configuration.

    Per period, in this order: no rows (C = 0) -> `no_data`; mode none -> `not_applicable`; percentage with I = 0 ->
    `no_income`; otherwise T = savings_fixed_minor (fixed, also when I = 0) or (I * bps + 5000) // 10000 (percentage,
    half up to the nearest minor unit), B = I - T, R = B - U, and `over_budget` if R < 0 else `on_track`. The year
    adds up the flows of all twelve months; T_year is the sum of the months' T (never 12 x fixed, never a percentage
    of I_year); B_year = I_year - T_year and R_year = B_year - U_year, so the spending of months without a goal still
    counts; its status follows the same order on the year's figures. Rates use the period's own N and I.

    Inputs as in `read_annual_report` (`year` int 1900-2199, `as_of_date` YYYY-MM-DD, `include_planned` bool) and a
    `product_id` that must exist. Errors: `data.invalid` naming the field; `internal` for a transaction already open
    on the connection (left as it is); `profile.damaged` if the stored goal breaks the savings goal rules of
    `settings` (never repaired);
    `amount.aggregate_limit` if any returned amount is beyond 2^53 - 1. No partial result.
    """
    # 1. Check the input. Nothing is read yet.
    as_of = _check_report_period(year, as_of_date, include_planned)
    check_id(product_id, "product_id")

    # 2. Read the goal and the flows in one snapshot (BEGIN, only SELECT, ROLLBACK), as the other readers do.
    if connection.in_transaction:
        raise StorageError("internal", "A transaction is already open on this connection.")
    connection.execute("BEGIN")
    try:
        return _read_savings_report(connection, product_id, year, as_of, include_planned)
    finally:
        if connection.in_transaction:
            connection.execute("ROLLBACK")  # nothing was written: this only ends the snapshot


def _read_savings_report(db: sqlcipher3.Connection, product_id: str, year: int, as_of: str,
                         include_planned: bool) -> SavingsReport:
    """The reads and the arithmetic of `read_savings_report`, inside its read transaction."""
    revision = storage.read_revision(db)
    (currency_code,) = db.execute("SELECT currency_code FROM meta WHERE singleton = 1").fetchone()
    row = db.execute("SELECT savings_mode, savings_bps, savings_fixed_minor FROM products WHERE id = ?",
                     (product_id,)).fetchone()
    if row is None:
        raise invalid("product_id", "no product has this identifier.")
    goal = SavingsGoal(*row)
    try:  # the same check as saving a goal: a stored goal it would refuse is damage, never a goal to guess
        settings._check_savings_goal(goal.mode, goal.bps, goal.fixed_minor, "product")
    except StorageError:
        raise StorageError("profile.damaged", "The stored savings goal of the product is not valid; nothing was"
                           " returned.") from None

    monthly = _monthly_flows(db, year, as_of, include_planned, group_id=None, product_id=product_id, product_type=None)
    months = []
    for month, (actual, scenario, real_rows, planned_rows) in enumerate(monthly, start=1):
        months.append(MonthGoal(month, _month_goal(actual, real_rows, goal),
                                _month_goal(scenario, real_rows + planned_rows, goal)))
    year_actual = _year_goal([m.actual for m in months], goal)
    year_scenario = _year_goal([m.scenario for m in months], goal)

    periods = [*(m.actual for m in months), *(m.scenario for m in months), year_actual, year_scenario]
    _check_amount_limit(value for period in periods for value in (*vars(period.flows).values(), period.target_minor,
                                                                    period.spending_budget_minor,
                                                                    period.remaining_budget_minor))
    return SavingsReport(revision, currency_code, year, as_of, include_planned, product_id, goal, tuple(months),
                         year_actual, year_scenario)


def _month_goal(flows: FlowTotals, activity_count: int, goal: SavingsGoal) -> GoalPeriod:
    """The goal of one month from its flows (a pure function: no database)."""
    income = flows.total_in_minor
    if activity_count == 0 or goal.mode == "none" or (goal.mode == "percentage" and income == 0):
        return _goal_period(flows, activity_count, goal, target=None)
    if goal.mode == "fixed":
        target = goal.fixed_minor  # also when the month has no income: then B and R are negative
    else:
        target = (income * goal.bps + 5000) // 10000  # half up to the nearest minor unit; income and bps >= 0
    return _goal_period(flows, activity_count, goal, target)


def _year_goal(months: list[GoalPeriod], goal: SavingsGoal) -> GoalPeriod:
    """The year: flows and rows of all twelve months; T is the sum of the months' T (months without a goal add
    nothing), so B and R include the spending of every month."""
    flows = _year_totals([m.flows for m in months], single_product=True)
    activity_count = sum(m.activity_count for m in months)
    if activity_count == 0 or goal.mode == "none" or (goal.mode == "percentage" and flows.total_in_minor == 0):
        return _goal_period(flows, activity_count, goal, target=None)
    target = sum(m.target_minor for m in months if m.target_minor is not None)
    return _goal_period(flows, activity_count, goal, target)


def _goal_period(flows: FlowTotals, activity_count: int, goal: SavingsGoal, target: int | None) -> GoalPeriod:
    """Status, budgets and rate of a period. `target` None means the goal does not apply: the status explains why."""
    income, spent, net = flows.total_in_minor, flows.total_out_minor, flows.total_net_minor
    rate = _savings_rate(net, income) if goal.mode != "none" and activity_count > 0 and income > 0 else None
    if target is None:
        if activity_count == 0:
            status = "no_data"
        elif goal.mode == "none":
            status = "not_applicable"
        else:
            status = "no_income"
        return GoalPeriod(flows, activity_count, status, None, None, None, rate)
    budget = income - target
    remaining = budget - spent  # = net - target; never limited to zero
    status = "over_budget" if remaining < 0 else "on_track"
    return GoalPeriod(flows, activity_count, status, target, budget, remaining, rate)


def _savings_rate(net: int, income: int) -> Decimal:
    """N / I * 100 rounded to one decimal, the exact half away from zero, computed with integers only.

    The rate in tenths of a point is |N| * 1000 / I: its integer part and remainder decide the rounding, then the sign
    comes back. The Decimal is built from its digits (sign, digits, exponent -1), so no float and no Decimal context
    (precision or rounding mode of the environment) is ever involved."""
    tenths, remainder = divmod(abs(net) * 1000, income)
    if 2 * remainder >= income:
        tenths += 1
    sign = 1 if net < 0 and tenths else 0  # a rate of 0.0 is never "-0.0"
    return Decimal((sign, tuple(int(digit) for digit in str(tenths)), -1))


# Ordinary income and expense by category: read only


@dataclass(frozen=True)
class CategoryFlow:
    """The ordinary flows of one category in the period: `category_id` and `category_name` (as stored) are both None
    for the rows without a category. Amounts in minor units, never negative; counts are rows, not categories."""

    category_id: str | None
    category_name: str | None
    income_minor: int
    expense_minor: int
    income_count: int
    expense_count: int


@dataclass(frozen=True)
class CategoryTotals:
    """One scenario: every category with ordinary activity in the period (no others), ordered by expense descending,
    then real categories before the unclassified row, then name key, then id; and the exact sums of those rows.
    `unclassified_count` is the income + expense rows of the unclassified row (0 without one)."""

    categories: tuple[CategoryFlow, ...]
    income_total_minor: int
    expense_total_minor: int
    income_count: int
    expense_count: int
    unclassified_count: int


@dataclass(frozen=True)
class CategoryReport:
    """Result of `read_category_report`, every value from ONE read snapshot. `month` is None for the whole year.
    `actual` from the real movements; `scenario` adds the pending planned items when asked (otherwise equal). The
    scope is the one asked: at most one of `group_id`, `product_id`, `product_type` is not None."""

    revision: int
    currency_code: str
    year: int
    month: int | None
    as_of_date: str
    include_planned: bool
    group_id: str | None
    product_id: str | None
    product_type: str | None
    actual: CategoryTotals
    scenario: CategoryTotals


def read_category_report(
    connection: sqlcipher3.Connection,
    *,
    year: int,
    as_of_date: str,
    month: int | None = None,
    include_planned: bool = False,
    group_id: str | None = None,
    product_id: str | None = None,
    product_type: str | None = None,
) -> CategoryReport:
    """Return the ordinary income and expense of each category for one month (`month` 1-12) or the whole `year`,
    with row counts, without writing anything.

    The rows are exactly the ordinary rows of `read_annual_report`: Income and Expense dated in the period
    (both ends included), also after `as_of_date` or before an opening day; transfer sides never, in any scope; the
    deduction never reduces the expense. Rows are grouped by their CURRENT category id; rows without a category form
    one row with id and name None, never merged with a real category, whatever its name. In the scenario the pending
    planned items count as in the annual report (unmatched, dated in the period on or after `as_of_date`, in the
    scope, Income or Expense only), with their own current category. So, for the same period, scope, scenario and
    revision, the sums of the categories equal the annual report's `income_minor` and `expense_minor`.

    Inputs and scopes as in `read_annual_report` (also `product_type`: the products of that current type, a
    valid type without products giving empty totals), plus `month`: None or an int 1-12 (not a bool, a text or 0).
    Errors: `data.invalid` naming the field (also for a group or product id that matches nothing); `internal` for a
    transaction already open on the connection (left as it is); `profile.damaged` if a row names a category that does
    not exist (nothing is shown or repaired); `amount.aggregate_limit` if an amount or a count returned is beyond
    2^53 - 1, or a SUM overflows SQLite's 64-bit integers. No partial result.
    """
    # 1. Check the input. Nothing is read yet.
    as_of = _check_report_period(year, as_of_date, include_planned)
    _check_month(month)
    _check_scope(group_id, product_id, product_type)

    # 2. Read everything in one snapshot (BEGIN, only SELECT, ROLLBACK), as the other readers do.
    if connection.in_transaction:
        raise StorageError("internal", "A transaction is already open on this connection.")
    connection.execute("BEGIN")
    try:
        return _read_category_report(connection, year, month, as_of, include_planned, group_id, product_id,
                                     product_type)
    finally:
        if connection.in_transaction:
            connection.execute("ROLLBACK")  # nothing was written: this only ends the snapshot


# Ordinary rows by current category; only Income and Expense rows are read, so a transfer side never adds a row or
# a count. GROUP BY category_id keeps NULL as one group of its own.
REAL_CATEGORY_SQL = """
        SELECT category_id,
               sum(CASE WHEN kind = 'income' THEN amount_minor END),
               sum(CASE WHEN kind = 'expense' THEN -amount_minor END),
               count(CASE WHEN kind = 'income' THEN 1 END),
               count(CASE WHEN kind = 'expense' THEN 1 END)
          FROM transactions
         WHERE date BETWEEN :first_day AND :last_day
           AND kind IN ('income', 'expense')""" + SCOPE_FILTER + """
         GROUP BY category_id"""

# The same for the pending planned items (the scenario conditions of the annual report).
PLANNED_CATEGORY_SQL = """
        SELECT category_id,
               sum(CASE WHEN kind = 'income' THEN amount_minor END),
               sum(CASE WHEN kind = 'expense' THEN -amount_minor END),
               count(CASE WHEN kind = 'income' THEN 1 END),
               count(CASE WHEN kind = 'expense' THEN 1 END)
          FROM planned
         WHERE date BETWEEN :first_day AND :last_day
           AND date >= :as_of
           AND kind IN ('income', 'expense')
           AND NOT EXISTS (SELECT 1 FROM plan_matches AS m WHERE m.planned_id = planned.id)""" + SCOPE_FILTER + """
         GROUP BY category_id"""


def _read_category_report(db: sqlcipher3.Connection, year: int, month: int | None, as_of: str, include_planned: bool,
                          group_id: str | None, product_id: str | None, product_type: str | None) -> CategoryReport:
    """The reads and the arithmetic of `read_category_report`, inside its read transaction."""
    revision = storage.read_revision(db)
    (currency_code,) = db.execute("SELECT currency_code FROM meta WHERE singleton = 1").fetchone()
    _check_scope_exists(db, group_id, product_id)  # a type needs no row: a valid type without products is empty

    if month is None:
        first_day, last_day = f"{year:04d}-01-01", f"{year:04d}-12-31"
    else:  # calendar.monthrange knows leap years; the last day is never outside 1900-2199
        first_day = f"{year:04d}-{month:02d}-01"
        last_day = f"{year:04d}-{month:02d}-{calendar.monthrange(year, month)[1]:02d}"
    parameters = {"first_day": first_day, "last_day": last_day, "as_of": as_of, "group_id": group_id,
                  "product_id": product_id, "product_type": product_type}
    # category id (None = unclassified) -> [income, expense, income rows, expense rows]
    real = {category_id: [value or 0 for value in sums]
            for category_id, *sums in ledger._fetch_sums(db, REAL_CATEGORY_SQL, parameters)}
    scenario = {category_id: list(values) for category_id, values in real.items()}
    if include_planned:
        for category_id, *sums in ledger._fetch_sums(db, PLANNED_CATEGORY_SQL, parameters):
            totals = scenario.setdefault(category_id, [0, 0, 0, 0])
            for index, value in enumerate(sums):
                totals[index] += value or 0

    # Names and name keys of the same snapshot. A row naming a category that does not exist is damage: refused, never
    # shown as unclassified (the foreign key makes it impossible in a valid file).
    names = {category_id: (name, name_key)
             for category_id, name, name_key in db.execute("SELECT id, name, name_key FROM categories")}
    if any(category_id is not None and category_id not in names for category_id in scenario):
        raise StorageError("profile.damaged", "A movement or planned item names a category that does not exist;"
                           " nothing was returned.")
    actual_totals = _category_totals(real, names)
    scenario_totals = _category_totals(scenario, names)

    _check_amount_limit(value for totals in (actual_totals, scenario_totals)
                        for value in (totals.income_total_minor, totals.expense_total_minor, totals.income_count,
                                      totals.expense_count, *(amount for flow in totals.categories for amount in
                                                              (flow.income_minor, flow.expense_minor,
                                                               flow.income_count, flow.expense_count))))
    return CategoryReport(revision, currency_code, year, month, as_of, include_planned, group_id, product_id,
                          product_type, actual_totals, scenario_totals)


def _category_totals(sums: dict[str | None, list[int]], names: dict[str, tuple[str, str]]) -> CategoryTotals:
    """One scenario from its sums by category: ordered rows and their exact totals."""
    flows = [CategoryFlow(category_id, names[category_id][0] if category_id is not None else None, *values)
             for category_id, values in sums.items()]

    def order(flow: CategoryFlow) -> tuple:
        # Expense descending; at equal expense real categories (0) before the unclassified row (1), then the name
        # key (casefold of NFC, the key that keeps names unique, as in `settings.read_settings`), then the id.
        if flow.category_id is None:
            return (-flow.expense_minor, 1, "", "")
        return (-flow.expense_minor, 0, names[flow.category_id][1], flow.category_id)

    flows.sort(key=order)
    unclassified = next((f for f in flows if f.category_id is None), None)
    return CategoryTotals(
        categories=tuple(flows),
        income_total_minor=sum(f.income_minor for f in flows),
        expense_total_minor=sum(f.expense_minor for f in flows),
        income_count=sum(f.income_count for f in flows),
        expense_count=sum(f.expense_count for f in flows),
        unclassified_count=0 if unclassified is None else unclassified.income_count + unclassified.expense_count,
    )
