"""Import confirmation, ordinary movements only: one atomic transaction.

`commit_import_movements(connection, preview, file_bytes, file_name=..., model=..., product_id=..., sheet_name=...,
rows=[ImportRowChoice, ...], confirm_missing_currency=...)` writes the bank rows the user selected in `preview` as
Income/Expense movements of `product_id`, together with ONE import batch. Either everything is written or nothing.

Main path, readable top to bottom:
1. Without the database: the request must describe exactly the preview the user saw (same bytes by SHA-256, file
   name, product and sheet) and every row choice must be explicit and allowed for that row's class:
   - `existing` rows are never importable: selecting one refuses the whole request;
   - a `possible` row needs `confirm_possible=True` for THAT row; a `new` row marked `matching_contended` needs
     `confirm_contended=True` for THAT row; a plain `new` row needs neither. A consent given to a row whose class
     does not ask for it is refused (no consent is recycled for another row or another class);
   - a selected row with interpretation errors refuses the whole request; a file without currency column needs
     `confirm_missing_currency=True`, and that flag is refused when the file has one.
2. One `storage.write` transaction (BEGIN IMMEDIATE, revision check, operation, invariants, revision + 1, COMMIT;
   ROLLBACK on any error). The expected revision is the preview's: any write since the preview gives
   `data.conflict` before anything else. Inside the operation, BEFORE the first write, everything the decision
   depends on is computed again from the bytes and the current rows: the model is applied again (the readers of
   `import_inspect` and `import_mapping`), the product type is checked, the duplicate classification is run again
   (the same private core as the preview, without its own snapshot) and the chosen categories must exist. Any
   difference from the preview gives `data.conflict`: what the user confirmed is what is written, never a
   re-interpreted file.
3. Writes: any authorized categories actually used by selected rows, then one `import_batches` row (engine id,
   UTC timestamp, file name, SHA-256 of the original bytes, sheet name or NULL for CSV, `created_count` = rows
   inserted) and one `transactions` row per selected source row, in source
   order, already in its final state: kind from the sign, integer amount, date, description, note, bank category,
   the explicit category or NULL, `import_batch_id`, the ORIGINAL `source_row` and the duplicate key `import_key`.
   `change_count` keeps its default 0 (no UPDATE of an inserted row); transfer, deduction and
   category-memory columns stay NULL; planned items and plan matches are not touched. The file itself is not stored.

Transfer links: a selected `possible` or `new` row may carry `link_transaction_id`, the existing movement the
user chose as the other side of a transfer (never chosen by the engine; the preview's suggestions only inform). Inside
the same transaction, before the first write, that movement is read again and must pass the rules of
`ledger.link_transfer`: an Income/Expense (not a transfer side), no plan match, no deduction (`transfer.incompatible`,
`transfer.has_deduction`), another product (`transfer.same_product`), exactly the opposite amount
(`transfer.incompatible`); one movement may be chosen by one row only. Dates and texts may differ. Then the imported
row is INSERTED directly as the transfer side (`kind='transfer'`, new `transfer_id`, leg from its sign, peer leg and
amount; `category_id` NULL and the category chosen for the row kept in `category_before_transfer_id`; provenance as
for any imported row; `change_count` 0), and the existing movement is UPDATED once like in `link_transfer` (its
category moves to `category_before_transfer_id`, every other field kept; the schema trigger raises its
`change_count` once). The deferred foreign key sees both sides at COMMIT. Deleting the batch later deletes
the imported side and turns the existing movement back into an Income/Expense with its remembered category.

Plan matches: a selected row imported as an ordinary movement may carry `match_planned_id`, the planned item
the user chose for it (never chosen by the engine; the preview's suggestions only inform and their ±10 days /
±10 % do not limit a manual choice). A row cannot carry both a link and a plan match. Inside the same transaction, before the
first write, the planned item is read again: it must exist (`data.invalid`), have no match yet, be on the import's
product and have the same sign as the movement (`data.invalid` on `match_planned_id`); if its date or amount differ
from the bank row's, the row needs `accept_differences=True` (else `plan.match_differences`). The movement
keeps the bank's date and amount; the planned item is never changed; only one `plan_matches` row is inserted per
match. Expired items and single legs of a planned transfer follow the same rules (no clock is read). Deleting the
batch later removes the matches with the movements (ON DELETE CASCADE): the planned items become pending again.

The bank file is parsed inside the write transaction. The engine runs one operation at a time, so holding the write
lock during parsing (bounded by the inspection limits: 15 MiB, 50,000 rows) blocks nobody, and it keeps every
read of this operation in one transaction. A link and a plan match on the same row, links between two rows
of the file, preview ids and HTTP are not part of this operation: unknown arguments or choice fields are refused by
Python itself (`TypeError`).

Errors (nothing written): `data.invalid` (arguments, row choices, unknown category, `model.product_type`, model
errors), `data.conflict` (revision, bytes, name, product, sheet, interpretation or classification different from
the preview), `import.confirmation_required` (a consent missing for a row or for the missing currency column), the
file errors (`import.unreadable`, `import.limits`, `import.currency_mismatch`, `import.currency_column_dates`), and for
links `transfer.incompatible`, `transfer.same_product`, `transfer.has_deduction`, and for plan matches
`plan.match_differences`.
A database failure inside the transaction (constraint, foreign key at COMMIT) is raised unchanged after the
ROLLBACK of `storage.write`.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass, replace

import sqlcipher3

from pecunia import import_preview, ledger, settings, storage
from pecunia import plans as plans_module  # `plans` is a local name below
from pecunia._validation import check_id, invalid, is_integer
from pecunia.import_mapping import apply_import_model
from pecunia.import_preview import EXISTING, NEW, POSSIBLE, ClassifiedRow, ImportDuplicatePreview
from pecunia.storage import StorageError

MISSING_CURRENCY_WARNING = "currency.column_missing"  # the import_mapping warning of a model without currency column


@dataclass(frozen=True, kw_only=True)
class ImportRowChoice:
    """The user's explicit decision for one selected bank row, identified by its ORIGINAL `source_row` (CSV record
    number or XLSX sheet row, as in the preview). Every field is required: no default may stand for a consent.

    `category_id`: an existing category, or None for "To classify"; a proposal of the rules is used only if the
    caller passes it here. `confirm_possible` / `confirm_contended`: True only if the user accepted THIS row's
    duplicate risk of that kind.

    `link_transaction_id` (optional): the existing Income/Expense on another product that the user chose as the
    other side of a transfer for THIS row; None (the default) imports an ordinary movement exactly as before.

    `match_planned_id` (optional): the unmatched planned item the user chose for THIS row, imported as an
    ordinary movement (not together with a link). `accept_differences`: True only if the user accepted that the
    planned date or amount differs from the bank row's; refused on a row without `match_planned_id`, and not needed
    (but harmless) when date and amount are equal."""

    # create_category_group is an alternative to category_id, authorized only by this row's
    # server preview. Resolution and category INSERTs happen in the same native write transaction.
    source_row: int
    category_id: str | None
    confirm_possible: bool
    confirm_contended: bool
    link_transaction_id: str | None = None
    match_planned_id: str | None = None
    accept_differences: bool = False
    create_category_group: str | None = None


@dataclass(frozen=True)
class ImportCommitResult:
    """What was really written: the new batch, the number of movements inserted, the new data revision."""

    batch_id: str
    created_count: int
    revision: int


def commit_import_movements(
    connection: sqlcipher3.Connection,
    preview: ImportDuplicatePreview,
    file_bytes: bytes,
    *,
    file_name: str,
    model: settings.ImportModelInput,
    product_id: str,
    sheet_name: str | None,
    rows: list[ImportRowChoice] | tuple[ImportRowChoice, ...],
    confirm_missing_currency: bool,
) -> ImportCommitResult:
    """Import the selected rows of `preview` as ordinary movements, atomically; see the module docstring."""
    # 1. Check the request against the preview the user saw. Nothing is read or written yet.
    _check_same_preview(preview, file_bytes, file_name, product_id, sheet_name)
    selected = _check_row_choices(preview, rows)
    _check_currency_consent(preview, confirm_missing_currency)
    batch_id = secrets.token_hex(16)
    movement_ids = {row.source_row: secrets.token_hex(16) for row, _ in selected}  # known before the INSERTs
    now = storage._utc_timestamp()  # one timestamp for the batch, its movements and plan matches

    # 2. One transaction: recompute and compare first, write after. storage.write checks the revision before calling
    # `operation`, the invariants after it, adds 1 to the revision and commits, or rolls everything back.
    def operation(db: sqlcipher3.Connection) -> None:
        current = _check_preview_is_current(db, preview, file_bytes, model)  # source_row -> row classified now
        _check_categories_exist(db, rows, selected)
        creations, resolved = _resolve_category_creations(preview, selected)
        links = _check_transfer_links(db, rows, selected, current, product_id)  # source_row -> (other id, transfer id)
        plans = _check_plan_matches(db, rows, selected, current, product_id)  # source_row -> planned id
        if creations:
            db.executemany("INSERT INTO categories (id, name, name_key) VALUES (?, ?, ?)",
                           [(identifier, name, storage.name_key_for(name)) for identifier, name in creations.values()])
        db.execute("INSERT INTO import_batches (id, created_at, file_name, file_sha256, sheet_name, created_count)"
                   " VALUES (?, ?, ?, ?, ?, ?)",
                   (batch_id, now, file_name, preview.application.sha256, preview.application.sheet_name,
                    len(selected)))
        db.executemany(
            "INSERT INTO transactions (id, product_id, date, kind, amount_minor, category_id,"
            " category_before_transfer_id, transfer_id, transfer_leg, transfer_peer_leg, transfer_peer_amount_minor,"
            " description, note, bank_category, import_batch_id, source_row, import_key, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            # Written from the rows classified now, in this transaction (equal to the preview's, checked above).
            [_movement_values(movement_ids[row.source_row], current[row.source_row], choice, product_id, batch_id,
                              now, links.get(row.source_row)) for row, choice in resolved])
        # The chosen existing movements become the other sides, one UPDATE each, as in ledger.link_transfer. Their
        # peers (the rows just inserted) exist now; the deferred foreign key is checked at COMMIT anyway. Without links
        # no statement runs, so an ordinary import executes only the batch and movement INSERTs above.
        if links:
            db.executemany(
                "UPDATE transactions SET kind = 'transfer', category_before_transfer_id = category_id,"
                " category_id = NULL, transfer_id = ?, transfer_leg = ?, transfer_peer_leg = ?,"
                " transfer_peer_amount_minor = ?, updated_at = ? WHERE id = ?",
                [_counterpart_values(current[source_row], other_id, transfer_id, now)
                 for source_row, (other_id, transfer_id) in links.items()])
        # Plan matches: only the plan_matches rows; the planned items and the new movements are not updated.
        # Without matches no statement runs. The composite foreign keys (planned item and movement on the same product) are immediate:
        # both rows exist at this point.
        if plans:
            db.executemany(
                "INSERT INTO plan_matches (planned_id, transaction_id, product_id, matched_at) VALUES (?, ?, ?, ?)",
                [(planned_id, movement_ids[source_row], product_id, now) for source_row, planned_id in plans.items()])

    revision = storage.write(connection, preview.revision, operation)
    return ImportCommitResult(batch_id, len(selected), revision)


# Step 1: checks without the database


def _check_same_preview(preview: object, file_bytes: object, file_name: object, product_id: object,
                        sheet_name: object) -> None:
    """The request must name the very file, product and sheet of the preview; otherwise the user's choices refer to
    something else (`data.conflict`)."""
    if not isinstance(preview, ImportDuplicatePreview):
        raise invalid("preview", "must be the ImportDuplicatePreview the choices were made on.")
    if not isinstance(file_bytes, bytes):
        raise invalid("file_bytes", "must be bytes.")
    check_id(product_id, "product_id")
    if sheet_name is not None and not isinstance(sheet_name, str):
        raise invalid("sheet_name", "must be text or None.")
    application = preview.application
    if (hashlib.sha256(file_bytes).hexdigest() != application.sha256 or file_name != application.file_name
            or product_id != preview.product_id or sheet_name != application.sheet_name):
        raise StorageError("data.conflict", "The file, product or sheet is not the one of the preview; nothing was"
                           " written.")


def _check_row_choices(preview: ImportDuplicatePreview,
                       rows: object) -> list[tuple[ClassifiedRow, ImportRowChoice]]:
    """Each choice must be well formed, name a different valid row of the preview and carry exactly the consents its
    class asks for. Returns (preview row, choice) pairs in source order."""
    if not isinstance(rows, (list, tuple)) or not rows:
        raise invalid("rows", "must be a non-empty list of ImportRowChoice.")
    by_source_row = {row.source_row: row for row in preview.rows}
    rows_with_errors = {issue.source_row for issue in preview.application.row_issues}
    chosen: dict[int, ImportRowChoice] = {}
    linked: set[str] = set()  # an existing movement can be the other side of one new row only
    matched: set[str] = set()  # a planned item can be matched by one new row only
    for index, choice in enumerate(rows):
        field = f"rows[{index}]"
        if not isinstance(choice, ImportRowChoice):
            raise invalid(field, "must be an ImportRowChoice.")
        if not is_integer(choice.source_row) or choice.source_row < 1:
            raise invalid(f"{field}.source_row", "must be a positive integer.")
        if choice.create_category_group is not None:
            if type(choice.create_category_group) is not str or choice.category_id is not None:
                raise invalid(f"{field}.create_category_group", "must be an exclusive proposal reference.")
        if choice.category_id is not None:
            check_id(choice.category_id, f"{field}.category_id")
        for flag in ("confirm_possible", "confirm_contended"):
            if type(getattr(choice, flag)) is not bool:
                raise invalid(f"{field}.{flag}", "must be True or False.")
        if choice.link_transaction_id is not None:
            check_id(choice.link_transaction_id, f"{field}.link_transaction_id")
            if choice.link_transaction_id in linked:
                raise invalid(f"{field}.link_transaction_id", "is chosen for two rows; a movement can be the other"
                              " side of one transfer only.")
            linked.add(choice.link_transaction_id)
        _check_plan_choice(choice, field, matched)
        if choice.source_row in chosen:
            raise invalid(f"{field}.source_row", "is selected twice.")
        if choice.source_row in rows_with_errors:
            raise invalid(f"{field}.source_row", "has errors in the file and cannot be imported.")
        row = by_source_row.get(choice.source_row)
        if row is None:
            raise invalid(f"{field}.source_row", "is not a row of the preview.")
        _check_consents(row, choice, field)
        chosen[choice.source_row] = choice
    return [(row, chosen[row.source_row]) for row in preview.rows if row.source_row in chosen]


def _check_consents(row: ClassifiedRow, choice: ImportRowChoice, field: str) -> None:
    """The consent rules for each selected row: which classes need which explicit confirmation."""
    if row.classification == EXISTING:
        raise invalid(f"{field}.source_row", "is already imported (existing) and can never be imported again.")
    needs_possible = row.classification == POSSIBLE
    needs_contended = row.classification == NEW and row.matching_contended
    for flag, needed in (("confirm_possible", needs_possible), ("confirm_contended", needs_contended)):
        given = getattr(choice, flag)
        if needed and not given:
            raise StorageError("import.confirmation_required", f"Row {row.source_row} needs its own {flag}; nothing"
                               " was written.")
        if given and not needed:
            raise invalid(f"{field}.{flag}", "does not apply to this row's class.")


def _check_plan_choice(choice: ImportRowChoice, field: str, matched: set[str]) -> None:
    """Plan match choices, without the database: a well formed planned id, used by one row only and not together
    with a link; the differences consent is a real bool and only on a row that names a planned item."""
    if type(choice.accept_differences) is not bool:
        raise invalid(f"{field}.accept_differences", "must be True or False.")
    if choice.match_planned_id is None:
        if choice.accept_differences:
            raise invalid(f"{field}.accept_differences", "applies only to a row with match_planned_id.")
        return
    check_id(choice.match_planned_id, f"{field}.match_planned_id")
    if choice.link_transaction_id is not None:
        raise invalid(f"{field}.match_planned_id", "cannot be combined with link_transaction_id on the same row.")
    if choice.match_planned_id in matched:
        raise invalid(f"{field}.match_planned_id", "is chosen for two rows; a planned item can be matched once only.")
    matched.add(choice.match_planned_id)


def _check_currency_consent(preview: ImportDuplicatePreview, confirm_missing_currency: object) -> None:
    """A file without currency column is imported only with the explicit consent; the consent cannot
    apply to a file that has one. Currency errors found by `import_mapping` are not affected by this flag."""
    if type(confirm_missing_currency) is not bool:
        raise invalid("confirm_missing_currency", "must be True or False.")
    missing = MISSING_CURRENCY_WARNING in preview.application.warnings
    if missing and not confirm_missing_currency:
        raise StorageError("import.confirmation_required", "The file has no currency column; the import needs"
                           " confirm_missing_currency. Nothing was written.")
    if confirm_missing_currency and not missing:
        raise invalid("confirm_missing_currency", "applies only to a file without currency column.")


# Step 2: inside the write transaction, before the first write


def _check_preview_is_current(db: sqlcipher3.Connection, preview: ImportDuplicatePreview, file_bytes: bytes,
                              model: settings.ImportModelInput) -> dict[int, ClassifiedRow]:
    """Interpret and classify again from the bytes and the current rows; refuse if anything differs from the preview.
    With an unchanged revision nothing can differ, so a difference means the preview was not made from this request
    (another model, an altered object): the choices must not be applied to it. Returns the rows classified now, by
    source row: the values written come from them, not from the caller's preview object."""
    currency = db.execute("SELECT currency_code FROM meta WHERE singleton = 1").fetchone()[0]
    product_type = import_preview._read_product_type(db, preview.product_id)
    application = apply_import_model(file_bytes, file_name=preview.application.file_name, model=model,
                                     profile_currency=currency, sheet_name=preview.application.sheet_name)
    import_preview._check_model_product_type(model, product_type)
    if application != preview.application:
        raise StorageError("data.conflict", "The model reads this file differently from the preview; nothing was"
                           " written.")
    current_rows, _, _ = import_preview._classify_candidates(
        db, preview.product_id, application, rules=import_preview._read_rules(db))
    if type(preview.auto_create_categories) is not bool:
        raise invalid("auto_create_categories", "must be a boolean.")
    current_rows, categories, groups = import_preview._category_proposals(
        db, current_rows, preview.auto_create_categories, application.row_issues)
    if (categories != preview.categories or groups != preview.category_groups or
            [(r.category_group, r.suggested_category_id, r.suggested_creation_group, r.matched_rule_id) for r in current_rows] !=
            [(r.category_group, r.suggested_category_id, r.suggested_creation_group, r.matched_rule_id) for r in preview.rows]):
        raise StorageError("data.conflict", "Category proposals changed; nothing was written.")
    if [_duplicate_facts(row) for row in current_rows] != [_duplicate_facts(row) for row in preview.rows]:
        raise StorageError("data.conflict", "The duplicate classification is no longer the one of the preview;"
                           " nothing was written.")
    return {row.source_row: row for row in current_rows}


