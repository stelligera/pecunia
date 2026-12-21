"""Movements of one open profile: `movements/save`, the creation and the non-structural editing parts of
`transfers/save`, `transfers/link` and `transfers/unlink`, plus the deletion previews and the balance readers.

The caller (the SessionManager, for the HTTP API) passes the session connection returned by
`profiles.open_profile`, which only works under the instance lock. Product groups, products, categories and rules
are written by `settings.py`.

- `save_movement`, the internal form of `movements/save`: creates a new Income/Expense movement or
  replaces the editable fields of an existing one.
- `save_transfer`, the creation of a manual transfer: two linked movements in two different products.
- `link_transfer`, the internal form of `transfers/link`: two existing movements become one transfer.
- `unlink_transfer`, the internal form of `transfers/unlink`: both sides become ordinary movements.
- `update_transfer`, editing a transfer without changing its structure: date, description and note per
  side, amount per pair.
- `change_transfer_product`: one side of a transfer moves to another product, same direction.
- `reverse_transfer`: the direction of a transfer is reversed under a new transfer id.
- `preview_delete_movements`: read-only preview of deleting movements.
- `confirm_delete_movements`: the deletion itself, refused if the revision or the day changed.
- `preview_delete_import_batch`: read-only preview of deleting a whole import batch, built on the
  movement preview.
- `confirm_delete_import_batch`: deleting a whole import batch, with the second confirmation for
  movements changed after the import and the same revision and day checks as `confirm_delete_movements`.
- `read_balances`: read-only real balance of every product on a given day, their sum and the global
  Income/Expense totals, with or without a closed period.
- `list_movements`: read-only list of the real movements with their transfer, plan and import links and the
  elementary filters period, product, kind and category, and group.
- `read_projected_balances`: read-only balance of every product at a horizon day, from the real movements
  only and with the pending planned items, and their sums.
- `read_last_imports`: read-only timestamp of the latest import batch still represented by the movements of
  each product.

    saved = save_movement(connection, revision, product_id=..., kind="expense", amount_minor=1250,
                          date="2026-11-23", description="Groceries")
    pair = save_transfer(connection, saved.revision, from_product_id=..., to_product_id=..., amount_minor=5000,
                         date="2026-11-24", description="Cash withdrawal")
    revision = pair.revision

How it stays safe:

- Every input is checked in Python first, without touching the database. Wrong types are refused, never converted.
- The write itself runs inside `storage.write`: BEGIN IMMEDIATE -> the revision must still be the
  one the caller read, otherwise `data.conflict` -> our statements -> invariants I1-I4 -> revision + 1 -> COMMIT.
  Any error rolls back everything, including a removed plan match.
- The schema CHECK constraints (signs, limits, dates, deduction) stay as a second safety net: the checks below make a
  wrong input fail with a clear `data.invalid` before SQL is reached.

Errors are `StorageError` with stable codes (`data.invalid`, `data.conflict`,
`movement.plan_match_conflict`, `transfer.same_product`, `transfer.incompatible`, `transfer.has_deduction`), plus
`profile.damaged` when an operation on an existing transfer finds a damaged pair. For `data.invalid` the message names the field; it
never repeats the value.

The checks shared with `settings.py` (revision, identifiers, dates, valid Unicode text, largest amount, error
helper) are in `_validation.py`.
"""

from __future__ import annotations

import secrets
import unicodedata
from dataclasses import dataclass
from datetime import UTC, date as calendar_date, datetime

import sqlcipher3

from pecunia import storage
from pecunia._validation import (
    AMOUNT_MAX_MINOR, check_date, check_id, check_revision, check_text, invalid, is_integer,
)
from pecunia.storage import StorageError

MOVEMENT_KINDS = ("income", "expense")  # transfers have their own operations
DESCRIPTION_MAX_LENGTH = 500  # characters after NFC and strip (also a schema CHECK)
NOTE_MAX_LENGTH = 2000  # characters after NFC (also a schema CHECK)


@dataclass(frozen=True)
class SavedMovement:
    """Result of `save_movement`: the movement identifier and the data revision after the commit."""

    id: str
    revision: int


def save_movement(
    connection: sqlcipher3.Connection,
    expected_revision: int,
    *,
    movement_id: str | None = None,
    product_id: str,
    kind: str,
    amount_minor: int,
    date: str,
    description: str,
    note: str = "",
    category_id: str | None = None,
    deduction_minor: int | None = None,
    drop_plan_match: bool = False,
) -> SavedMovement:
    """Create a movement (`movement_id=None`) or replace the editable fields of an existing one.

    `amount_minor` is the positive amount in minor units; `kind` gives the sign (Expense is stored negative).
    On an edit every editable field above is replaced by the value given here; the import origin
    (`import_batch_id`, `source_row`, `import_key`, `bank_category`) and `created_at` are kept, and the schema
    trigger raises `change_count`.

    A movement that resolves a planned item (`plan_matches`) may change product or sign only with
    `drop_plan_match=True`: then the match is removed in the same transaction and the planned item is pending again.
    Without it the edit fails with `movement.plan_match_conflict`. The flag never removes a match
    that the edit does not require to remove.
    """
    # 1. Check the input. Nothing is read or written yet.
    check_revision(expected_revision)
    if movement_id is not None:
        check_id(movement_id, "id")
    check_id(product_id, "product_id")
    if category_id is not None:
        check_id(category_id, "category_id")
    if not isinstance(kind, str) or kind not in MOVEMENT_KINDS:
        raise invalid("kind", "must be 'income' or 'expense'.")
    amount = _check_amount(amount_minor)
    stored_date = check_date(date)
    stored_description = _check_description(description)
    stored_note = _check_note(note)
    _check_deduction(deduction_minor, kind, amount)
    if not isinstance(drop_plan_match, bool):
        raise invalid("drop_plan_match", "must be true or false.")

    signed_amount = amount if kind == "income" else -amount
    saved_id = movement_id if movement_id is not None else secrets.token_hex(16)
    now = _utc_timestamp()
    fields = (product_id, stored_date, kind, signed_amount, category_id, stored_description, stored_note,
              deduction_minor)

    # 2. Write in one transaction; storage.write checks the revision, the invariants and commits.
    def operation(db: sqlcipher3.Connection) -> None:
        # References are checked here, inside the transaction, so they cannot disappear before the write.
        if db.execute("SELECT 1 FROM products WHERE id = ?", (product_id,)).fetchone() is None:
            raise invalid("product_id", "no product has this identifier.")
        if category_id is not None and db.execute(
            "SELECT 1 FROM categories WHERE id = ?", (category_id,)
        ).fetchone() is None:
            raise invalid("category_id", "no category has this identifier.")
        if movement_id is None:
            db.execute(
                "INSERT INTO transactions (id, product_id, date, kind, amount_minor, category_id, description, note,"
                " deduction_minor, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (saved_id, *fields, now, now),
            )
        else:
            _replace_movement(db, saved_id, product_id, kind, drop_plan_match, fields, now)

    revision = storage.write(connection, expected_revision, operation)
    return SavedMovement(saved_id, revision)


def _replace_movement(
    db: sqlcipher3.Connection,
    movement_id: str,
    product_id: str,
    kind: str,
    drop_plan_match: bool,
    fields: tuple,
    now: str,
) -> None:
    """The edit part of `save_movement`, run inside its transaction."""
    current = db.execute("SELECT product_id, kind FROM transactions WHERE id = ?", (movement_id,)).fetchone()
    if current is None:
        raise invalid("id", "no movement has this identifier.")
    current_product_id, current_kind = current
    if current_kind == "transfer":
        # Saving one side as Income/Expense would silently break the transfer pair.
        raise invalid("id", "the movement is one side of a transfer; use the transfer operations.")

    is_matched = db.execute("SELECT 1 FROM plan_matches WHERE transaction_id = ?", (movement_id,)).fetchone()
    match_must_go = current_product_id != product_id or current_kind != kind  # kind decides the sign
    if is_matched and match_must_go:
        if not drop_plan_match:
            raise StorageError(
                "movement.plan_match_conflict",
                "The movement resolves a planned item; changing its product or sign needs drop_plan_match.",
            )
        # Removed first: the match points to (movement id, product id) and would block the product change.
        db.execute("DELETE FROM plan_matches WHERE transaction_id = ?", (movement_id,))

    db.execute(
        "UPDATE transactions SET product_id = ?, date = ?, kind = ?, amount_minor = ?, category_id = ?,"
        " description = ?, note = ?, deduction_minor = ?, updated_at = ? WHERE id = ?",
        (*fields, now, movement_id),
    )


# transfers/save, creation only; editing, link and unlink come later


@dataclass(frozen=True)
class SavedTransfer:
    """Result of `save_transfer`: the pair identifier, its two movements and the data revision after the commit.

    `out_id` is the side on the source product (amount -X), `in_id` the side on the destination product (+X).
    """

    transfer_id: str
    out_id: str
    in_id: str
    revision: int


def save_transfer(
    connection: sqlcipher3.Connection,
    expected_revision: int,
    *,
    from_product_id: str,
    to_product_id: str,
    amount_minor: int,
    date: str,
    description: str,
    note: str = "",
) -> SavedTransfer:
    """Create a manual transfer of `amount_minor` from one product to another (creation only).

    `amount_minor` is the positive amount moved. One transaction writes two movements with the same new
    `transfer_id`: the `out` side on `from_product_id` with -X and the `in` side on `to_product_id` with +X. Both
    get the same date, description and note, no category (a manual transfer has no category to
    restore if it is unlinked later), no deduction and no import origin. The global total stays the same; the two
    product balances change.

    Each side is inserted already complete, so no UPDATE follows and `change_count` stays 0. The first side points
    to a side that does not exist yet: the schema's deferred foreign key allows this until COMMIT, where it proves
    that both sides exist with opposite amounts. Invariant I1 (checked by `storage.write`) refuses two sides on one
    product even if the check below were bypassed.
    """
    # 1. Check the input. Nothing is read or written yet.
    check_revision(expected_revision)
    check_id(from_product_id, "from_product_id")
    check_id(to_product_id, "to_product_id")
    if from_product_id == to_product_id:
        raise StorageError("transfer.same_product", "A transfer needs two different products; nothing was written.")
    amount = _check_amount(amount_minor)
    stored_date = check_date(date)
    stored_description = _check_description(description)
    stored_note = _check_note(note)

    transfer_id, out_id, in_id = secrets.token_hex(16), secrets.token_hex(16), secrets.token_hex(16)
    now = _utc_timestamp()  # one timestamp for both sides

    # 2. Write in one transaction; storage.write checks the revision, the invariants and commits.
    def operation(db: sqlcipher3.Connection) -> None:
        # Both products are checked inside the transaction, so they cannot disappear before the write.
        for field, product_id in (("from_product_id", from_product_id), ("to_product_id", to_product_id)):
            if db.execute("SELECT 1 FROM products WHERE id = ?", (product_id,)).fetchone() is None:
                raise invalid(field, "no product has this identifier.")
        _insert_transfer_sides(db, transfer_id=transfer_id, out_id=out_id, out_product_id=from_product_id,
                               in_id=in_id, in_product_id=to_product_id, amount=amount, date=stored_date,
                               description=stored_description, note=stored_note, now=now)

    revision = storage.write(connection, expected_revision, operation)
    return SavedTransfer(transfer_id, out_id, in_id, revision)


