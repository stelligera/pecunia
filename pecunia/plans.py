"""Planned items: reading, saving, matching, confirming and deleting planned movements and planned transfers.

The first operation below is `plans/match`, the manual match of a planned item to an existing movement.

`match_plan(connection, expected_revision, planned_id=..., transaction_id=..., accept_differences=...)` records that
an existing movement resolves an existing planned item. It writes ONE row in `plan_matches` and nothing else: no
movement or planned item is created, changed or deleted, so balances, amounts, dates, categories, transfers,
`change_count` and import provenance stay as they are. The planned item then counts as matched for every reading.

`_check_plan_match` is the only copy of the rules a plan match must meet. It is used here and by the import
confirmation (`import_commit`), where the movement does not exist yet: the caller passes the movement's
product, signed amount and date instead of a row. It reads, never writes, and opens no transaction.

`confirm_plan(connection, expected_revision, planned_id=..., date=..., amount_minor=..., description=...)`
confirms an ORDINARY planned item as happened: in one transaction it creates the effective Income/Expense with the
values the caller gives and matches it to the planned item. Planned transfers are refused by it.

`confirm_transfer_plan(connection, expected_revision, planned_id=..., date=..., amount_minor=..., description=...)`
 confirms a PLANNED TRANSFER as happened: in one transaction it creates the two sides of an effective transfer
(with `ledger._insert_transfer_sides`, the same INSERTs as `ledger.save_transfer`) and matches each to its planned
side. If one planned side is already matched, nothing is written.

`unmatch_plan(connection, expected_revision, planned_id=...)` deletes the ONE `plan_matches` row of a planned
item; the movement and the planned item stay unchanged. For a planned transfer only the named side is unmatched.

`save_plan(connection, expected_revision, planned_id=..., product_id=..., date=..., kind=..., amount_minor=...,
category_id=..., description=...)` creates or edits an ORDINARY planned item (Income/Expense) in one
transaction; a matched item keeps its product and its kind. Planned transfers are not created or edited here.

`save_planned_transfer(connection, expected_revision, from_product_id=..., to_product_id=..., amount_minor=...,
out_date=..., in_date=..., out_description=..., in_description=...)` creates a PLANNED TRANSFER: two `planned`
rows with one new `transfer_id`, each side with its own date and description. Creation only.

`update_planned_transfer(connection, expected_revision, planned_id=..., ...)` replaces the values of both sides
of an existing planned transfer in one transaction; if one side is matched, the products of both sides are locked.

`delete_plan(connection, expected_revision, planned_id=...)` deletes an ordinary planned item, or both sides of
a planned transfer, in one transaction; their matches go by `ON DELETE CASCADE`, movements are never touched.

`list_plans(connection, as_of_date=...)` reads every planned item with its current match and a status derived
at read time (matched, expired, pending), in one read-only snapshot; it never writes.
"""

from __future__ import annotations

import sqlcipher3

import secrets
from dataclasses import dataclass
from datetime import date as calendar_date

from pecunia import ledger, storage
from pecunia._validation import AMOUNT_MAX_MINOR, check_date, check_id, check_revision, invalid, is_integer
from pecunia.storage import StorageError


@dataclass(frozen=True)
class PlanView:
    """One `planned` row as read by `list_plans`. A planned transfer gives two of them (`out` and `in`)."""

    id: str
    product_id: str
    date: str
    kind: str  # income | expense | transfer
    amount_minor: int  # signed, as stored
    category_id: str | None
    description: str
    transfer_id: str | None
    transfer_leg: str | None  # out | in for a planned transfer, otherwise None
    matched_transaction_id: str | None  # only from a current plan_matches row
    status: str  # matched | expired | pending, derived at read time, never stored


@dataclass(frozen=True)
class PlansSnapshot:
    """Result of `list_plans`: the data revision and the planned items of the same snapshot."""

    revision: int
    as_of_date: str
    items: tuple[PlanView, ...]


def list_plans(connection: sqlcipher3.Connection, *, as_of_date: str) -> PlansSnapshot:
    """Return every planned item with its current match and status, without writing anything.

    One `PlanView` per `planned` row, ordered by date then id: the two sides of a planned transfer are two items
    with the same `transfer_id`, each with its own status (one matched side does not make the pair matched).
    The status of each item, in this order: `matched` if a `plan_matches` row exists for it (whatever the date),
    `expired` if its date is before `as_of_date`, otherwise `pending` (the same rule as the deletion preview). It is
    derived here and never stored; an unmatched item does not prove that the operation has not happened (removing a
    match keeps the movement). `as_of_date` is the caller's local day (`YYYY-MM-DD`); no clock is read.

    All reads run in one read transaction (BEGIN, only SELECT, ROLLBACK), as in the preview readers: the revision
    and the rows come from the same snapshot, nothing is written and no revision is used. A transaction already open
    on the connection is refused (`internal`) and left as it is. A planned transfer whose pair is not complete and
    consistent is refused (`profile.damaged`) rather than shown as a normal transfer. Errors: `data.invalid` on
    `as_of_date`.
    """
    # 1. Check the input. Nothing is read yet.
    stored_as_of = check_date(as_of_date, "as_of_date")

    # 2. Read everything in one snapshot. A read transaction holds SQLite's shared lock until ROLLBACK, so no other
    # connection can commit between the revision and the rows.
    if connection.in_transaction:
        raise StorageError("internal", "A transaction is already open on this connection.")
    connection.execute("BEGIN")
    try:
        return _read_plans(connection, stored_as_of)
    finally:
        if connection.in_transaction:
            connection.execute("ROLLBACK")  # nothing was written: this only ends the snapshot