def _resolve_category_creations(preview, selected):
    """Validate every requested creation before any INSERT; allocate only categories used by selected rows."""
    allowed = {group.reference: group for group in preview.category_groups}
    creations, resolved = {}, []
    for row, choice in selected:
        reference = choice.create_category_group
        if reference is not None:
            group = allowed.get(reference)
            if (not preview.auto_create_categories or group is None or group.creation_name is None
                    or row.category_group != reference):
                raise invalid("create_category_group", "is not authorized for this row and preview.")
            if reference not in creations:
                creations[reference] = (secrets.token_hex(16), group.creation_name)
            choice = replace(choice, category_id=creations[reference][0], create_category_group=None)
        resolved.append((row, choice))
    return creations, resolved


def _duplicate_facts(row: ClassifiedRow) -> tuple:
    """What the consents depend on. Category proposals and suggestions are not compared: they decide nothing."""
    return (row.source_row, row.import_key, row.classification, row.transaction_id, row.matching_contended,
            row.contended_transaction_ids)


def _check_categories_exist(db: sqlcipher3.Connection, rows, selected: list[tuple[ClassifiedRow, ImportRowChoice]]
                            ) -> None:
    """Each chosen category must exist now, in this transaction (it may have been deleted since the preview only
    with a new revision, which storage.write already refuses; this is the check the decision relies on)."""
    known = {category_id for (category_id,) in db.execute("SELECT id FROM categories")}
    for _, choice in selected:
        if choice.category_id is not None and choice.category_id not in known:
            raise invalid(f"rows[{list(rows).index(choice)}].category_id", "no category has this identifier.")