def _insert_transfer_sides(
    db: sqlcipher3.Connection,
    *,
    transfer_id: str,
    out_id: str,
    out_product_id: str,
    in_id: str,
    in_product_id: str,
    amount: int,
    date: str,
    description: str,
    note: str,
    now: str,
) -> None:
    """Insert the two sides of a NEW transfer, already final: `out` with -amount, `in` with +amount.

    Shared by `save_transfer` and `plans.confirm_transfer_plan`, so both create a transfer with the same columns.
    It runs inside the caller's `storage.write` and never opens, commits or rolls back a transaction itself: the
    caller's checks, these two INSERTs and the caller's other writes must stay ONE transaction (SQLite has no nested
    BEGIN). The caller has already checked every value and generated the ids and the timestamp.

    Both sides get no category, no remembered category, no deduction and no import origin; `change_count` stays 0
    because nothing is updated afterwards. The first side points to a side that does not exist yet: the schema's
    deferred foreign key allows this until COMMIT, where it proves that both sides exist with opposite amounts.
    """
    sides = (
        # (movement id, product, leg, signed amount, peer leg, peer amount)
        (out_id, out_product_id, "out", -amount, "in", amount),
        (in_id, in_product_id, "in", amount, "out", -amount),
    )
    for movement_id, product_id, leg, signed_amount, peer_leg, peer_amount in sides:
        db.execute(
            "INSERT INTO transactions (id, product_id, date, kind, amount_minor, transfer_id, transfer_leg,"
            " transfer_peer_leg, transfer_peer_amount_minor, description, note, created_at, updated_at)"
            " VALUES (?, ?, ?, 'transfer', ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (movement_id, product_id, date, signed_amount, transfer_id, leg, peer_leg, peer_amount,
             description, note, now, now),
        )


# transfers/link: two existing movements become the two sides of one transfer


def link_transfer(
    connection: sqlcipher3.Connection,
    expected_revision: int,
    *,
    a_id: str,
    b_id: str,
) -> SavedTransfer:
    """Link two existing Income/Expense movements as the two sides of one new transfer.

    The negative movement becomes the `out` side and the positive one the `in` side, whatever the argument order.
    No movement is created or deleted and both keep their id, product, amount, date, description, note,
    `created_at`, `bank_category` and import origin: unlike a created transfer, the two sides keep their own texts
    and may have different dates. Each row's category moves to `category_before_transfer_id` of the same row
    (NULL stays NULL) and `category_id` becomes NULL; `updated_at` gets one timestamp for the operation and the
    schema trigger raises `change_count` once per side.

    Refused before any write (checks run inside the transaction, on the rows as they are now):
    - `data.invalid`: malformed or unknown id, or the same id twice;
    - `transfer.incompatible`: a movement that is already a transfer side or resolves a planned item (the match
      is never removed), or amounts that are not exactly opposite;
    - `transfer.has_deduction`: a movement with a tax deduction: the user removes it
      first, with a separate edit;
    - `transfer.same_product`: both movements on one product.
    Order of the checks, when several apply: both ids exist, then each movement on its own (a_id, then b_id:
    transfer side, plan match, deduction), then the pair (product, amounts).
    """
    # 1. Check the input. Nothing is read or written yet.
    check_revision(expected_revision)
    check_id(a_id, "a_id")
    check_id(b_id, "b_id")
    if a_id == b_id:
        raise invalid("b_id", "must be a different movement from a_id.")

    transfer_id = secrets.token_hex(16)
    now = _utc_timestamp()  # one timestamp for both sides
    linked: dict[str, str] = {}  # out_id and in_id, known only after reading the rows

    # 2. Read, check and update both rows in one transaction; storage.write checks the revision, the invariants
    # and the deferred foreign key (each side points to the other) and commits.
    def operation(db: sqlcipher3.Connection) -> None:
        rows = {}
        for field, movement_id in (("a_id", a_id), ("b_id", b_id)):
            rows[field] = db.execute("SELECT product_id, kind, amount_minor, deduction_minor FROM transactions"
                                     " WHERE id = ?", (movement_id,)).fetchone()
            if rows[field] is None:
                raise invalid(field, "no movement has this identifier.")
        for field, movement_id in (("a_id", a_id), ("b_id", b_id)):
            _, kind, _, deduction = rows[field]
            _check_linkable_movement(db, movement_id, kind, deduction, f"The movement '{field}'")
        (a_product, _, a_amount, _), (b_product, _, b_amount, _) = rows["a_id"], rows["b_id"]
        _check_transfer_pair(a_product, a_amount, b_product, b_amount,
                             amounts_message="The two amounts are not exactly opposite; nothing was written.")

        out_id, in_id = (a_id, b_id) if a_amount < 0 else (b_id, a_id)
        amount = abs(a_amount)
        # One UPDATE per row, already in its final state. The SET expressions read the row as it was, so
        # category_before_transfer_id receives the category that category_id had before this statement.
        for movement_id, leg, peer_leg, peer_amount in ((out_id, "out", "in", amount), (in_id, "in", "out", -amount)):
            db.execute(
                "UPDATE transactions SET kind = 'transfer', category_before_transfer_id = category_id,"
                " category_id = NULL, transfer_id = ?, transfer_leg = ?, transfer_peer_leg = ?,"
                " transfer_peer_amount_minor = ?, updated_at = ? WHERE id = ?",
                (transfer_id, leg, peer_leg, peer_amount, now, movement_id),
            )
        linked.update(out_id=out_id, in_id=in_id)

    revision = storage.write(connection, expected_revision, operation)
    return SavedTransfer(transfer_id, linked["out_id"], linked["in_id"], revision)


# The two rule checks below are the ONLY copy of the link rules: used by link_transfer (two existing movements) and
# by import_commit (an imported row linked to one existing movement). They read, never write, and open no
# transaction: the caller runs them inside its own storage.write, after its own checks (ids, existence), in this
# order: each existing movement on its own first, then the pair.


def _check_linkable_movement(db: sqlcipher3.Connection, movement_id: str, kind: str, deduction_minor: int | None,
                             who: str) -> None:
    """One EXISTING movement may become a transfer side only if it is an Income/Expense (not already a side), it
    resolves no planned item (the match is never removed silently) and it has no tax deduction (the user
    removes it first). `who` names the movement in the message, e.g. "The movement 'a_id'"."""
    if kind == "transfer":
        raise StorageError("transfer.incompatible", f"{who} is already one side of a transfer; nothing was written.")
    if db.execute("SELECT 1 FROM plan_matches WHERE transaction_id = ?", (movement_id,)).fetchone():
        raise StorageError("transfer.incompatible", f"{who} resolves a planned item; nothing was written.")
    if deduction_minor is not None:
        raise StorageError("transfer.has_deduction", f"{who} has a tax deduction; remove it with a separate edit"
                           " first. Nothing was written.")


def _check_transfer_pair(first_product: str, first_amount: int, second_product: str, second_amount: int, *,
                         amounts_message: str) -> None:
    """The two sides together: two different products, and amounts exactly opposite in minor units (no tolerance;
    amounts are never 0 by the schema CHECK, so equal signs are refused too). `amounts_message` keeps the wording
    each caller already had for that refusal."""
    if first_product == second_product:
        raise StorageError("transfer.same_product", "A transfer needs two different products; nothing was written.")
    if first_amount != -second_amount:
        raise StorageError("transfer.incompatible", amounts_message)


# transfers/unlink: both sides of one transfer become ordinary movements again


def unlink_transfer(
    connection: sqlcipher3.Connection,
    expected_revision: int,
    *,
    transfer_id: str,
) -> int:
    """Unlink both sides of an existing transfer in one transaction and return the new data revision.

    The `out` side (negative) becomes an Expense and the `in` side (positive) an Income. No movement is created or
    deleted and both keep their id, product, amount, date, description, note, `created_at`, `bank_category` and
    import origin, so product balances do not change. Each row gets back its own `category_before_transfer_id` as
    `category_id`: if that category was deleted meanwhile, the schema's ON DELETE SET NULL already emptied the
    memory and the side stays "To classify" (a created transfer has no memory either). The memory and every
    transfer column become NULL, `updated_at` gets one timestamp and the schema trigger raises `change_count` once
    per side. A transfer side never has a deduction (schema CHECK), so none is restored or created.

    Only the revision is returned: after the call there is no pair any more to describe.

    Errors: `data.invalid` for a malformed `expected_revision`, a malformed `transfer_id` or one that no transfer
    has (also after a successful unlink); `data.conflict` for a stale revision; `profile.damaged` if
    the id finds a pair that is not complete and consistent (both sides, opposite amounts, reciprocal peer
    columns, two products), which a valid database cannot hold (the deferred foreign key and invariant I1 are
    checked at every COMMIT): the rows are then left as they are, never repaired.
    """
    # 1. Check the input. Nothing is read or written yet.
    check_revision(expected_revision)
    check_id(transfer_id, "transfer_id")
    now = _utc_timestamp()  # one timestamp for both sides

    # 2. Read, check and update both sides in one transaction; storage.write checks the revision and the invariants
    # and commits. Between the two UPDATEs the side not yet unlinked points to a peer that is no longer a transfer
    # side: the deferred foreign key accepts this until COMMIT, when no transfer side is left.
    def operation(db: sqlcipher3.Connection) -> None:
        sides = {row[1]: row for row in db.execute(
            "SELECT id, transfer_leg, kind, product_id, amount_minor, transfer_peer_leg, transfer_peer_amount_minor,"
            " category_id FROM transactions WHERE transfer_id = ?", (transfer_id,))}
        if not sides:
            raise invalid("transfer_id", "no transfer has this identifier.")
        # Same check as update_transfer: unlinking a damaged pair (possible only if the file was changed outside
        # Pecunia) would turn it into two ordinary movements and silently erase the evidence of the damage.
        if set(sides) != {"out", "in"} or not _is_consistent_pair(sides["out"], sides["in"]):
            raise StorageError("profile.damaged", "The transfer is not a complete, consistent pair; nothing was"
                               " written.")
        # One UPDATE per side, already in its final state. The SET expressions read the row as it was, so
        # category_id receives the category remembered before this statement empties the memory.
        for leg, kind in (("out", "expense"), ("in", "income")):  # the schema ties out to < 0 and in to > 0
            db.execute(
                "UPDATE transactions SET kind = ?, category_id = category_before_transfer_id,"
                " category_before_transfer_id = NULL, transfer_id = NULL, transfer_leg = NULL,"
                " transfer_peer_leg = NULL, transfer_peer_amount_minor = NULL, updated_at = ? WHERE id = ?",
                (kind, now, sides[leg][0]),
            )

    return storage.write(connection, expected_revision, operation)


# transfers/save, editing without changing the structure: texts and date per side, amount per pair

_UNSET = object()  # private marker for an argument left out; None is a value (and is refused)


