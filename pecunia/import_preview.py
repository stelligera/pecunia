"""Import preview, first part: duplicate classification of a bank file against ONE product.

`preview_import_duplicates(connection, file_bytes, file_name=..., model=..., product_id=..., sheet_name=None)`
interprets the whole file with `import_mapping.apply_import_model` (the safe reading of `import_inspect` and the
model rules of `import_mapping`: nothing is parsed twice) and marks every VALID candidate as:

- `existing`: the same row of the same file is already imported and its movement still exists. The only proof is
  the technical identity, all five together: the batch's `file_sha256` is the SHA-256 of these bytes (not the file
  name), the batch's `sheet_name` is the chosen sheet (`IS`: a CSV batch has NULL), the movement's `source_row` is
  the row, the movement is CURRENTLY on `product_id`, and the movement exists (a batch alone proves nothing). An
  edited movement keeps its identity. Not selectable.
- `possible`: a probable copy found by key counting (below). Not selected; `import_commit` imports it only
  after an explicit confirmation.
- `new`: nothing corresponds. Preselected.

Key counting: for the valid rows that are not `existing`, k = (product_id, date, signed amount in
minor units, normalized description), where only for comparison the description is NFKC-normalized, casefolded,
and its whitespace runs collapsed to one space and trimmed (`normalize_description`). Category, bank category and
note are not part of k; the sign is (an Income of 25 is not an Expense of 25); `kind` is not (a transfer side has a
date, a signed amount and a description too). The movements compared are those of `product_id` with a date in the
range of these rows (index `transactions_product_date`), minus the movements already proved `existing`. A movement
matches k by its CURRENT values or by its stored `import_key` (k at import time, useful after an edit), and it
justifies at most ONE row. Rows are served in source order; each takes the first free movement matching its key,
preferring a match on current values, then the smaller movement id. For a key with n_file rows and n_db free
movements this gives `possible` to the first min(n_file, n_db) rows and `new` to the others. When two keys compete
for the same movement (current values match one key, `import_key` another), the earlier row wins: simple,
deterministic, never counted twice, and `key_counts` shows the key that got fewer movements than it matched.

`import_key(...)` is the one encoding of k, for this preview and for `import_commit` (which stores it
on every imported movement): SHA-256, as 64 lowercase hex digits, of the UTF-8 bytes of the compact JSON array
`[product_id, date, signed_amount_minor, normalized_description]`
(`json.dumps(..., ensure_ascii=False, separators=(",", ":"))`): typed fields, no ambiguous concatenation.

All reads, the data revision included, run in one read transaction (BEGIN, only SELECT, ROLLBACK): one consistent
snapshot, nothing written, no transaction left open after success or error. The profile currency is read from the
profile itself in that snapshot (it is immutable). The result is recomputed from the current data at every call and
authorizes nothing: import/commit must classify again inside its own transaction. No preview id, file id, token,
cache or table.

Further checks and proposals, in the same snapshot:
- Model type: when `model.product_type` is set it must equal the CURRENT `products.type` of `product_id`
  (`data.invalid` on `model.product_type`); None means every product type.
- Contended rows: a row left `new` because the movements matching its key were all taken by rows of OTHER keys is
  not preselected (`matching_contended`, `needs_confirmation`); the ordinary surplus of one key (two equal rows, one
  movement) stays `new` and preselected. No fourth class, no global assignment algorithm.
- Category proposal: the rules by `position`, first match wins, "the description contains the rule text" after
  `normalize_rule_text` (NFKD, marks removed, casefold) on both. Only for `possible` and `new` rows; the bank
  category and note do not match rules. A match on an existing category name, used when no rule matches, and the
  optional proposals to create categories are applied afterwards in the same snapshot; nothing is written.

Suggestions (information only, for `possible` and `new` rows, contended ones included; classes, selections,
contentions, categories and counts are not changed):
- `transfer_suggestions`: existing Income/Expense movements on ANOTHER product with exactly the opposite amount, a
  date within 3 calendar days (both ends included), no deduction and no plan match: the movements
  `ledger.link_transfer` would accept as the other side. Not between two rows of the file.
- `plan_suggestions`: unmatched planned items of the same product with the same sign, within 10 days and with
  10 * |difference| <= |planned amount| (integers only). `has_differences` when date or amount differ: matching
  them then needs `accept_differences`.
- The thresholds only select suggestions; they do not limit the manual operations. Nothing is preselected or
  reserved: one movement or planned item may be suggested for several rows, and one row may get several transfer
  and plan suggestions, shown as alternatives. `import_commit` reads them again in its own transaction.

Errors: `data.invalid` (`product_id` malformed or unknown; `model.product_type` not the product's type; file, model
or sheet errors of `import_mapping`), `import.unreadable`, `import.limits`, `import.currency_mismatch`,
`import.currency_column_dates`, `profile.damaged` (a rule without its category: only in a damaged profile),
`internal` (a transaction is already open on the connection). Row problems stay in `application.row_issues`; no
message repeats bank data.
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
from collections import deque
from dataclasses import dataclass, replace
from datetime import date as calendar_date, timedelta

import sqlcipher3

from pecunia import settings, storage
from pecunia._validation import check_id, invalid, is_integer
from pecunia.import_mapping import ModelApplication, MovementCandidate, apply_import_model
from pecunia.storage import StorageError

EXISTING, POSSIBLE, NEW = "existing", "possible", "new"
MATCHED_BY_FILE_ROW, MATCHED_BY_CURRENT_VALUES, MATCHED_BY_IMPORT_KEY = "file_row", "current_values", "import_key"
TRANSFER_SUGGESTION_DAYS = 3  # search window for suggestions only; manual links accept any dates
PLAN_SUGGESTION_DAYS = 10  # search window for suggestions only; manual matches accept any dates
PLAN_SUGGESTION_PERCENT = 10  # |row - planned| <= 10 % of |planned|, computed on integers


@dataclass(frozen=True)
class TransferSuggestion:
    """An existing Income/Expense on ANOTHER product that could be the other side of a transfer with this row.
    Information only: nothing is linked, reserved or selected. `import_commit` reads it again and checks it
    inside its transaction."""

    transaction_id: str
    product_id: str
    date: str
    amount_minor: int  # signed: exactly the opposite of the row's amount
    days_apart: int  # its date minus the row's date, from -3 to 3


@dataclass(frozen=True)
class PlanSuggestion:
    """An unmatched planned item of the same product and sign that this row could resolve. Information
    only. `has_differences` (date or amount not equal, even by one day or one unit) means that matching them
    needs the explicit `accept_differences`: being within the search thresholds is no consent."""

    planned_id: str
    date: str
    amount_minor: int  # signed planned amount, same sign as the row
    days_apart: int  # planned date minus the row's date, from -10 to 10
    amount_difference_minor: int  # |row amount| - |planned amount|
    has_differences: bool


@dataclass(frozen=True)
class ClassifiedRow:
    """One valid candidate and its class. `transaction_id` is the movement that justifies `existing` or `possible`
    (None for `new`); `matched_by` says how. `selected`, `selectable` and `needs_confirmation` are the suggested
    defaults for the interface; nothing is decided here.

    `matching_contended`: the row is `new` only because every free movement matching its key was taken by a
    row of ANOTHER key (a movement matches one key by its current values and another by its `import_key`). Such a
    row is not preselected and `needs_confirmation` is True; `contended_transaction_ids` lists those movements for
    review (they justify no match: `transaction_id` stays None). `import_commit` recomputes this and requires
    `confirm_contended` for such a row.

    `suggested_category_id` / `matched_rule_id`: the category proposed by the first matching rule, for
    `possible` and `new` rows only, falling back to an existing category with a matching name when no rule
    matches. `matched_rule_id` stays None for that fallback. Proposed new categories and groups are referred to by
    temporary references of this preview, never by stored ids.
    A proposal: nothing is written."""

    source_row: int
    candidate: MovementCandidate
    import_key: str
    classification: str
    transaction_id: str | None
    matched_by: str | None
    selected: bool
    selectable: bool
    needs_confirmation: bool
    matching_contended: bool
    contended_transaction_ids: tuple[str, ...]
    suggested_category_id: str | None
    matched_rule_id: str | None
    transfer_suggestions: tuple[TransferSuggestion, ...] = ()  # possible and new rows only
    plan_suggestions: tuple[PlanSuggestion, ...] = ()  # possible and new rows only
    category_group: str | None = None
    suggested_creation_group: str | None = None


@dataclass(frozen=True)
class KeyCount:
    """Occurrences of one key k among the rows that are not `existing`: `file_count` rows, `database_count` free
    movements matching k (current values or `import_key`, each once), `possible_count` rows that got a movement.
    Listed only when `file_count != database_count` or a competing key took a movement. A contended movement is
    counted in `database_count` of every key it matches but used by one row only, so the sum of `possible_count`
    never exceeds the number of distinct movements."""

    import_key: str
    first_source_row: int
    file_count: int
    database_count: int
    possible_count: int


@dataclass(frozen=True)
class BankCategoryGroup:
    """Transient reference, never a category ID. Names and membership come only from the original file."""

    reference: str
    variants: tuple[str, ...]
    count: int
    existing_category_id: str | None
    creation_name: str | None
    invalid_name: bool


@dataclass(frozen=True)
class ImportDuplicatePreview:
    """Result of `preview_import_duplicates`. `application` is the full `import_mapping` result (file, sheet,
    sha256 of the original bytes, columns, candidates, row issues, warnings, empty rows); `rows` classifies its
    candidates in source order; `revision` was read in the same snapshot as the movements."""

    product_id: str
    revision: int
    application: ModelApplication
    rows: tuple[ClassifiedRow, ...]
    key_counts: tuple[KeyCount, ...]
    existing_count: int
    possible_count: int
    new_count: int
    invalid_row_count: int  # distinct source rows with at least one issue
    has_importable_rows: bool  # at least one possible or new row
    contended_row_count: int  # new rows with matching_contended, included in new_count
    auto_create_categories: bool = False
    categories: tuple[tuple[str, str], ...] = ()
    category_groups: tuple[BankCategoryGroup, ...] = ()


def normalize_description(text: str) -> str:
    """The description as compared, never as stored: NFKC, casefold, whitespace runs collapsed, outer spaces removed."""
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def normalize_rule_text(text: str) -> str:
    """Text as compared by the classification rules: NFKD, combining marks (Unicode category M)
    removed, casefold. Spaces and punctuation are kept: a rule matches when its text is CONTAINED in the
    description."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(char for char in decomposed if not unicodedata.category(char).startswith("M")).casefold()