def _read_plans(db: sqlcipher3.Connection, as_of: str) -> PlansSnapshot:
    """The reads of `list_plans`, inside its read transaction."""
    revision = storage.read_revision(db)
    rows = db.execute(
        "SELECT p.id, p.product_id, p.date, p.kind, p.amount_minor, p.category_id, p.description, p.transfer_id,"
        " p.transfer_leg, m.transaction_id FROM planned AS p LEFT JOIN plan_matches AS m ON m.planned_id = p.id"
        " ORDER BY p.date, p.id"
    ).fetchall()
    # Every planned transfer must be a whole pair before any of its sides is shown (`_read_planned_pair`, read only).
    for transfer_id in sorted({row[7] for row in rows if row[7] is not None}):
        _read_planned_pair(db, transfer_id)
    items = []
    for planned_id, product_id, day, kind, amount, category_id, description, transfer_id, leg, movement_id in rows:
        if movement_id is not None:
            status = "matched"
        elif day < as_of:  # both are YYYY-MM-DD, so the text order is the date order
            status = "expired"
        else:
            status = "pending"
        items.append(PlanView(planned_id, product_id, day, kind, amount, category_id, description, transfer_id, leg,
                              movement_id, status))
    return PlansSnapshot(revision, as_of, tuple(items))


@dataclass(frozen=True)
class SavedPlan:
    """Result of `save_plan`: the planned item's identifier and the data revision after the commit."""

    id: str
    revision: int


def save_plan(
    connection: sqlcipher3.Connection,
    expected_revision: int,
    *,
    planned_id: str | None = None,
    product_id: str,
    date: str,
    kind: str,
    amount_minor: int,
    category_id: str | None = None,
    description: str,
) -> SavedPlan:
    """Create an ORDINARY planned item (`planned_id=None`) or replace the fields of an existing one.

    A planned item is an Income or an Expense: `kind` is 'income' or 'expense' and `amount_minor` is SIGNED (positive
    for an Income, negative for an Expense); a sign that does not match the kind is refused, never corrected. The
    category is optional (None). Planned transfers are neither created nor edited here.

    On an edit every field above is replaced; `id` and `created_at` stay and `updated_at` is refreshed. A save always
    writes, even with values equal to the stored ones (the convention of `save_movement` and `update_transfer`).
    An UNMATCHED planned item may change everything, product and kind included. A MATCHED one (a `plan_matches`
    row) may change its date, its amount with the same sign, its category and its description, but not its product
    or its kind: the match points to (planned id, product) and needs the same sign (invariant I2). To change them the
    user first removes the match with `unmatch_plan`; this function never does it. The match itself, the movement
    and the real balances are never touched, even when the planned date or amount now differ from the movement's.

    Order of the checks: the input (revision, ids, kind, amount and sign, date, description), then in the transaction
    the revision (`data.conflict`), the planned item on an edit (exists, not a planned transfer), the product, the
    category, then the match rule. Errors: `data.invalid` with the field, `data.conflict`. Nothing is written on any
    error.
    """
    # 1. Check the input. Nothing is read or written yet.
    check_revision(expected_revision)
    if planned_id is not None:
        check_id(planned_id, "planned_id")
    check_id(product_id, "product_id")
    if category_id is not None:
        check_id(category_id, "category_id")
    if not isinstance(kind, str) or kind not in ledger.MOVEMENT_KINDS:
        raise invalid("kind", "must be 'income' or 'expense'.")
    if not is_integer(amount_minor) or not 1 <= abs(amount_minor) <= AMOUNT_MAX_MINOR:
        raise invalid("amount_minor", "must be a whole number of minor units, not 0, from -10^13 to 10^13.")
    if (amount_minor > 0) != (kind == "income"):
        raise invalid("amount_minor", "must be positive for an Income and negative for an Expense.")
    stored_date = check_date(date)
    stored_description = ledger._check_description(description)
    saved_id = planned_id if planned_id is not None else secrets.token_hex(16)
    now = storage._utc_timestamp()

    # 2. One transaction: storage.write checks the revision first, then the checks below and the only write, then
    # the invariants (I2 would also refuse a sign change of a matched item) and the revision step.
    def operation(db: sqlcipher3.Connection) -> None:
        current = None
        if planned_id is not None:
            current = db.execute("SELECT product_id, kind FROM planned WHERE id = ?", (planned_id,)).fetchone()
            if current is None:
                raise invalid("planned_id", "no planned item has this identifier.")
            if current[1] == "transfer":
                raise invalid("planned_id", "is one side of a planned transfer; planned transfers are not edited here.")
        # References are checked inside the transaction, so they cannot disappear before the write.
        if db.execute("SELECT 1 FROM products WHERE id = ?", (product_id,)).fetchone() is None:
            raise invalid("product_id", "no product has this identifier.")
        if category_id is not None and db.execute(
            "SELECT 1 FROM categories WHERE id = ?", (category_id,)
        ).fetchone() is None:
            raise invalid("category_id", "no category has this identifier.")

        if current is None:
            db.execute("INSERT INTO planned (id, product_id, date, kind, amount_minor, category_id, description,"
                       " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (saved_id, product_id, stored_date, kind, amount_minor, category_id, stored_description, now,
                        now))
        else:
            current_product_id, current_kind = current
            if db.execute("SELECT 1 FROM plan_matches WHERE planned_id = ?", (planned_id,)).fetchone():
                problem = "cannot change while the planned item is matched; remove the match with unmatch_plan first."
                if product_id != current_product_id:
                    raise invalid("product_id", problem)
                if kind != current_kind:  # the kind decides the sign (checked above)
                    raise invalid("kind", problem)
            # The transfer columns stay NULL: an ordinary item has none and none is written here.
            db.execute("UPDATE planned SET product_id = ?, date = ?, kind = ?, amount_minor = ?, category_id = ?,"
                       " description = ?, updated_at = ? WHERE id = ?",
                       (product_id, stored_date, kind, amount_minor, category_id, stored_description, now, planned_id))

    revision = storage.write(connection, expected_revision, operation)
    return SavedPlan(saved_id, revision)