def update_transfer(
    connection: sqlcipher3.Connection,
    expected_revision: int,
    *,
    transfer_id: str,
    out_date: str = _UNSET,
    out_description: str = _UNSET,
    out_note: str = _UNSET,
    in_date: str = _UNSET,
    in_description: str = _UNSET,
    in_note: str = _UNSET,
    amount_minor: int = _UNSET,
    leg: str = _UNSET,
    new_product_id: str = _UNSET,
) -> int:
    """Change an existing transfer without changing its structure; return the new data revision.

    Date, description and note can be changed for each side on its own; the sides never copy each other.
    `amount_minor` is the positive amount of the pair: both sides get it (-X on `out`, +X on `in`) with their
    `transfer_peer_amount_minor`, in the same transaction. An argument left out keeps the stored value; an argument
    given is checked like the same field of a movement and written, even if it equals the stored value. At least
    one argument is required. The transfer id, the two movement ids, the products, the direction, the categories,
    the import origin and any plan match stay as they are. Optional `leg` and `new_product_id` together move
    one side in this same transaction, subject to the existing product/match rules. Direction changes stay separate.

    A side is written only if one of its fields is given (an amount concerns both), with one UPDATE that also sets
    `updated_at` (one timestamp for the operation); the schema trigger raises its `change_count` by 1.

    Errors: `data.invalid` naming the field (also for `transfer_id` when no transfer has it, and for an empty
    request, field `transfer`); `data.conflict` for a stale revision; `profile.damaged` if the pair found is not a
    complete, consistent transfer, which a valid database cannot hold: it is never repaired by the update.
    """
    # 1. Check the input. Nothing is read or written yet.
    check_revision(expected_revision)
    check_id(transfer_id, "transfer_id")
    given = {"out_date": out_date, "out_description": out_description, "out_note": out_note, "in_date": in_date,
             "in_description": in_description, "in_note": in_note, "amount_minor": amount_minor,
             "leg": leg, "new_product_id": new_product_id}
    if (leg is _UNSET) != (new_product_id is _UNSET):
        raise invalid("new_product_id", "requires both leg and new_product_id.")
    if leg is not _UNSET:
        if not isinstance(leg, str) or leg not in TRANSFER_LEGS:
            raise invalid("leg", "must be 'out' or 'in'.")
        check_id(new_product_id, "new_product_id")
    if all(value is _UNSET for value in given.values()):
        raise invalid("transfer", "give at least one change: " + ", ".join(given) + ".")
    # Column -> new value for each side. The column names are fixed here, never taken from the input.
    columns: dict[str, dict[str, object]] = {"out": {}, "in": {}}
    for side in ("out", "in"):
        if given[f"{side}_date"] is not _UNSET:
            columns[side]["date"] = check_date(given[f"{side}_date"], f"{side}_date")
        if given[f"{side}_description"] is not _UNSET:
            columns[side]["description"] = _check_description(given[f"{side}_description"], f"{side}_description")
        if given[f"{side}_note"] is not _UNSET:
            columns[side]["note"] = _check_note(given[f"{side}_note"], f"{side}_note")
    if amount_minor is not _UNSET:
        amount = _check_amount(amount_minor)
        columns["out"].update(amount_minor=-amount, transfer_peer_amount_minor=amount)
        columns["in"].update(amount_minor=amount, transfer_peer_amount_minor=-amount)
    now = _utc_timestamp()  # one timestamp for the rows written

    # 2. Read, check and update the pair in one transaction; storage.write checks the revision, the invariants
    # and the deferred foreign key (both amounts change before COMMIT) and commits.
    def operation(db: sqlcipher3.Connection) -> None:
        sides = {row[1]: row for row in db.execute(
            "SELECT id, transfer_leg, kind, product_id, amount_minor, transfer_peer_leg, transfer_peer_amount_minor,"
            " category_id FROM transactions WHERE transfer_id = ?", (transfer_id,))}
        if not sides:
            raise invalid("transfer_id", "no transfer has this identifier.")
        # The schema already guarantees most of this; checking it here means that a damaged pair (possible only
        # if the file was changed outside Pecunia) is reported and never "repaired" by writing a new amount.
        if set(sides) != {"out", "in"} or not _is_consistent_pair(sides["out"], sides["in"]):
            raise StorageError("profile.damaged", "The transfer is not a complete, consistent pair; nothing was"
                               " written.")
        # Decide the final product before either side is written. An unchanged
        # product is allowed even when matched; no match is removed implicitly.
        changes = {side: dict(values) for side, values in columns.items()}
        if leg is not _UNSET:
            if db.execute("SELECT 1 FROM products WHERE id = ?", (new_product_id,)).fetchone() is None:
                raise invalid("new_product_id", "no product has this identifier.")
            other = "in" if leg == "out" else "out"
            if new_product_id == sides[other][3]:
                raise StorageError("transfer.same_product", "A transfer needs two different products; nothing was written.")
            if new_product_id != sides[leg][3] and db.execute(
                "SELECT 1 FROM plan_matches WHERE transaction_id = ?", (sides[leg][0],)
            ).fetchone():
                raise StorageError("movement.plan_match_conflict", "The matched side must stay on its product.")
            changes[leg]["product_id"] = new_product_id
        for side in ("out", "in"):
            if changes[side]:
                assignments = ", ".join(f"{column} = ?" for column in changes[side])
                db.execute(f"UPDATE transactions SET {assignments}, updated_at = ? WHERE id = ?",
                           (*changes[side].values(), now, sides[side][0]))

    return storage.write(connection, expected_revision, operation)


# transfers/save, moving one side to another product: same direction, same ids, same amounts

TRANSFER_LEGS = ("out", "in")


def change_transfer_product(
    connection: sqlcipher3.Connection,
    expected_revision: int,
    *,
    transfer_id: str,
    leg: str,
    new_product_id: str,
) -> int:
    """Move one side (`leg`: "out" or "in") of an existing transfer to `new_product_id`; return the new revision.

    Only that row changes: `product_id`, `updated_at`, and `change_count` +1 by the schema trigger. The direction,
    the transfer id, both movement ids, the amounts, dates, texts, categories and import origin stay as they are,
    and the other side is not written. The two sides must stay on different products (`transfer.same_product`).
    Giving the side its current product is still a write, like an equal value in `update_transfer`.

    A side matched to a planned item cannot change product: the match must stay on the movement's product
    (plan_matches points to (movement id, product id)). It is refused with
    `movement.plan_match_conflict` and the match is never removed. A match on the other side is not affected.

    Errors: `data.invalid` naming the field (`expected_revision`, `transfer_id` also when no transfer has it, `leg`,
    `new_product_id` also when no product has it); `data.conflict`; `transfer.same_product`;
    `movement.plan_match_conflict`; `profile.damaged` for a pair that is not complete and consistent (never
    repaired). Reversing the direction (a new transfer id) is a different operation: `reverse_transfer`.
    """
    # 1. Check the input. Nothing is read or written yet.
    check_revision(expected_revision)
    check_id(transfer_id, "transfer_id")
    if not isinstance(leg, str) or leg not in TRANSFER_LEGS:
        raise invalid("leg", "must be 'out' or 'in'.")
    check_id(new_product_id, "new_product_id")
    other_leg = "in" if leg == "out" else "out"
    now = _utc_timestamp()

    # 2. Read, check and update the side in one transaction; storage.write checks the revision and the invariants
    # (I1: the two sides on different products) and commits.
    def operation(db: sqlcipher3.Connection) -> None:
        sides = {row[1]: row for row in db.execute(
            "SELECT id, transfer_leg, kind, product_id, amount_minor, transfer_peer_leg, transfer_peer_amount_minor,"
            " category_id FROM transactions WHERE transfer_id = ?", (transfer_id,))}
        if not sides:
            raise invalid("transfer_id", "no transfer has this identifier.")
        if set(sides) != {"out", "in"} or not _is_consistent_pair(sides["out"], sides["in"]):
            raise StorageError("profile.damaged", "The transfer is not a complete, consistent pair; nothing was"
                               " written.")
        if db.execute("SELECT 1 FROM products WHERE id = ?", (new_product_id,)).fetchone() is None:
            raise invalid("new_product_id", "no product has this identifier.")
        if new_product_id == sides[other_leg][3]:
            raise StorageError("transfer.same_product", "A transfer needs two different products; nothing was written.")
        movement_id, current_product = sides[leg][0], sides[leg][3]
        if new_product_id != current_product and db.execute(
            "SELECT 1 FROM plan_matches WHERE transaction_id = ?", (movement_id,)
        ).fetchone():
            raise StorageError("movement.plan_match_conflict", "The side resolves a planned item, which must stay on"
                               " its product; nothing was written.")
        db.execute("UPDATE transactions SET product_id = ?, updated_at = ? WHERE id = ?",
                   (new_product_id, now, movement_id))

    return storage.write(connection, expected_revision, operation)


# transfers/save, reversing the direction: same rows and products, new transfer id


def reverse_transfer(
    connection: sqlcipher3.Connection,
    expected_revision: int,
    *,
    transfer_id: str,
) -> SavedTransfer:
    """Reverse the direction of an existing transfer; return its new identity (new `transfer_id`, sides swapped).

    The old `out` row becomes the `in` side (+X) and the old `in` row the `out` side (-X), each with the matching
    peer columns. Both rows keep their id and product; the amount keeps its size. The pair gets a new transfer id
    (swapping the legs under the old id would collide with UNIQUE (transfer_id, transfer_leg), which
    SQLite checks at each row); the old id no longer names anything. Dates, texts, categories, category memories,
    import origin and `created_at` stay; `updated_at` gets one timestamp and the schema trigger raises
    `change_count` once per side. The balance of the old source product grows by 2X, the other falls by 2X; the
    global total does not change.

    The result reuses `SavedTransfer`: `out_id` is the movement that was `in`, `in_id` the one that was `out`.

    Errors: `data.invalid` (malformed `expected_revision`; malformed `transfer_id` or one that names no transfer,
    also the old id after a reversal); `data.conflict`; `movement.plan_match_conflict` if either side resolves a
    planned item (a match keeps the sign of its planned item, so it would break; it is never
    removed); `profile.damaged` for a pair that is not complete and consistent (never repaired).
    """
    # 1. Check the input. Nothing is read or written yet.
    check_revision(expected_revision)
    check_id(transfer_id, "transfer_id")
    new_transfer_id = secrets.token_hex(16)
    while new_transfer_id == transfer_id:  # practically never; the new id must differ from the old one
        new_transfer_id = secrets.token_hex(16)
    now = _utc_timestamp()  # one timestamp for both sides
    reversed_sides: dict[str, str] = {}  # out_id and in_id after the reversal, known only after reading the rows

    # 2. Read, check and update both rows in one transaction; storage.write checks the revision, the invariants and
    # the deferred foreign key (after the first UPDATE each row points to a peer that does not exist yet) and commits.
    def operation(db: sqlcipher3.Connection) -> None:
        sides = {row[1]: row for row in db.execute(
            "SELECT id, transfer_leg, kind, product_id, amount_minor, transfer_peer_leg, transfer_peer_amount_minor,"
            " category_id FROM transactions WHERE transfer_id = ?", (transfer_id,))}
        if not sides:
            raise invalid("transfer_id", "no transfer has this identifier.")
        if set(sides) != {"out", "in"} or not _is_consistent_pair(sides["out"], sides["in"]):
            raise StorageError("profile.damaged", "The transfer is not a complete, consistent pair; nothing was"
                               " written.")
        old_out_id, old_in_id = sides["out"][0], sides["in"][0]
        for leg, movement_id in (("out", old_out_id), ("in", old_in_id)):
            if db.execute("SELECT 1 FROM plan_matches WHERE transaction_id = ?", (movement_id,)).fetchone():
                raise StorageError("movement.plan_match_conflict", f"The {leg} side resolves a planned item; a"
                                   " reversal would change its sign. Nothing was written.")
        amount = sides["in"][4]  # X > 0 (the pair is consistent)
        # One UPDATE per row, already in its final state under the new transfer id.
        for movement_id, leg, signed_amount, peer_leg, peer_amount in (
            (old_out_id, "in", amount, "out", -amount),
            (old_in_id, "out", -amount, "in", amount),
        ):
            db.execute(
                "UPDATE transactions SET transfer_id = ?, transfer_leg = ?, amount_minor = ?, transfer_peer_leg = ?,"
                " transfer_peer_amount_minor = ?, updated_at = ? WHERE id = ?",
                (new_transfer_id, leg, signed_amount, peer_leg, peer_amount, now, movement_id),
            )
        reversed_sides.update(out_id=old_in_id, in_id=old_out_id)

    revision = storage.write(connection, expected_revision, operation)
    return SavedTransfer(new_transfer_id, reversed_sides["out_id"], reversed_sides["in_id"], revision)