def import_key(product_id: str, date: str, signed_amount_minor: int, description: str) -> str:
    """SHA-256 (hex) of the canonical JSON of k = [product_id, date, signed amount, normalized description]."""
    if not is_integer(signed_amount_minor) or not isinstance(description, str):
        raise invalid("import_key", "needs an integer amount and a text description.")
    text = json.dumps([product_id, date, signed_amount_minor, normalize_description(description)],
                      ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def preview_import_duplicates(
    connection: sqlcipher3.Connection,
    file_bytes: bytes,
    *,
    file_name: str,
    model: settings.ImportModelInput,
    product_id: str,
    sheet_name: str | None = None,
    auto_create_categories: bool = False,
) -> ImportDuplicatePreview:
    """Classify the bank file's valid rows as existing / possible / new for `product_id`; see the module docstring."""
    # 1. Check what needs no database. The file and the model are checked by `import_mapping` inside the snapshot.
    check_id(product_id, "product_id")
    if type(auto_create_categories) is not bool:
        raise invalid("auto_create_categories", "must be a boolean.")
    if connection.in_transaction:
        raise StorageError("internal", "A transaction is already open on this connection.")

    # 2. One read snapshot for everything: the revision, the product, the currency and the movements.
    connection.execute("BEGIN")
    try:
        return _read_preview(connection, file_bytes, file_name, model, product_id, sheet_name, auto_create_categories)
    finally:
        if connection.in_transaction:
            connection.execute("ROLLBACK")  # nothing was written: this only ends the snapshot


def _read_preview(db, file_bytes, file_name, model, product_id, sheet_name, auto_create_categories=False) -> ImportDuplicatePreview:
    revision, currency = db.execute("SELECT data_revision, currency_code FROM meta WHERE singleton = 1").fetchone()
    product_type = _read_product_type(db, product_id)
    application = apply_import_model(file_bytes, file_name=file_name, model=model, profile_currency=currency,
                                     sheet_name=sheet_name)  # also checks the model itself (settings rules)
    _check_model_product_type(model, product_type)
    rules = _read_rules(db)
    classified, key_counts, contended_count = _classify_candidates(db, product_id, application, rules)

    # Suggestions, information only, for the rows that may be imported. Two indexed reads in this snapshot,
    # then dictionary lookups: no query per row. Classes, selections, contentions and categories stay as they are.
    eligible = [row for row in classified if row.classification != EXISTING]
    counterparts = _read_transfer_counterparts(db, product_id, eligible)
    planned = _read_unmatched_plans(db, product_id, eligible)
    classified = tuple(row if row.classification == EXISTING else replace(
        row, transfer_suggestions=_transfer_suggestions(row.candidate, counterparts),
        plan_suggestions=_plan_suggestions(row.candidate, planned)) for row in classified)

    classified, categories, groups = _category_proposals(db, classified, auto_create_categories, application.row_issues)
    counts = {name: sum(1 for row in classified if row.classification == name) for name in (EXISTING, POSSIBLE, NEW)}
    return ImportDuplicatePreview(product_id, revision, application, classified, key_counts, counts[EXISTING],
                                  counts[POSSIBLE], counts[NEW], len({i.source_row for i in application.row_issues}),
                                  counts[POSSIBLE] + counts[NEW] > 0, contended_count,
                                  auto_create_categories, categories, groups)


def _category_proposals(db, rows, auto_create, row_issues):
    """One category read and linear grouping; native name validation is the sole identity authority.

    Invalid personal names keep their exact bank text in a separate key domain. Neither an
    invalid name nor an unselected proposal is inserted here. First source appearance chooses
    the normalized display name; original bank_category and variants remain untouched.
    """
    categories = tuple(db.execute("SELECT id, name FROM categories ORDER BY name_key, id"))
    existing = {storage.name_key_for(name): identifier for identifier, name in categories}
    invalid_rows = {issue.source_row for issue in row_issues}
    groups, membership = {}, {}
    for row in rows:
        raw = row.candidate.bank_category
        if row.classification == EXISTING or row.source_row in invalid_rows or not raw:
            continue
        try:
            name = settings._check_name(raw, "bank_category")
        except StorageError as error:
            if error.code != "data.invalid":
                raise
            key, name = ("invalid", raw), None
        else:
            key = ("valid", storage.name_key_for(name))
        if key not in groups:
            identifier = existing.get(key[1]) if name is not None else None
            groups[key] = dict(reference=str(row.source_row), variants={}, count=0,
                               existing_category_id=identifier, invalid_name=name is None,
                               creation_name=name if auto_create and name is not None and identifier is None else None)
        group = groups[key]
        group["variants"][raw] = None
        group["count"] += 1
        membership[row.source_row] = group
    decorated = []
    for row in rows:
        group = membership.get(row.source_row)
        if group is None:
            decorated.append(row)
            continue
        proposed = row.suggested_category_id or group["existing_category_id"]
        decorated.append(replace(row, category_group=group["reference"], suggested_category_id=proposed,
                                 suggested_creation_group=group["reference"] if not proposed and group["creation_name"] else None))
    frozen_groups = tuple(BankCategoryGroup(**{**group, "variants": tuple(group["variants"])}) for group in groups.values())
    return tuple(decorated), categories, frozen_groups


def _read_product_type(db, product_id: str) -> str:
    """The CURRENT type of the product (also used by import_commit inside its write transaction)."""
    product = db.execute("SELECT type FROM products WHERE id = ?", (product_id,)).fetchone()
    if product is None:
        raise invalid("product_id", "no product has this identifier.")
    return product[0]


def _check_model_product_type(model: settings.ImportModelInput, product_type: str) -> None:
    """A model made for one product type applies only to products of that type NOW (None = every type)."""
    if model.product_type is not None and model.product_type != product_type:
        raise invalid("model.product_type", "is not the current type of the selected product; nothing was"
                                            " classified.")


def _classify_candidates(db, product_id: str, application: ModelApplication, rules: list[tuple[str, str, str]]
                         ) -> tuple[tuple[ClassifiedRow, ...], tuple[KeyCount, ...], int]:
    """The duplicate classification (steps 1-2, key counts, contention, category proposals) of `application`'s
    candidates, inside a transaction opened by the CALLER: the preview's read snapshot, or the write transaction of
    import_commit, which must classify again before writing. No suggestion is computed here.
    Returns the rows in source order, the key counts and the number of contended rows."""
    candidates = application.candidates
    keys = [import_key(product_id, c.date, _signed_amount(c), c.description) for c in candidates]

    # Step 1: technical identity. Every movement of this product imported from these bytes and this sheet.
    identity: dict[int, list[str]] = {}
    for movement_id, source_row in db.execute(
            "SELECT t.id, t.source_row FROM import_batches AS b JOIN transactions AS t ON t.import_batch_id = b.id"
            " WHERE b.file_sha256 = ? AND b.sheet_name IS ? AND t.product_id = ? ORDER BY t.id",
            (application.sha256, application.sheet_name, product_id)):
        identity.setdefault(source_row, []).append(movement_id)
    matches: dict[int, tuple[str, str, str]] = {}  # candidate index -> (class, movement id, matched by)
    taken: set[str] = set()  # movements that cannot justify another row
    for index, candidate in enumerate(candidates):
        if candidate.source_row in identity:
            ids = identity[candidate.source_row]  # normally one; all of them are copies of this same bank row
            matches[index] = (EXISTING, ids[0], MATCHED_BY_FILE_ROW)
            taken.update(ids)

    # Step 2: key counting over the other valid rows, against one indexed read of the product's date range.
    pending = [index for index in range(len(candidates)) if index not in matches]
    by_current: dict[str, deque[str]] = {}
    by_import_key: dict[str, deque[str]] = {}
    matching: dict[str, set[str]] = {}  # key -> free movements matching it, fixed before any is taken
    if pending:
        first_day = min(candidates[i].date for i in pending)
        last_day = max(candidates[i].date for i in pending)
        for movement_id, day, amount, description, stored_key in db.execute(
                "SELECT id, date, amount_minor, description, import_key FROM transactions"
                " WHERE product_id = ? AND date BETWEEN ? AND ? ORDER BY id", (product_id, first_day, last_day)):
            if movement_id in taken:
                continue
            current = import_key(product_id, day, amount, description)
            by_current.setdefault(current, deque()).append(movement_id)
            matching.setdefault(current, set()).add(movement_id)
            if stored_key is not None and stored_key != current:  # equal keys: one match, counted once
                by_import_key.setdefault(stored_key, deque()).append(movement_id)
                matching.setdefault(stored_key, set()).add(movement_id)
    for index in pending:  # source order
        for queue, matched_by in ((by_current.get(keys[index]), MATCHED_BY_CURRENT_VALUES),
                                  (by_import_key.get(keys[index]), MATCHED_BY_IMPORT_KEY)):
            movement_id = _take_free(queue, taken)
            if movement_id is not None:
                matches[index] = (POSSIBLE, movement_id, matched_by)
                break

    # Counts per key, for the rows that are not existing.
    key_counts = _count_pending_keys(keys, pending, matches, matching, candidates)

    # Contention: a row left without a movement although one matching its key went to a row of another key.
    owner_key = {matches[i][1]: keys[i] for i in pending if i in matches}
    contended: dict[int, tuple[str, ...]] = {}
    for index in pending:
        if index not in matches:
            others = sorted(m for m in matching.get(keys[index], ()) if owner_key.get(m, keys[index]) != keys[index])
            if others:
                contended[index] = tuple(others)

    classified = tuple(_classified(candidate, keys[index], matches.get(index), contended.get(index, ()), rules)
                       for index, candidate in enumerate(candidates))
    return classified, tuple(key_counts), len(contended)


def _count_pending_keys(keys, pending, matches, matching, candidates):
    """Count the same pending population once, retaining first source appearance.

    Kept separate from assignment: counting must never consume another match or
    change tie-breaks. Dict insertion order supplies the original output order.
    """
    counts = {}
    for index in pending:
        entry = counts.setdefault(keys[index], [index, 0, 0])
        entry[1] += 1
        entry[2] += int(index in matches)
    result = []
    for key, (first, total, possible) in counts.items():
        available = len(matching.get(key, ()))
        if total != available or possible != min(total, available):
            result.append(KeyCount(key, candidates[first].source_row, total, available, possible))
    return result


def _read_rules(db) -> list[tuple[str, str, str]]:
    """(normalized text, rule id, category id) by position. A rule whose category is missing can exist only in a
    damaged profile (the schema cascades the deletion): refused rather than proposing an invalid reference. A text
    that normalizes to "" (e.g. only combining marks) would be contained in every description: it matches
    nothing."""
    rules = []
    for rule_id, pattern, category_id, found in db.execute(
            "SELECT r.id, r.pattern, r.category_id, c.id FROM rules AS r LEFT JOIN categories AS c"
            " ON c.id = r.category_id ORDER BY r.position"):
        if found is None:
            raise StorageError("profile.damaged", "A classification rule refers to a missing category; nothing was"
                               " proposed.")
        text = normalize_rule_text(pattern)
        if text:
            rules.append((text, rule_id, category_id))
    return rules


def _signed_amount(candidate: MovementCandidate) -> int:
    return candidate.amount_minor if candidate.kind == "income" else -candidate.amount_minor


def _take_free(queue: deque[str] | None, taken: set[str]) -> str | None:
    """The first movement of `queue` not taken yet, now taken. Taken ones are dropped: each is looked at once."""
    while queue:
        movement_id = queue.popleft()
        if movement_id not in taken:
            taken.add(movement_id)
            return movement_id
    return None


def _classified(candidate: MovementCandidate, key: str, match: tuple[str, str, str] | None,
                contended: tuple[str, ...], rules: list[tuple[str, str, str]]) -> ClassifiedRow:
    row = candidate.source_row
    if match is not None and match[0] == EXISTING:  # not imported again: no proposal, nothing to apply
        return ClassifiedRow(row, candidate, key, EXISTING, match[1], match[2], False, False, False, False, (), None, None)
    category_id, rule_id = _suggested_category(candidate.description, rules)
    if match is not None:
        return ClassifiedRow(row, candidate, key, POSSIBLE, match[1], match[2], False, True, True, False, (),
                             category_id, rule_id)
    if contended:  # not preselected: the absence of a match is not certain
        return ClassifiedRow(row, candidate, key, NEW, None, None, False, True, True, True, contended, category_id,
                             rule_id)
    return ClassifiedRow(row, candidate, key, NEW, None, None, True, True, False, False, (), category_id, rule_id)


def _suggested_category(description: str, rules: list[tuple[str, str, str]]) -> tuple[str | None, str | None]:
    """The first rule (by position) whose normalized text is contained in the normalized description."""
    text = normalize_rule_text(description)
    for pattern, rule_id, category_id in rules:
        if pattern in text:
            return category_id, rule_id
    return None, None


def _shift(day: str, offset: int) -> str:
    return (calendar_date.fromisoformat(day) + timedelta(days=offset)).isoformat()


def _read_transfer_counterparts(db, product_id: str, rows: list[ClassifiedRow]) -> dict[tuple[int, str], list[str]]:
    """(signed amount, date) -> [(movement id, product id)] of the movements that `ledger.link_transfer` would accept
    as the other side: Income/Expense (not already a transfer side), no deduction, no plan match, another product.
    Only the dates within 3 days of the rows are read (index `transactions_date`)."""
    if not rows:
        return {}
    first = _shift(min(row.candidate.date for row in rows), -TRANSFER_SUGGESTION_DAYS)
    last = _shift(max(row.candidate.date for row in rows), TRANSFER_SUGGESTION_DAYS)
    index: dict[tuple[int, str], list[str]] = {}
    for movement_id, other_product, day, amount in db.execute(
            "SELECT t.id, t.product_id, t.date, t.amount_minor FROM transactions AS t"
            " WHERE t.date BETWEEN ? AND ? AND t.product_id <> ? AND t.kind IN ('income', 'expense')"
            " AND t.deduction_minor IS NULL"
            " AND NOT EXISTS (SELECT 1 FROM plan_matches AS m WHERE m.transaction_id = t.id)",
            (first, last, product_id)):
        index.setdefault((amount, day), []).append((movement_id, other_product))
    return index


def _transfer_suggestions(candidate: MovementCandidate, index) -> tuple[TransferSuggestion, ...]:
    """Exactly opposite amount, date within 3 days (both ends included); nearest day first, then movement id."""
    amount = -_signed_amount(candidate)
    found = []
    for offset in range(-TRANSFER_SUGGESTION_DAYS, TRANSFER_SUGGESTION_DAYS + 1):
        day = _shift(candidate.date, offset)
        for movement_id, other_product in index.get((amount, day), ()):
            found.append(TransferSuggestion(movement_id, other_product, day, amount, offset))
    return tuple(sorted(found, key=lambda s: (abs(s.days_apart), s.transaction_id)))


def _read_unmatched_plans(db, product_id: str, rows: list[ClassifiedRow]) -> dict[str, list[tuple[str, int]]]:
    """date -> [(planned id, signed amount)] of the planned items of `product_id` without a plan match, within 10
    days of the rows (index `planned_date`). Expired items are included: a suggestion does not depend on today."""
    if not rows:
        return {}
    first = _shift(min(row.candidate.date for row in rows), -PLAN_SUGGESTION_DAYS)
    last = _shift(max(row.candidate.date for row in rows), PLAN_SUGGESTION_DAYS)
    index: dict[str, list[tuple[str, int]]] = {}
    for planned_id, day, amount in db.execute(
            "SELECT p.id, p.date, p.amount_minor FROM planned AS p WHERE p.product_id = ? AND p.date BETWEEN ? AND ?"
            " AND NOT EXISTS (SELECT 1 FROM plan_matches AS m WHERE m.planned_id = p.id)",
            (product_id, first, last)):
        index.setdefault(day, []).append((planned_id, amount))
    return index


def _plan_suggestions(candidate: MovementCandidate, index) -> tuple[PlanSuggestion, ...]:
    """Same sign, date within 10 days, 10 * |difference| <= |planned| (integers, no rounding); nearest day first,
    then the smaller amount difference, then planned id."""
    amount = _signed_amount(candidate)
    found = []
    for offset in range(-PLAN_SUGGESTION_DAYS, PLAN_SUGGESTION_DAYS + 1):
        day = _shift(candidate.date, offset)
        for planned_id, planned_amount in index.get(day, ()):
            difference = abs(amount) - abs(planned_amount)
            if (planned_amount > 0) == (amount > 0) and 100 * abs(difference) <= PLAN_SUGGESTION_PERCENT * abs(planned_amount):
                found.append(PlanSuggestion(planned_id, day, planned_amount, offset, difference,
                                            offset != 0 or difference != 0))
    return tuple(sorted(found, key=lambda s: (abs(s.days_apart), abs(s.amount_difference_minor), s.planned_id)))