def _check_transfer_links(db: sqlcipher3.Connection, rows, selected: list[tuple[ClassifiedRow, ImportRowChoice]],
                         current: dict[int, ClassifiedRow], product_id: str) -> dict[int, tuple[str, str]]:
    """Read every chosen existing movement again, in this transaction, and apply the link rules of ledger (the same
    two checks ledger.link_transfer uses, so the two paths cannot drift apart). The imported row itself needs no
    movement check: it is not in the database yet, and an imported row is never a transfer side, never matched to
    a plan and never has a deduction. Returns source_row -> (existing movement id, new transfer id)."""
    links: dict[int, tuple[str, str]] = {}
    for row, choice in selected:
        other_id = choice.link_transaction_id
        if other_id is None:
            continue
        found = db.execute("SELECT product_id, kind, amount_minor, deduction_minor FROM transactions WHERE id = ?",
                           (other_id,)).fetchone()
        if found is None:
            raise invalid(f"rows[{list(rows).index(choice)}].link_transaction_id", "no movement has this identifier.")
        other_product, other_kind, other_amount, other_deduction = found
        who = f"The movement chosen for row {row.source_row}"
        ledger._check_linkable_movement(db, other_id, other_kind, other_deduction, who)
        ledger._check_transfer_pair(other_product, other_amount, product_id, _signed_amount(current[row.source_row]),
                                    amounts_message=f"{who} does not have exactly the opposite amount; nothing was"
                                                    " written.")
        links[row.source_row] = (other_id, secrets.token_hex(16))
    return links