def _is_consistent_pair(out_row: tuple, in_row: tuple) -> bool:
    """Both rows (id, leg, kind, product, amount, peer leg, peer amount, category) form one valid transfer."""
    out_id, _, out_kind, out_product, out_amount, out_peer_leg, out_peer_amount, out_category = out_row
    in_id, _, in_kind, in_product, in_amount, in_peer_leg, in_peer_amount, in_category = in_row
    return (out_kind == in_kind == "transfer" and out_id != in_id and out_product != in_product
            and out_amount < 0 and in_amount == -out_amount
            and (out_peer_leg, out_peer_amount) == ("in", in_amount)
            and (in_peer_leg, in_peer_amount) == ("out", out_amount)
            and out_category is None and in_category is None)


# movements/delete/preview: read only, nothing is deleted

JSON_SAFE_INTEGER_MAX = 2**53 - 1  # largest aggregate a JSON number keeps exactly in the browser


@dataclass(frozen=True)
class MovementToDelete:
    """A selected movement, as the confirmation would delete it. `transfer_id` is None for Income/Expense."""

    id: str
    product_id: str
    kind: str
    amount_minor: int
    date: str
    description: str
    transfer_id: str | None


@dataclass(frozen=True)
class SurvivingCounterpart:
    """The unselected side of a transfer: it would stay, with its id, product, amount, date and texts, and become
    `becomes` ("income" if positive, "expense" if negative) with `category_id` = its remembered category (None if
    it has none or the category was deleted: "To classify")."""

    id: str
    product_id: str
    amount_minor: int
    date: str
    becomes: str
    category_id: str | None


@dataclass(frozen=True)
class AffectedPlan:
    """A planned item matched to a selected movement: the match would go and the item would be `status`
    ("expired" if its date is before `as_of_date`, otherwise "pending")."""

    id: str
    movement_id: str
    date: str
    status: str


@dataclass(frozen=True)
class DeletePreview:
    """What deleting the selected movements would do, read in one snapshot (nothing is written).

    - `revision`: the data revision of that snapshot; the confirmation needs it as expected_revision.
    - `as_of_date`: the local calendar day used for the current balance and for the plan states.
    - `movements_to_delete`, `surviving_counterparts`, `affected_plans`: ordered by date, then id.
    - `balance_deltas_minor`: (product id, change of its current balance) for every product of a selected
      movement, ordered by product id; 0 when no selected movement counts in that balance today.
    - `income_total_delta_minor`, `expense_total_delta_minor`: change of the global totals (no date filter);
      totals are non-negative sums, delta = after - before.
    """

    revision: int
    as_of_date: str
    movements_to_delete: tuple[MovementToDelete, ...]
    surviving_counterparts: tuple[SurvivingCounterpart, ...]
    affected_plans: tuple[AffectedPlan, ...]
    balance_deltas_minor: tuple[tuple[str, int], ...]
    income_total_delta_minor: int
    expense_total_delta_minor: int


def preview_delete_movements(
    connection: sqlcipher3.Connection,
    ids: list[str] | tuple[str, ...],
    *,
    today: calendar_date | None = None,
) -> DeletePreview:
    """Describe the consequences of deleting the movements `ids`, without writing anything.

    - An Income/Expense would be deleted. Both sides of a transfer selected: both would be deleted. One side only:
      that side would be deleted and the other would stay as an Income/Expense (`surviving_counterparts`).
    - A plan match of a selected movement would be removed; the planned item stays (`affected_plans`). A match of
      a surviving side is not affected: that side keeps its product and sign.
    - Current balance: a movement counts if `date <= today` and, when the product has an
      opening balance on day D, `date >= D`. Deleting it changes the balance by minus its amount. Global totals
      have no date filter: deleted Income/Expense leave them, a surviving side joins them.

    `today` is the local calendar day, read once (default `date.today()`); tests pass it explicitly. All reads
    run in one read transaction (BEGIN ... ROLLBACK): one consistent snapshot, nothing written, and no
    transaction left open even after an error. `revision` is the only freshness proof; there is no token.

    Errors: `data.invalid` (`ids` not a non-empty list or tuple; `ids[i]` malformed, repeated or unknown; `today`
    not a date); `profile.damaged` if a selected transfer side belongs to a pair that is not complete and
    consistent (nothing is described, nothing is repaired); `amount.aggregate_limit` if a delta would exceed
    2^53 - 1 in absolute value.
    """
    # 1. Check the input. Nothing is read yet.
    selection = _check_selection(ids)
    as_of = _check_today(today)  # read once: the balance and the plan states use the same day

    # 2. Read everything in one snapshot. A read transaction holds SQLite's shared lock until ROLLBACK.
    if connection.in_transaction:
        raise StorageError("internal", "A transaction is already open on this connection.")
    connection.execute("BEGIN")
    try:
        return _read_delete_preview(connection, selection, as_of)
    finally:
        if connection.in_transaction:
            connection.execute("ROLLBACK")  # nothing was written: this only ends the snapshot


def _check_selection(ids: object) -> list[str]:
    """The movement selection of the deletion preview and confirmation: a non-empty list or tuple of distinct,
    well-formed ids (`ids[i]` names the first bad one)."""
    if not isinstance(ids, (list, tuple)) or not ids:
        raise invalid("ids", "must be a non-empty list of movement identifiers.")
    seen: set[str] = set()
    for index, movement_id in enumerate(ids):
        check_id(movement_id, f"ids[{index}]")
        if movement_id in seen:
            raise invalid(f"ids[{index}]", "appears twice in the selection.")
        seen.add(movement_id)
    return list(ids)


def _check_today(today: object) -> str:
    """The local calendar day as YYYY-MM-DD: `today` if given (tests), else `date.today()`, read here once."""
    if today is None:
        today = calendar_date.today()
    if not isinstance(today, calendar_date) or isinstance(today, datetime):  # a datetime is also a date
        raise invalid("today", "must be a calendar date.")
    return today.isoformat()  # stored dates are YYYY-MM-DD, so text comparison is date comparison


def _read_delete_preview(db: sqlcipher3.Connection, ids: list[str], as_of: str) -> DeletePreview:
    """The reads and the arithmetic of `preview_delete_movements`, inside its read transaction."""
    revision = storage.read_revision(db)
    selected = {}
    for index, movement_id in enumerate(ids):
        row = db.execute("SELECT id, product_id, kind, amount_minor, date, description, transfer_id"
                         " FROM transactions WHERE id = ?", (movement_id,)).fetchone()
        if row is None:
            raise invalid(f"ids[{index}]", "no movement has this identifier.")
        selected[movement_id] = MovementToDelete(*row)

    income_delta = expense_delta = 0
    survivors = []
    for movement in selected.values():  # deleted Income/Expense leave the totals
        if movement.kind == "income":
            income_delta -= movement.amount_minor
        elif movement.kind == "expense":
            expense_delta += movement.amount_minor  # amount < 0: the expense total falls by its size
    for transfer_id in sorted({m.transfer_id for m in selected.values() if m.transfer_id is not None}):
        rows = db.execute(
            "SELECT id, transfer_leg, kind, product_id, amount_minor, transfer_peer_leg, transfer_peer_amount_minor,"
            " category_id, category_before_transfer_id, date FROM transactions WHERE transfer_id = ?", (transfer_id,)
        ).fetchall()
        sides = {row[1]: row for row in rows}
        if len(rows) != 2 or set(sides) != {"out", "in"} or not _is_consistent_pair(sides["out"][:8],
                                                                                   sides["in"][:8]):
            raise StorageError("profile.damaged", "A selected transfer is not a complete, consistent pair; nothing"
                               " was described.")
        for side_id, _, _, product_id, amount, _, _, _, remembered, side_date in rows:
            if side_id in selected:
                continue
            becomes = "income" if amount > 0 else "expense"  # the surviving side joins the totals
            survivors.append(SurvivingCounterpart(side_id, product_id, amount, side_date, becomes, remembered))
            if becomes == "income":
                income_delta += amount
            else:
                expense_delta -= amount

    balance_deltas: dict[str, int] = {}
    for movement in selected.values():  # only movements that count in today's balance change it (see read_balances)
        (opening_date,) = db.execute("SELECT opening_date FROM products WHERE id = ?",
                                     (movement.product_id,)).fetchone()
        counts = movement.date <= as_of and (opening_date is None or movement.date >= opening_date)
        balance_deltas[movement.product_id] = (balance_deltas.get(movement.product_id, 0)
                                               - (movement.amount_minor if counts else 0))

    plans = []
    for movement_id in selected:
        for planned_id, planned_date in db.execute(
            "SELECT p.id, p.date FROM plan_matches m JOIN planned p ON p.id = m.planned_id"
            " WHERE m.transaction_id = ?", (movement_id,)
        ):
            plans.append(AffectedPlan(planned_id, movement_id, planned_date,
                                      "expired" if planned_date < as_of else "pending"))

    for value in (income_delta, expense_delta, *balance_deltas.values()):
        if abs(value) > JSON_SAFE_INTEGER_MAX:
            raise StorageError("amount.aggregate_limit", "A total of the preview is too large to be shown exactly;"
                               " select fewer movements.")
    def by_date(item: MovementToDelete | SurvivingCounterpart | AffectedPlan) -> tuple[str, str]:
        return item.date, item.id  # one stable ordering for the three lists

    return DeletePreview(
        revision=revision,
        as_of_date=as_of,
        movements_to_delete=tuple(sorted(selected.values(), key=by_date)),
        surviving_counterparts=tuple(sorted(survivors, key=by_date)),
        affected_plans=tuple(sorted(plans, key=by_date)),
        balance_deltas_minor=tuple(sorted(balance_deltas.items())),
        income_total_delta_minor=income_delta,
        expense_total_delta_minor=expense_delta,
    )