@dataclass(frozen=True)
class SavedPlannedTransfer:
    """Result of `save_planned_transfer`: the planned pair identifier, its two planned items and the data revision.

    These are PLANNED items, not movements (`ledger.SavedTransfer` describes effective movements). `out_planned_id`
    is the side on the source product (-X), `in_planned_id` the side on the destination product (+X).
    """

    transfer_id: str
    out_planned_id: str
    in_planned_id: str
    revision: int


def save_planned_transfer(
    connection: sqlcipher3.Connection,
    expected_revision: int,
    *,
    from_product_id: str,
    to_product_id: str,
    amount_minor: int,
    out_date: str,
    in_date: str,
    out_description: str,
    in_description: str,
) -> SavedPlannedTransfer:
    """Create a planned transfer of `amount_minor` from one product to another (creation only).

    `amount_minor` is the positive amount, as in `ledger.save_transfer`. One transaction writes two `planned` rows
    with the same new `transfer_id`: the `out` side on `from_product_id` with -X and the `in` side on `to_product_id`
    with +X, each pointing to the other (peer leg and peer amount). Unlike an effective transfer each side has its
    OWN date and description, because the two sides of a planned transfer may be expected on different days; they
    may be equal. No category, no movement, no match: real balances
    do not change. Editing and deleting planned transfers are not part of this function.

    Order of the checks, as in `ledger.save_transfer`: the input (revision, the two product ids, two different
    products `transfer.same_product`, amount, out date, in date, out description, in description), then in the
    transaction the revision (`data.conflict`) and the existence of the two products (`data.invalid`). Nothing is
    written on any error.
    """
    # 1. Check the input with the rules of a manual transfer (ledger). Nothing is read or written yet.
    check_revision(expected_revision)
    check_id(from_product_id, "from_product_id")
    check_id(to_product_id, "to_product_id")
    if from_product_id == to_product_id:
        raise StorageError("transfer.same_product", "A transfer needs two different products; nothing was written.")
    amount = ledger._check_amount(amount_minor)  # positive, 1 to 10^13, never a bool or a float
    stored_out_date = check_date(out_date, "out_date")
    stored_in_date = check_date(in_date, "in_date")
    stored_out_description = ledger._check_description(out_description, "out_description")
    stored_in_description = ledger._check_description(in_description, "in_description")

    transfer_id, out_id, in_id = secrets.token_hex(16), secrets.token_hex(16), secrets.token_hex(16)
    now = storage._utc_timestamp()  # one timestamp for both sides
    sides = (
        # (planned id, product, date, description, leg, signed amount, peer leg, peer amount)
        (out_id, from_product_id, stored_out_date, stored_out_description, "out", -amount, "in", amount),
        (in_id, to_product_id, stored_in_date, stored_in_description, "in", amount, "out", -amount),
    )

    # 2. One transaction: storage.write checks the revision first, then the products and the two INSERTs, then the
    # invariants (I1 also refuses two planned sides on one product) and the revision step.
    def operation(db: sqlcipher3.Connection) -> None:
        # Both products are checked inside the transaction, so they cannot disappear before the write.
        for field, product_id in (("from_product_id", from_product_id), ("to_product_id", to_product_id)):
            if db.execute("SELECT 1 FROM products WHERE id = ?", (product_id,)).fetchone() is None:
                raise invalid(field, "no product has this identifier.")
        for planned_id, product_id, side_date, side_description, leg, signed_amount, peer_leg, peer_amount in sides:
            # The first side points to a side that does not exist yet: the deferred foreign key of `planned` allows
            # this until COMMIT, where it proves that both sides exist with opposite amounts.
            db.execute(
                "INSERT INTO planned (id, product_id, date, kind, amount_minor, transfer_id, transfer_leg,"
                " transfer_peer_leg, transfer_peer_amount_minor, description, created_at, updated_at)"
                " VALUES (?, ?, ?, 'transfer', ?, ?, ?, ?, ?, ?, ?, ?)",
                (planned_id, product_id, side_date, signed_amount, transfer_id, leg, peer_leg, peer_amount,
                 side_description, now, now),
            )

    revision = storage.write(connection, expected_revision, operation)
    return SavedPlannedTransfer(transfer_id, out_id, in_id, revision)