def _check_plan_matches(db: sqlcipher3.Connection, rows, selected: list[tuple[ClassifiedRow, ImportRowChoice]],
                        current: dict[int, ClassifiedRow], product_id: str) -> dict[int, str]:
    """Read every chosen planned item again, in this transaction, and apply the rules of a plan match with the same
    check as plans.match_plan (`plans._check_plan_match`, the only copy): it exists, it is not matched yet, it is on
    the import's product and has the movement's sign; a different date or amount needs the row's
    `accept_differences`. Returns source_row -> planned id."""
    plans: dict[int, str] = {}
    for row, choice in selected:
        planned_id = choice.match_planned_id
        if planned_id is None:
            continue
        movement = current[row.source_row]  # not in the database yet: its values come from the bank row
        plans_module._check_plan_match(db, planned_id, product_id=product_id, signed_amount=_signed_amount(movement),
                                       movement_date=movement.candidate.date,
                                       accept_differences=choice.accept_differences,
                                       field=f"rows[{list(rows).index(choice)}].match_planned_id",
                                       who=f"Row {row.source_row}")
        plans[row.source_row] = planned_id
    return plans


def _signed_amount(row: ClassifiedRow) -> int:
    candidate = row.candidate
    return candidate.amount_minor if candidate.kind == "income" else -candidate.amount_minor