# imports/delete/preview: the deletion preview of a whole import batch, read only


@dataclass(frozen=True)
class ModifiedMovement:
    """A movement of the batch changed after the import (`change_count > 0` on the row itself)."""

    id: str
    date: str
    description: str
    source_row: int
    change_count: int


@dataclass(frozen=True)
class ImportDeletePreview:
    """What deleting an import batch would do. The accounting effects are exactly `preview_delete_movements` on
    the batch's current movements (`effects`, with `revision` and `as_of_date` of the same snapshot); the batch adds its
    metadata and the movements changed after the import. `needs_second_confirmation` is `bool(modified_movements)`:
    it is information for the confirmation, not a permission."""

    batch_id: str
    file_name: str
    sheet_name: str | None
    imported_at: str
    effects: DeletePreview
    modified_movements: tuple[ModifiedMovement, ...]
    needs_second_confirmation: bool


def preview_delete_import_batch(
    connection: sqlcipher3.Connection,
    *,
    batch_id: str,
    today: calendar_date | None = None,
) -> ImportDeletePreview:
    """Describe the deletion of the import batch `batch_id`, without writing anything.

    The batch's movements are exactly `transactions.import_batch_id = batch_id`: never by file name, hash, sheet
    or similar rows, so two imports of the same file stay separate. A movement moved to another product stays in its
    batch. The effects (surviving counterparts outside the batch, plan matches, balance and total deltas) come
    from the movement-deletion reader on those ids, in the same read transaction (BEGIN ... ROLLBACK, only
    SELECT): nothing is computed twice. The current number of movements is `len(effects.movements_to_delete)`, not the historical
    `created_count` of the batch. `today` is for tests, as in `preview_delete_movements`.

    Errors: `data.invalid` (`batch_id` malformed, `today` not a date); `import.batch_not_found` (no such batch);
    `import.unsafe` (the batch exists but has no movement left: it is not in the imports list, so it
    is an unforeseen state); and the errors of `preview_delete_movements`, `profile.damaged` and
    `amount.aggregate_limit`.
    """
    # 1. Check the input. Nothing is read yet.
    check_id(batch_id, "batch_id")
    as_of = _check_today(today)  # read once: the balance and the plan states use the same day

    # 2. Read everything in one snapshot, like preview_delete_movements.
    if connection.in_transaction:
        raise StorageError("internal", "A transaction is already open on this connection.")
    connection.execute("BEGIN")
    try:
        return _read_import_batch_preview(connection, batch_id, as_of)
    finally:
        if connection.in_transaction:
            connection.execute("ROLLBACK")  # nothing was written: this only ends the snapshot


def _read_import_batch_preview(db: sqlcipher3.Connection, batch_id: str, as_of: str) -> ImportDeletePreview:
    """The reads of `preview_delete_import_batch`, inside a transaction opened by the caller (the read transaction
    of the preview, or the write transaction of `confirm_delete_import_batch`)."""
    batch = db.execute("SELECT file_name, sheet_name, created_at FROM import_batches WHERE id = ?",
                       (batch_id,)).fetchone()
    if batch is None:
        raise StorageError("import.batch_not_found", "No import batch has this identifier.")
    rows = db.execute("SELECT id, date, description, source_row, change_count FROM transactions"
                      " WHERE import_batch_id = ? ORDER BY date, id", (batch_id,)).fetchall()
    if not rows:
        raise StorageError("import.unsafe", "The import batch has no movements left; nothing was described.")
    effects = _read_delete_preview(db, [row[0] for row in rows], as_of)
    modified = tuple(ModifiedMovement(*row) for row in rows if row[4] > 0)
    return ImportDeletePreview(batch_id, *batch, effects, modified, bool(modified))


# movements/delete/confirm: the deletion itself, one transaction, consequences recomputed inside it


def confirm_delete_movements(
    connection: sqlcipher3.Connection,
    expected_revision: int,
    *,
    ids: list[str] | tuple[str, ...],
    as_of_date: str,
    today: calendar_date | None = None,
) -> int:
    """Delete the movements `ids` as shown by `preview_delete_movements`; return the new data revision.

    The caller passes back the preview's `revision` (as `expected_revision`) and `as_of_date`. In one
    `storage.write` transaction, before any write:
    1. `storage.write` refuses a stale revision (`data.conflict`);
    2. the local calendar day is read once: if it is not `as_of_date`, the preview
       belongs to another day and the request is refused with `data.conflict`, even with the same revision;
    3. the consequences are recomputed from the current rows with the preview's own reader, on the same day:
       unknown ids, damaged pairs (`profile.damaged`) and too large totals (`amount.aggregate_limit`) refuse the
       whole request. Nothing sent by the caller about the consequences is trusted.
    Then: each surviving side of a transfer becomes an Income/Expense with its remembered category (the rule of
    `unlink_transfer`; `change_count` +1 by the trigger), the selected movements are deleted (their
    plan matches go by ON DELETE CASCADE; planned items stay), and the import batches of deleted movements that
    are left without movements are deleted. Other batches, even empty ones, are not touched.

    `today` exists only for tests; the HTTP API never passes it. Errors: `data.invalid` (revision,
    `ids`/`ids[i]`, `as_of_date` not a YYYY-MM-DD day, `today` not a date), `data.conflict`, `profile.damaged`,
    `amount.aggregate_limit`.
    """
    # 1. Check the input. Nothing is read or written yet.
    check_revision(expected_revision)
    selection = _check_selection(ids)
    check_date(as_of_date, "as_of_date")  # the preview's representation: text YYYY-MM-DD
    if today is not None:
        _check_today(today)  # a bad test value is refused before the transaction
    now = _utc_timestamp()

    # 2. One transaction: checks and consequences first, writes after; storage.write verifies the revision, the
    # invariants and the deferred foreign keys (a surviving side and its deleted peer) and commits.
    def operation(db: sqlcipher3.Connection) -> None:
        current_day = _check_today(today)  # read here, inside the transaction, before the first write
        if as_of_date != current_day:
            raise StorageError("data.conflict", "The preview was made on another day; make a new preview. Nothing"
                               " was deleted.")
        _apply_deletion(db, _read_delete_preview(db, selection, current_day), now)

    return storage.write(connection, expected_revision, operation)


def _apply_deletion(db: sqlcipher3.Connection, preview: DeletePreview, now: str) -> None:
    """The writes of a deletion already checked and recomputed in the caller's write transaction.

    Each surviving side becomes an Income/Expense with its remembered category (same UPDATE as unlink_transfer,
    `change_count` +1 by the trigger); the movements are deleted (plan matches go by ON DELETE CASCADE, planned
    items stay); the import batches of the deleted movements left without movements are deleted. Batches of the
    survivors, and batches not involved even if empty, are not touched.
    """
    batch_ids = {row[0] for movement in preview.movements_to_delete for row in db.execute(
        "SELECT import_batch_id FROM transactions WHERE id = ? AND import_batch_id IS NOT NULL", (movement.id,))}
    for survivor in preview.surviving_counterparts:  # same UPDATE as unlink_transfer, on the survivor only
        db.execute(
            "UPDATE transactions SET kind = ?, category_id = category_before_transfer_id,"
            " category_before_transfer_id = NULL, transfer_id = NULL, transfer_leg = NULL,"
            " transfer_peer_leg = NULL, transfer_peer_amount_minor = NULL, updated_at = ? WHERE id = ?",
            (survivor.becomes, now, survivor.id),
        )
    db.executemany("DELETE FROM transactions WHERE id = ?", [(m.id,) for m in preview.movements_to_delete])
    for batch_id in sorted(batch_ids):
        if db.execute("SELECT 1 FROM transactions WHERE import_batch_id = ? LIMIT 1", (batch_id,)).fetchone() is None:
            db.execute("DELETE FROM import_batches WHERE id = ?", (batch_id,))


# imports/delete/confirm: deleting a whole import batch, one transaction, recomputed inside it


def confirm_delete_import_batch(
    connection: sqlcipher3.Connection,
    expected_revision: int,
    *,
    batch_id: str,
    as_of_date: str,
    confirm_modified: bool = False,
    today: calendar_date | None = None,
) -> int:
    """Delete the import batch `batch_id` as shown by `preview_delete_import_batch`; return the new data revision.

    The caller passes back `effects.revision` (as `expected_revision`) and `effects.as_of_date` of the preview. In
    one `storage.write` transaction, before any write:
    1. `storage.write` refuses a stale revision (`data.conflict`);
    2. the local calendar day is read once: if it is not `as_of_date`, `data.conflict` even with the same revision
       (as for movements);
    3. the batch is read again with the preview's own reader (`import_batch_id = batch_id` only; never a list sent
       by the caller): `import.batch_not_found`, `import.unsafe` (no movement left), `profile.damaged`,
       `amount.aggregate_limit`;
    4. if a movement of the batch changed after the import (`change_count > 0` on the row), only
       `confirm_modified=True` lets the deletion go on (a separate second confirmation by the user);
       otherwise `import.confirmation_required`. Changes of counterparts outside the batch do not count.
    Then the writes of the movement deletion: counterparts outside the batch become Income/Expense with their
    remembered category, the batch's movements are deleted (their plan matches by cascade), and the batch row goes
    once it has no movement. A batch row still present afterwards is an unforeseen state: `import.unsafe`, and
    everything is rolled back.

    `today` exists only for tests; the HTTP API never passes it. Errors: `data.invalid` (revision,
    `batch_id`, `as_of_date`, `confirm_modified` not a bool, `today`), `data.conflict`, `import.batch_not_found`,
    `import.unsafe`, `import.confirmation_required`, `profile.damaged`, `amount.aggregate_limit`.
    """
    # 1. Check the input. Nothing is read or written yet.
    check_revision(expected_revision)
    check_id(batch_id, "batch_id")
    check_date(as_of_date, "as_of_date")  # the preview's representation: text YYYY-MM-DD
    if not isinstance(confirm_modified, bool):  # never truthiness: 1 or "yes" are not a consent
        raise invalid("confirm_modified", "must be true or false.")
    if today is not None:
        _check_today(today)  # a bad test value is refused before the transaction
    now = _utc_timestamp()

    # 2. One transaction: checks and consequences first, writes after.
    def operation(db: sqlcipher3.Connection) -> None:
        current_day = _check_today(today)  # read here, inside the transaction, before the first write
        if as_of_date != current_day:
            raise StorageError("data.conflict", "The preview was made on another day; make a new preview. Nothing"
                               " was deleted.")
        preview = _read_import_batch_preview(db, batch_id, current_day)
        if preview.needs_second_confirmation and confirm_modified is not True:
            raise StorageError("import.confirmation_required", f"{len(preview.modified_movements)} movement(s) of"
                               " the batch changed after the import; deleting them needs a second confirmation.")
        _apply_deletion(db, preview.effects, now)
        if db.execute("SELECT 1 FROM import_batches WHERE id = ?", (batch_id,)).fetchone() is not None:
            raise StorageError("import.unsafe", "The import batch still has movements after the deletion; nothing"
                               " was deleted.")

    return storage.write(connection, expected_revision, operation)