def update_planned_transfer(
    connection: sqlcipher3.Connection,
    expected_revision: int,
    *,
    planned_id: str,
    from_product_id: str,
    to_product_id: str,
    amount_minor: int,
    out_date: str,
    in_date: str,
    out_description: str,
    in_description: str,
) -> SavedPlannedTransfer:
    """Replace the values of the existing planned transfer that `planned_id` (either side) belongs to.

    The input has the meaning of `save_planned_transfer`: the `out` side gets `from_product_id`, -amount, `out_date`
    and `out_description`; the `in` side gets `to_product_id`, +amount, `in_date` and `in_description`. The direction
    comes from the stored legs, never from the side that `planned_id` names. Both rows are updated in one
    transaction and keep their ids, their `transfer_id`, their legs, `created_at`, no category; peer amounts follow
    the new amount. A save always writes, even with unchanged values (revision + 1, `updated_at` refreshed).

    Rules: without matches the products may change too (also swapped, they stay two different
    products). If at least ONE side is matched (`plan_matches`), the products of BOTH sides are locked: only the
    amount, the dates and the descriptions may change. The matches, the movements and the real balances are never
    touched, even when the planned values now differ from the movements; the user removes the matches with
    `unmatch_plan` before changing a product (never done here).

    Order of the checks: the input as in `save_planned_transfer` (with `planned_id` after the revision), then in the
    transaction the revision (`data.conflict`), the planned item (exists, is a planned transfer: `data.invalid` on
    `planned_id`), its pair (complete and consistent, otherwise `profile.damaged`), the two products (exist), then
    the match lock (`data.invalid` on `from_product_id`, then `to_product_id`). Nothing is written on any error.
    """
    # 1. Check the input with the rules of a manual transfer (ledger). Nothing is read or written yet.
    check_revision(expected_revision)
    check_id(planned_id, "planned_id")
    check_id(from_product_id, "from_product_id")
    check_id(to_product_id, "to_product_id")
    if from_product_id == to_product_id:
        raise StorageError("transfer.same_product", "A transfer needs two different products; nothing was written.")
    amount = ledger._check_amount(amount_minor)  # positive, 1 to 10^13, never a bool or a float
    stored_out_date = check_date(out_date, "out_date")
    stored_in_date = check_date(in_date, "in_date")
    stored_out_description = ledger._check_description(out_description, "out_description")
    stored_in_description = ledger._check_description(in_description, "in_description")
    now = storage._utc_timestamp()  # one timestamp for both sides
    pair: dict[str, str] = {}  # filled inside the transaction: the ids are read there, not trusted from the caller

    # 2. One transaction: storage.write checks the revision first, then the checks below, the two UPDATEs, the
    # invariants (I1: two products, I2: the sign of a matched side) and the revision step.
    def operation(db: sqlcipher3.Connection) -> None:
        named = db.execute("SELECT kind, transfer_id FROM planned WHERE id = ?", (planned_id,)).fetchone()
        if named is None:
            raise invalid("planned_id", "no planned item has this identifier.")
        kind, planned_transfer_id = named
        if kind != "transfer":
            raise invalid("planned_id", "is not a planned transfer; a planned Income or Expense is edited with"
                                        " save_plan.")
        (out_id, out_product_id), (in_id, in_product_id) = _read_planned_pair(db, planned_transfer_id)
        # Both products are checked inside the transaction, so they cannot disappear before the write.
        for field, product_id in (("from_product_id", from_product_id), ("to_product_id", to_product_id)):
            if db.execute("SELECT 1 FROM products WHERE id = ?", (product_id,)).fetchone() is None:
                raise invalid(field, "no product has this identifier.")
        # A match points to (planned id, product) with an IMMEDIATE foreign key, so the lock must come before any
        # UPDATE; it covers both sides as soon as one of them is matched, so a half-matched pair keeps its structure.
        if db.execute("SELECT 1 FROM plan_matches WHERE planned_id IN (?, ?)", (out_id, in_id)).fetchone():
            problem = ("cannot change while a side of the planned transfer is matched; remove its matches with"
                       " unmatch_plan first.")
            if from_product_id != out_product_id:
                raise invalid("from_product_id", problem)
            if to_product_id != in_product_id:
                raise invalid("to_product_id", problem)

        sides = (
            # (planned id, product, date, description, signed amount, peer amount); legs and transfer_id stay
            (out_id, from_product_id, stored_out_date, stored_out_description, -amount, amount),
            (in_id, to_product_id, stored_in_date, stored_in_description, amount, -amount),
        )
        for side_id, product_id, side_date, side_description, signed_amount, peer_amount in sides:
            # After the first UPDATE the two sides may disagree on the amount: the reciprocal foreign key of
            # `planned` is deferred until COMMIT, where it proves both sides opposite again.
            db.execute("UPDATE planned SET product_id = ?, date = ?, amount_minor = ?, transfer_peer_amount_minor = ?,"
                       " description = ?, updated_at = ? WHERE id = ?",
                       (product_id, side_date, signed_amount, peer_amount, side_description, now, side_id))
        pair.update(transfer_id=planned_transfer_id, out_id=out_id, in_id=in_id)

    revision = storage.write(connection, expected_revision, operation)
    return SavedPlannedTransfer(pair["transfer_id"], pair["out_id"], pair["in_id"], revision)