def _movement_values(movement_id: str, row: ClassifiedRow, choice: ImportRowChoice, product_id: str, batch_id: str,
                     now: str, link: tuple[str, str] | None) -> tuple:
    """The INSERT values of one imported movement, in its final state (no later UPDATE: change_count stays 0).
    Linked: the transfer side, with the chosen category remembered and no active category."""
    candidate = row.candidate
    signed_amount = _signed_amount(row)
    if link is None:
        kind, category, remembered, transfer = candidate.kind, choice.category_id, None, (None, None, None, None)
    else:
        leg = "out" if signed_amount < 0 else "in"
        kind, category, remembered = "transfer", None, choice.category_id
        transfer = (link[1], leg, "in" if leg == "out" else "out", -signed_amount)
    return (movement_id, product_id, candidate.date, kind, signed_amount, category, remembered, *transfer,
            candidate.description, candidate.note, candidate.bank_category, batch_id, candidate.source_row,
            row.import_key, now, now)


def _counterpart_values(row: ClassifiedRow, other_id: str, transfer_id: str, now: str) -> tuple:
    """The UPDATE values of the existing movement that becomes the other side: opposite leg, peer = the new row."""
    signed_amount = _signed_amount(row)  # the new row's amount; the existing movement has the opposite one
    other_leg = "in" if signed_amount < 0 else "out"
    return (transfer_id, other_leg, "out" if other_leg == "in" else "in", signed_amount, now, other_id)