# Real balances and global totals: read only, nothing is stored


@dataclass(frozen=True)
class ProductBalance:
    """The real balance of one product on the reference day, in signed minor units."""

    product_id: str
    balance_minor: int


@dataclass(frozen=True)
class BalancesSnapshot:
    """Result of `read_balances`: every value comes from ONE read snapshot of the profile.

    - `revision`, `currency_code`: the data revision and the profile currency of that snapshot.
    - `as_of_date`: the reference day R of the balances, as validated (YYYY-MM-DD).
    - `product_balances`: every product exactly once, also without movements, ordered by product id (a stable
      technical order; the GUI keeps its own order of groups and products).
    - `global_balance_minor`: the algebraic sum of `product_balances` (0 without products).
    - `period_start`, `period_end`: the closed period of the totals, or both None when the totals have no period.
    - `income_total_minor`, `expense_total_minor`: global totals, never negative.
    """

    revision: int
    currency_code: str
    as_of_date: str
    product_balances: tuple[ProductBalance, ...]
    global_balance_minor: int
    period_start: str | None
    period_end: str | None
    income_total_minor: int
    expense_total_minor: int


def read_balances(
    connection: sqlcipher3.Connection,
    *,
    as_of_date: str,
    period_start: str | None = None,
    period_end: str | None = None,
) -> BalancesSnapshot:
    """Return the real balance of every product on `as_of_date`, their sum and the global Income/Expense totals,
    without writing anything. Nothing is stored: every call computes the
    values from the persisted movements and opening balances.

    Balance of a product, with D = opening_date, O = opening_balance_minor and R = `as_of_date`:
    - no opening balance (both NULL): the sum of its movements with date <= R;
    - opening on D <= R: O + the sum of its movements with D <= date <= R (day D and day R both included);
    - opening on D > R: 0 (neither O nor any movement counts yet).
    Every real movement counts on its own product with its stored signed amount: manual or imported, matched to a
    planned item or not (counted once), each side of a transfer with its own date. Planned items never count.

    Global totals: Income = sum of the `income` amounts, Expense = sum of the sizes of the `expense` amounts,
    both never negative. Transfer sides, opening balances and planned items never count. The totals do NOT use R
    or the opening dates: without a period they cover every movement, also those dated after R; with a period
    they cover the movements with period_start <= date <= period_end. A period needs both days (one day is
    period_start = period_end), and period_start must not be after period_end.

    The days are YYYY-MM-DD local calendar days given by the caller; no clock is read. All reads run in one read
    transaction (BEGIN, only SELECT, ROLLBACK), as in `plans.list_plans`: the revision, the currency and every
    amount come from the same snapshot, and nothing is written. A transaction already open on the connection is
    refused (`internal`) and left as it is. The connection stays open for the caller.

    Every amount is an exact integer: SQLite adds the integer movement amounts (a SUM of integers stays an integer
    and stops with an error on overflow, it never rounds) and Python adds the opening balances and the products.
    Errors: `data.invalid` (`as_of_date`, `period_start` or `period_end` not a valid day; a period with one day
    only or reversed); `amount.aggregate_limit` if a balance, the global balance or a total is beyond 2^53 - 1 in
    absolute value (the largest integer a JSON number keeps exactly in JavaScript), or a sum overflows SQLite's 64-bit
    integers. No partial result is returned.
    """
    # 1. Check the input. Nothing is read yet.
    as_of = check_date(as_of_date, "as_of_date")
    period = _check_period(period_start, period_end)

    # 2. Read everything in one snapshot. A read transaction holds SQLite's shared lock until ROLLBACK, so no other
    # connection can commit between the revision and the amounts.
    if connection.in_transaction:
        raise StorageError("internal", "A transaction is already open on this connection.")
    connection.execute("BEGIN")
    try:
        return _read_balances(connection, as_of, period)
    finally:
        if connection.in_transaction:
            connection.execute("ROLLBACK")  # nothing was written: this only ends the snapshot


def _check_period(period_start: object, period_end: object) -> tuple[str, str] | None:
    """The period of the totals: None (both days absent) or (start, end) as YYYY-MM-DD, with start <= end."""
    if period_start is None and period_end is None:
        return None
    if period_start is None:
        raise invalid("period_start", "is required when period_end is given.")
    if period_end is None:
        raise invalid("period_end", "is required when period_start is given.")
    start, end = check_date(period_start, "period_start"), check_date(period_end, "period_end")
    if start > end:  # both are YYYY-MM-DD, so the text order is the date order
        raise invalid("period_end", "must not be before period_start.")
    return start, end


def _read_balances(db: sqlcipher3.Connection, as_of: str, period: tuple[str, str] | None) -> BalancesSnapshot:
    """The reads and the arithmetic of `read_balances`, inside its read transaction."""
    revision = storage.read_revision(db)
    (currency_code,) = db.execute("SELECT currency_code FROM meta WHERE singleton = 1").fetchone()

    product_balances = _product_balances(db, as_of)  # the balance rule, shared with read_projected_balances
    global_balance = sum(item.balance_minor for item in product_balances)

    # Totals: only Income/Expense rows, with neither R nor the opening dates; the period, if any, on the movement date.
    start, end = period if period is not None else (None, None)
    ((income_sum, expense_sum),) = _fetch_sums(db, """
        SELECT sum(CASE WHEN kind = 'income' THEN amount_minor END),
               sum(CASE WHEN kind = 'expense' THEN -amount_minor END)
          FROM transactions
         WHERE :start IS NULL OR date BETWEEN :start AND :end""", {"start": start, "end": end})
    income_total, expense_total = income_sum or 0, expense_sum or 0  # an expense is stored negative: -amount

    for value in (global_balance, income_total, expense_total, *(item.balance_minor for item in product_balances)):
        if abs(value) > JSON_SAFE_INTEGER_MAX:
            raise StorageError("amount.aggregate_limit", "A balance or a total is too large to be shown exactly;"
                               " nothing was returned.")
    return BalancesSnapshot(
        revision=revision,
        currency_code=currency_code,
        as_of_date=as_of,
        product_balances=tuple(product_balances),
        global_balance_minor=global_balance,
        period_start=start,
        period_end=end,
        income_total_minor=income_total,
        expense_total_minor=expense_total,
    )


def _product_balances(db: sqlcipher3.Connection, as_of: str) -> list[ProductBalance]:
    """The real balance of every product on `as_of`, ordered by product id: the ONE implementation of the
    rule, used by `read_balances` (as_of = R) and `read_projected_balances` (as_of = the horizon). It
    runs inside the caller's read transaction and computes no total (the totals stay in `_read_balances`)."""
    # One row per product. The correlated SUM adds only that product's movements inside [D, R] (or <= R
    # without an opening balance). A subquery, not a JOIN: no product row is multiplied and a product without
    # movements stays, with a NULL sum. The opening amount is added in Python, as an exact integer.
    product_rows = _opening_balance_rows(db, as_of)
    product_balances = []
    for product_id, opening_date, opening_balance, movements_sum in product_rows:
        balance = _opening_balance_value(as_of, opening_date, opening_balance, movements_sum)
        product_balances.append(ProductBalance(product_id, balance))
    return product_balances



_OPENING_INTERVAL_SQL = "t.date <= :as_of AND ({opening} IS NULL OR t.date >= {opening})"


def _opening_balance_rows(db, as_of, proposed=None):
    # Only these two fixed SQL sources exist; every profile/input value stays bound.
    source, parameters = "products", {"as_of": as_of}
    if proposed is not None:
        source = "(SELECT :product_id AS id, :opening_date AS opening_date, :opening_minor AS opening_balance_minor)"
        parameters.update(zip(("product_id", "opening_date", "opening_minor"), proposed))
    interval = _OPENING_INTERVAL_SQL.format(opening="p.opening_date")
    return _fetch_sums(db, f"""
        SELECT p.id, p.opening_date, p.opening_balance_minor,
               (SELECT sum(t.amount_minor) FROM transactions AS t
                 WHERE t.product_id = p.id AND {interval})
          FROM {source} AS p ORDER BY p.id""", parameters)


def _opening_balance_value(as_of, opening_date, opening_balance, movements_sum):
    if opening_date is not None and opening_date > as_of:
        balance = 0  # an opening dated after R counts nothing yet (no movement is inside [D, R] either)
    else:
        balance = (opening_balance or 0) + (movements_sum or 0)
    return balance


def _opening_preview_balance(db, product_id, opening_date, opening_minor, as_of):
    (_, day, amount, total), = _opening_balance_rows(db, as_of, (product_id, opening_date, opening_minor))
    return _opening_balance_value(as_of, day, amount, total)


@dataclass(frozen=True)
class OpeningBalanceCalculation:
    revision: int
    product_id: str
    currency_code: str
    start_date: str
    reference_date: str
    incoming_minor: int
    outgoing_minor: int
    net_minor: int
    opening_balance_minor: int


def calculate_opening_balance(
    connection: sqlcipher3.Connection, *, expected_revision: int, product_id: str, start_date: str,
    reference_date: str, reference_balance_minor: int,
) -> OpeningBalanceCalculation:
    """Derive the opening amount from one read snapshot, without applying it to the product."""
    check_revision(expected_revision)
    check_id(product_id, "product_id")
    start = check_date(start_date, "start_date")
    end = check_date(reference_date, "reference_date")
    if end < start:
        raise invalid("reference_date", "must not be before start_date.")
    if not is_integer(reference_balance_minor) or abs(reference_balance_minor) > JSON_SAFE_INTEGER_MAX:
        raise invalid("reference_balance_minor", "must be a representable whole number of minor units.")
    if connection.in_transaction:
        raise StorageError("internal", "A transaction is already open on this connection.")

    connection.execute("BEGIN")
    try:
        revision = storage.read_revision(connection)
        if revision != expected_revision:
            raise StorageError("data.conflict", "The data changed after it was read; nothing was written.")
        profile = connection.execute(
            "SELECT currency_code FROM meta WHERE singleton = 1"
            " AND EXISTS (SELECT 1 FROM products WHERE id = ?)", (product_id,)).fetchone()
        if profile is None:
            raise invalid("product_id", "does not name a product of this profile.")
        # The balance uses the signed sum over the same interval. The two extra sums
        # describe its components, including each transfer leg on its own date.
        interval = _OPENING_INTERVAL_SQL.format(opening=":start_date")
        ((incoming, outgoing, net),) = _fetch_sums(connection, f"""
            SELECT coalesce(sum(CASE WHEN t.amount_minor > 0 THEN t.amount_minor END), 0),
                   coalesce(sum(CASE WHEN t.amount_minor < 0 THEN -t.amount_minor END), 0),
                   coalesce(sum(t.amount_minor), 0)
              FROM transactions AS t WHERE t.product_id = :product_id AND {interval}""",
            {"product_id": product_id, "start_date": start, "as_of": end})
        proposed = reference_balance_minor - net
        if any(abs(amount) > JSON_SAFE_INTEGER_MAX for amount in (incoming, outgoing, net, proposed)):
            raise StorageError("amount.aggregate_limit", "An amount is too large to be shown exactly.")
        if abs(proposed) > AMOUNT_MAX_MINOR:
            raise invalid("opening_balance_minor", "is outside the range of an opening balance.")
        return OpeningBalanceCalculation(revision, product_id, profile[0], start, end, incoming, outgoing, net,
                                         proposed)
    finally:
        if connection.in_transaction:
            connection.execute("ROLLBACK")  # End the snapshot without writing.