def match_plan(
    connection: sqlcipher3.Connection,
    expected_revision: int,
    *,
    planned_id: str,
    transaction_id: str,
    accept_differences: bool,
) -> int:
    """Match the planned item `planned_id` to the existing movement `transaction_id`; return the new data revision.

    Rules: the movement exists and resolves no other planned item; the planned
    item exists and has no match; both are on the same product and have the same sign; if the date or the amount
    differ, even by one day or one minor unit, `accept_differences` must be True (the values are never adapted).
    The ±10 days / ±10 % of the import suggestions do not limit a manual match. Expired planned items and single legs
    of a planned transfer are allowed, and so is a movement that is a transfer side: the schema and invariant I2
    only require the product and the sign.

    Order of the checks, when several apply: the input (revision, ids, the bool), then in the transaction the
    movement (exists, not matched), then the planned item in the order of the import (exists, not matched, product,
    sign, differences). Errors: `data.invalid` (with the field), `data.conflict` (stale revision),
    `plan.match_differences`. Nothing is written on any error.
    """
    # 1. Check the input. Nothing is read or written yet.
    check_revision(expected_revision)
    check_id(planned_id, "planned_id")
    check_id(transaction_id, "transaction_id")
    if type(accept_differences) is not bool:
        raise invalid("accept_differences", "must be True or False.")
    now = storage._utc_timestamp()

    # 2. One transaction: storage.write checks the revision first, then runs the checks below before the only write,
    # then the invariants (I2: same sign) and the revision step; any error rolls everything back.
    def operation(db: sqlcipher3.Connection) -> None:
        movement = db.execute("SELECT product_id, date, amount_minor FROM transactions WHERE id = ?",
                              (transaction_id,)).fetchone()
        if movement is None:
            raise invalid("transaction_id", "no movement has this identifier.")
        if db.execute("SELECT 1 FROM plan_matches WHERE transaction_id = ?", (transaction_id,)).fetchone():
            raise invalid("transaction_id", "is already matched to a planned item.")
        product_id, movement_date, movement_amount = movement
        _check_plan_match(db, planned_id, product_id=product_id, signed_amount=movement_amount,
                          movement_date=movement_date, accept_differences=accept_differences,
                          field="planned_id", who="The movement")
        db.execute("INSERT INTO plan_matches (planned_id, transaction_id, product_id, matched_at) VALUES (?, ?, ?, ?)",
                   (planned_id, transaction_id, product_id, now))

    return storage.write(connection, expected_revision, operation)


def unmatch_plan(connection: sqlcipher3.Connection, expected_revision: int, *, planned_id: str) -> int:
    """Remove the match of the planned item `planned_id`; return the new data revision.

    Only that ONE `plan_matches` row is deleted. The movement and the planned item are never changed (no UPDATE or
    DELETE on `transactions` or `planned`), so balances, transfers, categories, import provenance and `change_count`
    stay as they are; the planned item simply counts as unmatched again (whether it is pending or expired is a
    reading by date, not a stored state). For a planned transfer only the named side loses its match: the match of
    the other side and the effective transfer pair stay.

    Order of the checks: the input (revision, id), then in the transaction the revision (`data.conflict`), the
    planned item (exists, is matched: `data.invalid` on `planned_id`; an unmatched item is never a silent success).
    Nothing is written on any error.
    """
    # 1. Check the input. Nothing is read or written yet.
    check_revision(expected_revision)
    check_id(planned_id, "planned_id")

    # 2. One transaction: storage.write checks the revision first, then the checks below and the only write.
    def operation(db: sqlcipher3.Connection) -> None:
        if db.execute("SELECT 1 FROM planned WHERE id = ?", (planned_id,)).fetchone() is None:
            raise invalid("planned_id", "no planned item has this identifier.")
        if db.execute("SELECT 1 FROM plan_matches WHERE planned_id = ?", (planned_id,)).fetchone() is None:
            raise invalid("planned_id", "is not matched to a movement.")
        deleted = db.execute("DELETE FROM plan_matches WHERE planned_id = ?", (planned_id,)).rowcount
        # planned_id is the primary key and the row was just found in this same write transaction, so exactly one
        # row goes. Anything else (for example a trigger skipping the DELETE) must not become a silent success.
        if deleted != 1:
            raise StorageError("internal", "The match could not be removed; nothing was written.")

    return storage.write(connection, expected_revision, operation)