def _opening_transaction_ids(db, product_id, opening_date, as_of):
    interval = _OPENING_INTERVAL_SQL.format(opening=":opening_date")
    return tuple(row[0] for row in db.execute(
        "SELECT t.id FROM transactions AS t WHERE t.product_id=:product_id AND " + interval + " ORDER BY t.id",
        {"product_id": product_id, "opening_date": opening_date, "as_of": as_of}))

def _fetch_sums(db: sqlcipher3.Connection, sql: str, parameters: dict[str, str | int | None]) -> list[tuple]:
    """Run a query that adds integer amounts with SUM(). SQLite keeps such a SUM an exact integer and stops it with
    the error "integer overflow" beyond 64 bits instead of rounding: that becomes `amount.aggregate_limit`. Any other
    error passes unchanged."""
    try:
        return db.execute(sql, parameters).fetchall()
    except sqlcipher3.OperationalError as error:
        if str(error) != "integer overflow":
            raise
        raise StorageError("amount.aggregate_limit", "A sum of amounts is too large to be computed exactly;"
                           " nothing was returned.") from None


# Balances at a horizon day, real and projected: read only, nothing is stored


@dataclass(frozen=True)
class ProjectedBalance:
    """The two balances of one product at the horizon day, in signed minor units.

    - `real_balance_minor`: from the real movements only, with the balance rule of `read_balances` on the horizon day.
    - `projected_balance_minor`: `real_balance_minor` plus the pending planned items that count (see
      `read_projected_balances`).
    """

    product_id: str
    real_balance_minor: int
    projected_balance_minor: int


@dataclass(frozen=True)
class ProjectedBalancesSnapshot:
    """Result of `read_projected_balances`: every value comes from ONE read snapshot of the profile.

    `product_balances` lists every product exactly once, also without movements or planned items, ordered by product
    id (as in `read_balances`). The two globals are the algebraic sums of the product values (0 without products).
    """

    revision: int
    currency_code: str
    as_of_date: str
    horizon_date: str
    product_balances: tuple[ProjectedBalance, ...]
    global_real_balance_minor: int
    global_projected_balance_minor: int


def read_projected_balances(
    connection: sqlcipher3.Connection,
    *,
    as_of_date: str,
    horizon_date: str,
) -> ProjectedBalancesSnapshot:
    """Return, for every product, its balance at `horizon_date` from the real movements only and the same balance
    with the pending planned items added, without writing anything.

    Real balance at the horizon H: exactly the balance rule of `read_balances` with H as the day (the same helper,
    `_product_balances`): no opening balance -> movements with date <= H; opening on D <= H -> opening amount +
    movements with D <= date <= H; opening after H -> 0. Real movements dated after `as_of_date` count when they
    are not after H. A movement matched to a planned item counts only as a real movement.

    Projected balance = real balance + the signed amounts of the planned items of that product that are:
    1. not matched (no `plan_matches` row): a matched item never counts, whatever its date or its movement;
    2. dated from `as_of_date` to H, both included: an unmatched item before `as_of_date` is expired (as in `plans`) and
       does not count; an item dated `as_of_date` is pending and counts;
    3. not before the product's opening day D. With an opening after H the projected balance is 0, like the real one.
    Each side of a planned or real transfer counts alone, on its own product, day and sign: no pair is merged.

    `as_of_date` and `horizon_date` are YYYY-MM-DD days given by the caller (no clock is read); H must not be before
    `as_of_date`. All reads run in one read transaction (BEGIN, only SELECT, ROLLBACK), as in the other readers;
    a transaction already open on the connection is refused (`internal`) and left as it is. The global totals
    are not read at all, so a total outside this reading can never refuse it.

    Exact integers only (SQLite SUM of integers, Python additions). Errors: `data.invalid` (a day not valid, H
    before `as_of_date`); `amount.aggregate_limit` if a real or projected balance or one of the two globals is
    beyond 2^53 - 1 in absolute value, or a SUM overflows SQLite's 64-bit integers. No partial result.

    Pairs are not checked again here, as in `read_balances`: the deferred foreign keys (checked at every commit)
    and the validation when the profile is opened guarantee that each transfer side, real or planned, has its
    other side.
    """
    # 1. Check the input. Nothing is read yet.
    as_of = check_date(as_of_date, "as_of_date")
    horizon = check_date(horizon_date, "horizon_date")
    if horizon < as_of:  # both are YYYY-MM-DD, so the text order is the date order
        raise invalid("horizon_date", "must not be before as_of_date.")

    # 2. Read everything in one snapshot. A read transaction holds SQLite's shared lock until ROLLBACK, so no other
    # connection can commit between the revision, the movements and the planned items.
    if connection.in_transaction:
        raise StorageError("internal", "A transaction is already open on this connection.")
    connection.execute("BEGIN")
    try:
        return _read_projected_balances(connection, as_of, horizon)
    finally:
        if connection.in_transaction:
            connection.execute("ROLLBACK")  # nothing was written: this only ends the snapshot


def _read_projected_balances(db: sqlcipher3.Connection, as_of: str, horizon: str) -> ProjectedBalancesSnapshot:
    """The reads and the arithmetic of `read_projected_balances`, inside its read transaction."""
    revision = storage.read_revision(db)
    (currency_code,) = db.execute("SELECT currency_code FROM meta WHERE singleton = 1").fetchone()
    real_balances = _product_balances(db, as_of=horizon)  # the read_balances rule on the horizon day

    # Pending planned items per product, one row per product (a correlated SUM, no JOIN: no row is multiplied).
    # NOT EXISTS keeps out every matched item; the opening condition keeps out items before D, and with D after H
    # no item is in [as_of, H] and on or after D, so the sum is NULL there.
    planned_rows = _fetch_sums(db, """
        SELECT p.id,
               (SELECT sum(pl.amount_minor) FROM planned AS pl
                 WHERE pl.product_id = p.id
                   AND pl.date BETWEEN :as_of AND :horizon
                   AND (p.opening_date IS NULL OR pl.date >= p.opening_date)
                   AND NOT EXISTS (SELECT 1 FROM plan_matches AS m WHERE m.planned_id = pl.id))
          FROM products AS p
         ORDER BY p.id""", {"as_of": as_of, "horizon": horizon})
    # Both lists come from the same snapshot, ordered by product id: they must name the same products in order.
    if [item.product_id for item in real_balances] != [product_id for product_id, _ in planned_rows]:
        raise StorageError("internal", "The products changed inside one read snapshot; nothing was returned.")

    product_balances = tuple(
        ProjectedBalance(real.product_id, real.balance_minor, real.balance_minor + (planned_sum or 0))
        for real, (_, planned_sum) in zip(real_balances, planned_rows))
    global_real = sum(item.real_balance_minor for item in product_balances)
    global_projected = sum(item.projected_balance_minor for item in product_balances)

    for value in (global_real, global_projected,
                  *(item.real_balance_minor for item in product_balances),
                  *(item.projected_balance_minor for item in product_balances)):
        if abs(value) > JSON_SAFE_INTEGER_MAX:
            raise StorageError("amount.aggregate_limit", "A balance is too large to be shown exactly; nothing was"
                               " returned.")
    return ProjectedBalancesSnapshot(revision, currency_code, as_of, horizon, product_balances, global_real,
                                     global_projected)


# Reading the real movements: read only, one row per stored movement, with its links

LISTED_KINDS = ("income", "expense", "transfer")  # every kind a stored movement can have (schema CHECK)


@dataclass(frozen=True)
class MovementView:
    """One stored movement as read by `list_movements`, exactly as stored (no NFC, no strip, no recomputation).

    - `amount_minor`: the signed amount (an Expense and the `out` side of a transfer are negative).
    - `category_id`: the CURRENT category, None for "To classify" and for a transfer side.
    - `deduction_minor`: the stored tax deduction of an Expense, else None (never computed here).
    - `bank_category`, `import_batch_id`, `source_row`: the import origin, None for a manual movement.
    - `transfer_id`, `transfer_leg` (out | in), `transfer_peer_id`: for a transfer side, the pair, this side's role
      and the id of the other side (also when a filter leaves that side out); all None for Income/Expense.
    - `matched_planned_id`: the planned item this movement resolves (`plan_matches`), else None.
    """

    id: str
    date: str
    product_id: str
    kind: str  # income | expense | transfer
    amount_minor: int
    category_id: str | None
    description: str
    note: str
    deduction_minor: int | None
    bank_category: str | None
    import_batch_id: str | None
    source_row: int | None
    transfer_id: str | None
    transfer_leg: str | None
    transfer_peer_id: str | None
    matched_planned_id: str | None


@dataclass(frozen=True)
class MovementsSnapshot:
    """Result of `list_movements`: the data revision, the profile currency, the filters applied (None = not used)
    and the matching movements, all from ONE read snapshot. `movements` is ordered by date, then id, both
    descending; an empty tuple when nothing matches. `group_id` is the last field, with None as its
    default, so a snapshot written field by field without it keeps meaning "no group filter"."""

    revision: int
    currency_code: str
    period_start: str | None
    period_end: str | None
    product_id: str | None
    kind: str | None
    category_id: str | None
    movements: tuple[MovementView, ...]
    group_id: str | None = None


def list_movements(
    connection: sqlcipher3.Connection,
    *,
    period_start: str | None = None,
    period_end: str | None = None,
    product_id: str | None = None,
    kind: str | None = None,
    category_id: str | None = None,
    group_id: str | None = None,
) -> MovementsSnapshot:
    """Return the real movements of the profile with their links, without writing anything.

    Without filters: every row of `transactions` (Income, Expense and both sides of each transfer; past, today and
    future; also before a product's opening balance), each exactly once. Opening balances and planned items are not
    movements and never appear; a movement matched to a planned item appears once, with `matched_planned_id`.
    No clock is read and no balance rule applies here.

    Filters, all optional and combined with AND (None = not used); each applies to the listed movement itself:
    - `period_start`, `period_end`: both or neither; YYYY-MM-DD days, both included, start <= end;
    - `product_id`, `category_id`: the exact product / CURRENT category of the movement (a transfer side has no
      category; its remembered category is not a filter);
    - `kind`: "income", "expense" or "transfer";
    - `group_id`: the movement's product belongs NOW to that group (`products.group_id`); ungrouped products
      never match a group. It is one more AND, like the others: with `product_id` too, both must hold.
    A well-formed id that matches no row gives an empty list, not an error: this is a read, not a reference check.
    A transfer side left in by the filters still names its other side in `transfer_peer_id`, even when the filters
    leave that side out; the other side is never added to the list.

    Order: date descending, then id descending (the id only breaks ties; it is not a time of day).

    All reads run in one read transaction (BEGIN, one SELECT, ROLLBACK) on the caller's connection, as in
    `read_balances` and `plans.list_plans`: revision, currency, rows and links come from the same snapshot and
    nothing is written. A transaction already open on the connection is refused (`internal`) and left as it is.
    Errors: `data.invalid` naming the filter (never repeating its value); `profile.damaged` if a transfer side has
    no other side (a damaged file: nothing is returned, nothing is repaired).
    """
    # 1. Check the filters. Nothing is read yet.
    period = _check_period(period_start, period_end)
    if product_id is not None:
        check_id(product_id, "product_id")
    if kind is not None and (not isinstance(kind, str) or kind not in LISTED_KINDS):
        raise invalid("kind", "must be 'income', 'expense' or 'transfer'.")
    if category_id is not None:
        check_id(category_id, "category_id")
    if group_id is not None:
        check_id(group_id, "group_id")
    start, end = period if period is not None else (None, None)
    filters = {"period_start": start, "period_end": end, "product_id": product_id, "kind": kind,
               "category_id": category_id, "group_id": group_id}

    # 2. Read everything in one snapshot. A read transaction holds SQLite's shared lock until ROLLBACK, so no other
    # connection can commit between the revision and the rows.
    if connection.in_transaction:
        raise StorageError("internal", "A transaction is already open on this connection.")
    connection.execute("BEGIN")
    try:
        return _read_movements(connection, filters)
    finally:
        if connection.in_transaction:
            connection.execute("ROLLBACK")  # nothing was written: this only ends the snapshot


def _read_movements(db: sqlcipher3.Connection, filters: dict[str, str | None]) -> MovementsSnapshot:
    """The reads of `list_movements`, inside its read transaction."""
    revision = storage.read_revision(db)
    (currency_code,) = db.execute("SELECT currency_code FROM meta WHERE singleton = 1").fetchone()
    # Both LEFT JOINs add at most one row, so every movement appears exactly once:
    # - the other side of a transfer is the row with the same transfer_id and this side's peer leg, unique by the
    #   index transactions_transfer_leg; the filters below are on `t` only, so the other side is found even when
    #   the filters leave it out;
    # - plan_matches.transaction_id is UNIQUE: a movement resolves at most one planned item.
    # Each filter is a fixed clause with its own parameter; a NULL parameter switches the clause off.
    rows = db.execute("""
        SELECT t.id, t.date, t.product_id, t.kind, t.amount_minor, t.category_id, t.description, t.note,
               t.deduction_minor, t.bank_category, t.import_batch_id, t.source_row,
               t.transfer_id, t.transfer_leg, peer.id, m.planned_id
          FROM transactions AS t
          LEFT JOIN transactions AS peer
                 ON peer.transfer_id = t.transfer_id AND peer.transfer_leg = t.transfer_peer_leg
          LEFT JOIN plan_matches AS m ON m.transaction_id = t.id
         WHERE (:period_start IS NULL OR t.date BETWEEN :period_start AND :period_end)
           AND (:product_id IS NULL OR t.product_id = :product_id)
           AND (:kind IS NULL OR t.kind = :kind)
           AND (:category_id IS NULL OR t.category_id = :category_id)
           AND (:group_id IS NULL OR t.product_id IN (SELECT id FROM products WHERE group_id = :group_id))
         ORDER BY t.date DESC, t.id DESC""", filters).fetchall()
    movements = tuple(MovementView(*row) for row in rows)
    for movement in movements:
        # The deferred foreign key and the opening validation guarantee the other side; a missing one means a
        # damaged file. It is refused, never shown as a lone side or as an ordinary movement.
        if movement.kind == "transfer" and movement.transfer_peer_id is None:
            raise StorageError("profile.damaged", "A transfer side has no other side; nothing was returned.")
    return MovementsSnapshot(revision, currency_code, filters["period_start"], filters["period_end"],
                             filters["product_id"], filters["kind"], filters["category_id"], movements,
                             filters["group_id"])


# Latest import still present for each product: read only, from the batches of the stored movements


@dataclass(frozen=True)
class ProductLastImport:
    """One product: `last_import_at` is the `created_at` (UTC, YYYY-MM-DDTHH:MM:SSZ, as stored) of the most recent
    import batch that still has at least one movement on this product NOW; None when it has none."""

    product_id: str
    last_import_at: str | None


@dataclass(frozen=True)
class LastImportsSnapshot:
    """Result of `read_last_imports`: the data revision, the profile currency and every product exactly once,
    ordered by product id (a stable technical order), all from ONE read snapshot."""

    revision: int
    currency_code: str
    products: tuple[ProductLastImport, ...]


def read_last_imports(connection: sqlcipher3.Connection) -> LastImportsSnapshot:
    """Return, for each product, when its latest import still present was made, without writing anything.

    Meaning: "the latest import still represented in this product's movements". For a
    product P it is the largest `import_batches.created_at` among the batches named by `import_batch_id` of the
    movements stored NOW with `product_id = P`. So it follows the current rows, never a history:
    - deleting some rows of a batch keeps its time while one row is left on P; deleting the last one falls back to
      the previous batch still present, or None;
    - a row moved to another product (an edit keeps its import origin) counts for its new product only;
    - edits of date, amount, texts or category, links and unlinks of transfers and plan matches change nothing:
      every real row with an import origin counts, whatever its kind; the origin of one transfer side is never
      given to the other side;
    - manual movements, planned items and opening balances never count; neither does a batch without movements on P.
    No date of a movement, `created_at`/`updated_at` of a movement, file name, hash or clock is used. The stored
    timestamps all have the canonical UTC form (schema CHECK), so the largest text is the latest time.

    One read transaction (BEGIN, one SELECT besides revision and currency, ROLLBACK), as in `list_movements`. A
    transaction already open on the connection is refused (`internal`) and left as it is. A movement naming a batch
    that does not exist (impossible with the foreign key, checked when the profile is opened) is damage:
    `profile.damaged`, nothing returned or repaired.
    """
    if connection.in_transaction:
        raise StorageError("internal", "A transaction is already open on this connection.")
    connection.execute("BEGIN")
    try:
        return _read_last_imports(connection)
    finally:
        if connection.in_transaction:
            connection.execute("ROLLBACK")  # nothing was written: this only ends the snapshot


def _read_last_imports(db: sqlcipher3.Connection) -> LastImportsSnapshot:
    """The reads of `read_last_imports`, inside its read transaction."""
    revision = storage.read_revision(db)
    (currency_code,) = db.execute("SELECT currency_code FROM meta WHERE singleton = 1").fetchone()
    # One aggregate row per product. The LEFT JOINs keep products without imported rows (max() of nothing is NULL);
    # the batch join adds at most one row (its id is the primary key). count(t.id) - count(b.id) counts the imported
    # rows of the product whose batch is missing: a damaged reference, never read as "no import".
    rows = db.execute("""
        SELECT p.id, max(b.created_at), count(t.id) - count(b.id)
          FROM products AS p
          LEFT JOIN transactions AS t ON t.product_id = p.id AND t.import_batch_id IS NOT NULL
          LEFT JOIN import_batches AS b ON b.id = t.import_batch_id
         GROUP BY p.id
         ORDER BY p.id""").fetchall()
    if any(missing_batches for _, _, missing_batches in rows):
        raise StorageError("profile.damaged", "A movement names an import batch that does not exist; nothing was"
                           " returned.")
    return LastImportsSnapshot(revision, currency_code,
                               tuple(ProductLastImport(product_id, last_import_at)
                                     for product_id, last_import_at, _ in rows))


# Input checks of save_movement and save_transfer (the shared ones are in `_validation.py`)


def _check_amount(value: object) -> int:
    """The positive amount in minor units: an exact integer, never a float or a text."""
    if not is_integer(value) or not 1 <= value <= AMOUNT_MAX_MINOR:
        raise invalid("amount_minor", "must be a whole number of minor units from 1 to 10^13.")
    return value


def _check_description(value: object, field: str = "description") -> str:
    """NFC, then outer white space removed; 1-500 characters. Inner spaces and letter case are kept.
    `field` names the argument in the error (`update_transfer` has one description per side)."""
    check_text(value, field)  # text without lone surrogates, before NFC and SQL
    text = unicodedata.normalize("NFC", value).strip()
    if not 1 <= len(text) <= DESCRIPTION_MAX_LENGTH:  # len() counts characters (code points), not bytes
        raise invalid(field, "must have 1 to 500 characters, not counting outer spaces.")
    return text


def _check_note(value: object, field: str = "note") -> str:
    """NFC only; up to 2000 characters. Outer spaces and line breaks are the user's text and are kept.
    `field` names the argument in the error (`update_transfer` has one note per side)."""
    check_text(value, field)  # text without lone surrogates, before NFC and SQL
    text = unicodedata.normalize("NFC", value)
    if len(text) > NOTE_MAX_LENGTH:
        raise invalid(field, "must have at most 2000 characters.")
    return text


def _check_deduction(value: object, kind: str, amount: int) -> None:
    """Tax deduction: only on an Expense, from 1 minor unit up to the expense amount (schema CHECK)."""
    if value is None:
        return
    if kind != "expense":
        raise invalid("deduction_minor", "is allowed only on an expense.")
    if not is_integer(value) or not 1 <= value <= amount:
        raise invalid("deduction_minor", "must be a whole number of minor units from 1 to the expense amount.")


def _utc_timestamp() -> str:
    """Informative timestamp in the schema format YYYY-MM-DDTHH:MM:SSZ; no decision uses it."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class ImportBatchView:
    id: str
    created_at: str
    file_name: str
    sheet_name: str | None
    created_count: int
    remaining_count: int
    modified_count: int


@dataclass(frozen=True)
class ImportBatchesSnapshot:
    revision: int
    batches: tuple[ImportBatchView, ...]


def list_import_batches(connection: sqlcipher3.Connection) -> ImportBatchesSnapshot:
    """Retained batches only, newest first (id breaks ties); no source file is read."""
    if connection.in_transaction:
        raise StorageError("internal", "A transaction is already open on this connection.")
    connection.execute("BEGIN")
    try:
        revision = storage.read_revision(connection)
        rows = connection.execute("""
            SELECT b.id, b.created_at, b.file_name, b.sheet_name, b.created_count,
                   count(t.id), sum(CASE WHEN t.change_count > 0 THEN 1 ELSE 0 END)
              FROM import_batches AS b JOIN transactions AS t ON t.import_batch_id = b.id
             GROUP BY b.id ORDER BY b.created_at DESC, b.id DESC""").fetchall()
        # The importer stores only a plain file name. A row damaged outside Pecunia may hold a path: it is never
        # shown as if it were a valid file name.
        for row in rows:
            if any(c in row[2] for c in "/\\\0") or any(ord(c) < 32 for c in row[2]):
                raise StorageError("profile.damaged", "An import file name is not valid.")
        result = ImportBatchesSnapshot(revision, tuple(ImportBatchView(*row) for row in rows))
    except BaseException as primary:
        storage._rollback_after_error(connection, primary)
        raise
    connection.execute("ROLLBACK")
    return result