def delete_plan(connection: sqlcipher3.Connection, expected_revision: int, *, planned_id: str) -> int:
    """Delete the planned item `planned_id`; return the new data revision (`plans/delete`).

    Rules: an ordinary planned item (Income/Expense) is deleted alone. A planned transfer is always deleted
    WHOLE: `planned_id` may name either side and both sides go, in this one transaction (there is no deletion of one
    side). The `plan_matches` rows of the deleted items go with them through the schema's `ON DELETE CASCADE`, so no
    `unmatch_plan` is needed first. Movements are never changed or deleted: balances, `change_count`, import
    provenance and import batches stay as they are, and a matched movement simply resolves no planned item anymore.

    Order of the checks: the input (revision, id), then in the transaction the revision (`data.conflict`), the
    planned item (exists: `data.invalid` on `planned_id`; a second deletion is refused), and for a planned transfer
    its pair (complete and consistent, otherwise `profile.damaged`, never repaired). Nothing is written on any error.
    """
    # 1. Check the input. Nothing is read or written yet.
    check_revision(expected_revision)
    check_id(planned_id, "planned_id")

    # 2. One transaction: storage.write checks the revision first, then the checks below and the deletes, then the
    # invariants and the revision step; any error rolls back the deletes and their cascaded matches together.
    def operation(db: sqlcipher3.Connection) -> None:
        named = db.execute("SELECT kind, transfer_id FROM planned WHERE id = ?", (planned_id,)).fetchone()
        if named is None:
            raise invalid("planned_id", "no planned item has this identifier.")
        kind, planned_transfer_id = named
        if kind == "transfer":
            (out_id, _), (in_id, _) = _read_planned_pair(db, planned_transfer_id)
            doomed = (out_id, in_id)
        else:
            doomed = (planned_id,)
        for side_id in doomed:
            # Between the two deletes the remaining side points to a missing peer: the reciprocal foreign key of
            # `planned` is deferred until COMMIT, when both are gone. rowcount counts only this row, not the cascaded
            # matches; anything but one row (for example a trigger skipping it) must not become a half deletion.
            if db.execute("DELETE FROM planned WHERE id = ?", (side_id,)).rowcount != 1:
                raise StorageError("internal", "The planned item could not be deleted; nothing was written.")

    return storage.write(connection, expected_revision, operation)


def confirm_plan(
    connection: sqlcipher3.Connection,
    expected_revision: int,
    *,
    planned_id: str,
    date: str,
    amount_minor: int,
    description: str,
) -> ledger.SavedMovement:
    """Confirm the ordinary planned item `planned_id` as happened; return the new movement's id and the new revision.

    The caller gives the final values (the interface pre-fills them from the planned item and lets the user change
    them): `date`, `amount_minor` WITH its sign (positive for a planned Income, negative for a planned Expense; the
    sign is never converted) and `description`. They may differ from the planned values: the confirmation itself is
    the explicit consent, so no `accept_differences` is asked. The movement gets the product and the kind of the
    planned item, its category (NULL if the item has none, also after the category was deleted), an empty note and
    no import provenance, deduction or transfer column. The planned item is never changed: it counts as happened
    because of the `plan_matches` row. An expired planned item can be confirmed (no clock is read).

    Order of the checks: the input (revision, id, date, amount, description, with the rules of a manual movement),
    then in the transaction the revision (`data.conflict`), the planned item (exists, not matched yet, not a planned
    transfer: `data.invalid` on `planned_id`), the sign (`data.invalid` on `amount_minor`). Nothing is written on
    any error; a second confirmation of the same item is refused as already matched.
    """
    # 1. Check the input with the rules of a manual movement (ledger). Nothing is read or written yet.
    check_revision(expected_revision)
    check_id(planned_id, "planned_id")
    stored_date = check_date(date)
    if not is_integer(amount_minor) or not 1 <= abs(amount_minor) <= AMOUNT_MAX_MINOR:
        raise invalid("amount_minor", "must be a whole number of minor units, not 0, from -10^13 to 10^13.")
    stored_description = ledger._check_description(description)
    movement_id = secrets.token_hex(16)
    now = storage._utc_timestamp()

    # 2. One transaction: storage.write checks the revision first; the planned item is read again here, then the
    # movement and the match are inserted, both already final (no UPDATE: the movement's change_count stays 0).
    def operation(db: sqlcipher3.Connection) -> None:
        planned = db.execute("SELECT product_id, kind, category_id FROM planned WHERE id = ?", (planned_id,)).fetchone()
        if planned is None:
            raise invalid("planned_id", "no planned item has this identifier.")
        if db.execute("SELECT 1 FROM plan_matches WHERE planned_id = ?", (planned_id,)).fetchone():
            raise invalid("planned_id", "is already matched to a movement.")
        product_id, kind, category_id = planned
        if kind == "transfer":
            raise invalid("planned_id", "is a planned transfer; only a planned Income or Expense can be confirmed"
                                        " here.")
        if (amount_minor > 0) != (kind == "income"):
            raise invalid("amount_minor", "must be positive for a planned Income and negative for a planned Expense.")
        db.execute("INSERT INTO transactions (id, product_id, date, kind, amount_minor, category_id, description, note,"
                   " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, '', ?, ?)",
                   (movement_id, product_id, stored_date, kind, amount_minor, category_id, stored_description, now,
                    now))
        db.execute("INSERT INTO plan_matches (planned_id, transaction_id, product_id, matched_at) VALUES (?, ?, ?, ?)",
                   (planned_id, movement_id, product_id, now))

    revision = storage.write(connection, expected_revision, operation)
    return ledger.SavedMovement(movement_id, revision)


def confirm_transfer_plan(
    connection: sqlcipher3.Connection,
    expected_revision: int,
    *,
    planned_id: str,
    date: str,
    amount_minor: int,
    description: str,
) -> ledger.SavedTransfer:
    """Confirm the planned transfer that `planned_id` (either side) belongs to; return the new transfer as
    `ledger.SavedTransfer(transfer_id, out_id, in_id, revision)`.

    As in `ledger.save_transfer`, the caller gives ONE date, ONE positive amount and ONE
    description for the effective transfer: the `out` side gets -amount, the `in` side +amount. The values may
    differ from the planned ones (the confirmation is the consent; no `accept_differences`), and the dates and
    descriptions of the two planned sides, which may differ, are not changed. The products and the direction come
    from the planned transfer: the planned `out` side's product sends, the planned `in` side's product receives,
    whichever side `planned_id` names. Both new sides get no category, no remembered category, an empty note, no
    deduction and no import provenance (`change_count` 0); each is matched to its planned side. Planned items are
    never changed. An expired planned transfer can be confirmed (no clock is read).

    Order of the checks: the input (revision, id, amount, date, description, with the rules of a manual transfer),
    then in the transaction the revision (`data.conflict`), the planned item (exists, is a planned transfer:
    `data.invalid` on `planned_id`), its pair (both sides found, opposite, on different products, otherwise
    `profile.damaged`: only a damaged profile can hold a broken pair), then the matches (the named side, then the
    other side, must not be matched: `data.invalid` on `planned_id`). Nothing is written on any error.
    """
    # 1. Check the input with the rules of a manual transfer (ledger). Nothing is read or written yet.
    check_revision(expected_revision)
    check_id(planned_id, "planned_id")
    amount = ledger._check_amount(amount_minor)  # positive, 1 to 10^13, never a bool or a float
    stored_date = check_date(date)
    stored_description = ledger._check_description(description)
    transfer_id, out_id, in_id = secrets.token_hex(16), secrets.token_hex(16), secrets.token_hex(16)
    now = storage._utc_timestamp()  # one timestamp for both sides and both matches

    # 2. One transaction: storage.write checks the revision first; the planned pair is read again here, then the two
    # sides and the two matches are inserted, all already final (no UPDATE, so change_count stays 0).
    def operation(db: sqlcipher3.Connection) -> None:
        named = db.execute("SELECT kind, transfer_id, transfer_leg FROM planned WHERE id = ?", (planned_id,)).fetchone()
        if named is None:
            raise invalid("planned_id", "no planned item has this identifier.")
        kind, planned_transfer_id, named_leg = named
        if kind != "transfer":
            raise invalid("planned_id", "is not a planned transfer; a planned Income or Expense is confirmed with"
                                        " confirm_plan.")
        planned_out, planned_in = _read_planned_pair(db, planned_transfer_id)
        named_side, other_side = (planned_out, planned_in) if named_leg == "out" else (planned_in, planned_out)
        for side_id, problem in ((named_side[0], "is already matched to a movement."),
                                 (other_side[0], "belongs to a planned transfer whose other side is already matched;"
                                                 " nothing was confirmed.")):
            if db.execute("SELECT 1 FROM plan_matches WHERE planned_id = ?", (side_id,)).fetchone():
                raise invalid("planned_id", problem)
        # The same two INSERTs as a manual transfer (shared ledger helper, no transaction of its own). The products
        # and the direction come from the planned pair; the note of a confirmed transfer is empty.
        ledger._insert_transfer_sides(db, transfer_id=transfer_id, out_id=out_id, out_product_id=planned_out[1],
                                      in_id=in_id, in_product_id=planned_in[1], amount=amount, date=stored_date,
                                      description=stored_description, note="", now=now)
        for movement_id, (side_id, product_id) in ((out_id, planned_out), (in_id, planned_in)):
            db.execute("INSERT INTO plan_matches (planned_id, transaction_id, product_id, matched_at)"
                       " VALUES (?, ?, ?, ?)", (side_id, movement_id, product_id, now))

    revision = storage.write(connection, expected_revision, operation)
    return ledger.SavedTransfer(transfer_id, out_id, in_id, revision)


def _read_planned_pair(db: sqlcipher3.Connection, planned_transfer_id: str) -> tuple[tuple[str, str], tuple[str, str]]:
    """((out id, out product), (in id, in product)) of a planned transfer, read by its `transfer_id` only (never
    rebuilt from similar dates or amounts). The schema (deferred foreign key, unique legs) and invariant I1 keep
    every committed pair whole, reciprocal, opposite and on two products; anything else is a damaged profile, which
    is refused rather than repaired."""
    rows = db.execute("SELECT id, product_id, transfer_leg, transfer_peer_leg, amount_minor, transfer_peer_amount_minor"
                      " FROM planned WHERE transfer_id = ? AND kind = 'transfer'", (planned_transfer_id,)).fetchall()
    by_leg = {row[2]: row for row in rows}
    out_row, in_row = by_leg.get("out"), by_leg.get("in")
    if (len(rows) != 2 or out_row is None or in_row is None or out_row[3] != "in" or in_row[3] != "out"
            or out_row[4] >= 0 or out_row[4] != -in_row[4] or out_row[5] != in_row[4] or in_row[5] != out_row[4]
            or out_row[1] == in_row[1]):
        raise StorageError("profile.damaged", "The planned transfer is not a complete, consistent pair; nothing was"
                           " written.")
    return (out_row[0], out_row[1]), (in_row[0], in_row[1])


def _check_plan_match(db: sqlcipher3.Connection, planned_id: str, *, product_id: str, signed_amount: int,
                      movement_date: str, accept_differences: bool, field: str, who: str) -> None:
    """The rules of a plan match, checked inside the caller's transaction, in this order: the planned item exists,
    it is not matched yet, it is on `product_id`, it has the sign of `signed_amount` (also what the composite foreign
    key and invariant I2 require); a different date or amount needs `accept_differences`. `field` names the planned
    id in `data.invalid`; `who` names the movement in `plan.match_differences` (e.g. "Row 2", "The movement").
    The messages repeat no amount, date or bank text."""
    found = db.execute("SELECT product_id, date, amount_minor FROM planned WHERE id = ?", (planned_id,)).fetchone()
    if found is None:
        raise invalid(field, "no planned item has this identifier.")
    planned_product, planned_date, planned_amount = found
    if db.execute("SELECT 1 FROM plan_matches WHERE planned_id = ?", (planned_id,)).fetchone():
        raise invalid(field, "is already matched to a movement.")
    if planned_product != product_id:
        raise invalid(field, "is planned on another product.")
    if (planned_amount > 0) != (signed_amount > 0):
        raise invalid(field, "has the opposite sign of the movement.")
    if (planned_date != movement_date or planned_amount != signed_amount) and not accept_differences:
        raise StorageError("plan.match_differences", f"{who} differs from its planned item in date or amount; it"
                           " needs accept_differences. Nothing was written.")


@dataclass(frozen=True)
class PlanCandidates:
    revision: int
    as_of_date: str
    planned: PlanView
    candidates: tuple[ledger.MovementView, ...]


def read_candidates(connection: sqlcipher3.Connection, *, planned_id: str,
                    today: calendar_date | None = None) -> PlanCandidates:
    """All manually compatible actual rows, in the existing movement order.

    Uses the rules of the manual match (`_check_plan_match`), with date and amount differences allowed for this
    read only. The match itself still requires an explicit `accept_differences`. No suggestion threshold, ranking,
    truncation or automatic choice is applied.
    """
    check_id(planned_id, "planned_id")
    as_of = ledger._check_today(today)
    if connection.in_transaction:
        raise StorageError("internal", "A transaction is already open on this connection.")
    connection.execute("BEGIN")
    try:
        snapshot = _read_plans(connection, as_of)
        item = next((p for p in snapshot.items if p.id == planned_id), None)
        if item is None:
            raise invalid("planned_id", "no planned item has this identifier.")
        _check_plan_match(connection, planned_id, product_id=item.product_id,
                          signed_amount=item.amount_minor, movement_date=item.date,
                          accept_differences=True, field="planned_id", who="The movement")
        rows = ledger._read_movements(connection, dict(period_start=None, period_end=None,
            product_id=item.product_id, kind=None, category_id=None, group_id=None)).movements
        candidates = []
        for row in rows:
            if row.matched_planned_id is not None:
                continue
            try:
                _check_plan_match(connection, planned_id, product_id=row.product_id,
                    signed_amount=row.amount_minor, movement_date=row.date,
                    accept_differences=True, field="planned_id", who="The movement")
            except StorageError as error:
                if error.code != "data.invalid":
                    raise
                # Existence/unmatched were proven above in this same snapshot;
                # this refusal is an incompatible product/sign, not a failed read.
                continue
            candidates.append(row)
        result = PlanCandidates(snapshot.revision, as_of, item, tuple(candidates))
    except BaseException as primary:
        storage._rollback_after_error(connection, primary)
        raise
    connection.execute("ROLLBACK")
    return result
