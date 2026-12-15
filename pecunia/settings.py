"""Accounting settings of one open profile: `settings/save`.

The caller passes the session connection of the open profile, which exists only under the instance lock. Movements
are written by `ledger.py`.

`save_settings` is the internal form of `settings/save`: product groups, products (opening
balance and savings goal included), categories, classification rules and import models.
Only the saved configuration of an import model lives here: reading and importing a file is not implemented.
`read_settings` reads all of it back in one read-only snapshot, with the same types `save_settings` takes.

    revision = save_settings(connection, revision, product_layout=ProductLayout(
        groups=[], ungrouped_products=[ProductInput(name="Checking", type="checking")], ungrouped_position=0))

How it stays safe:

- Every input is checked in Python first, without touching the database. Wrong types are refused, never converted.
- The write itself runs inside `storage.write`: BEGIN IMMEDIATE -> the revision must still be the
  one the caller read, otherwise `data.conflict` -> our statements -> invariants I1-I4 -> revision + 1 -> COMMIT.
  Any error rolls back everything.
- The schema CHECK and UNIQUE constraints stay as a second safety net: the checks below make a wrong input fail
  with a clear `data.invalid` before SQL is reached.

Errors are `StorageError` with these codes (`data.invalid`, `data.conflict`, `product.in_use` as
`ProductInUseError`). For `data.invalid` the message names the field; it never repeats the value.

Layout of this file: (1) the input types, `save_settings` and `read_settings`, (2) the steps run inside the save
transaction, (3) its input checks. The checks shared with `ledger.py` (revision, identifiers, dates, valid
Unicode text, largest amount, error helper) are in `_validation.py`.
"""

from __future__ import annotations

import json
import secrets
import unicodedata
from dataclasses import dataclass, replace
from datetime import date as calendar_date

import sqlcipher3

from pecunia import ledger
from pecunia import storage
from pecunia._validation import (
    AMOUNT_MAX_MINOR, check_date, check_id, check_revision, check_text, invalid, is_integer,
)
from pecunia.storage import StorageError

PRODUCT_TYPES = ("checking", "prepaid_card", "wallet", "cash")  # schema CHECK
SAVINGS_MODES = ("none", "percentage", "fixed")  # schema CHECK
SAVINGS_BPS_MAX = 10_000  # 100.00 % in basis points (schema CHECK)
NAME_MAX_LENGTH = 80  # characters after NFC and strip (schema CHECK; same rule as profile names)
RULE_PATTERN_MAX_LENGTH = 200  # characters (schema CHECK)
# Import models (the same limits as the interface's validator `portableModel`).
IMPORT_MODELS_MAX = 200  # models per profile
MODEL_COLUMNS = ("date", "amount", "income", "expense", "category", "note")  # keys of ImportModelInput.columns
AMOUNT_MODES = ("signed", "split")  # the stored grammar: also the only modes Pecunia 1.0.0 reads
# Amount modes for the import in progress only, never saved or exchanged. Pecunia 1.0.0 refuses a stored model with
# an amount mode it does not know (the whole profile then reads as `profile.damaged`) and a portable model file with
# one, so these modes stay out of `import_models.definition` and of the version 1 exchange format.
CURRENT_IMPORT_AMOUNT_MODES = ("split_negative_expense",)  # income positive, expense negative, in separate columns
DELIMITERS = ("auto", ";", ",", "\t")  # "\t" is the tab character itself
DECIMALS = ("auto", "comma", "dot")
DATE_FORMATS = ("auto", "dmy", "mdy", "ymd")
MODEL_TEXT_MAX_LENGTH = 512  # characters (code points) of one bank header or sheet name, as stored
MODEL_TEXT_LIST_MAX = 64  # headers or sheet names in one list
HEADER_ROW_MAX = 10_000
MODEL_DEFINITION_MAX_LENGTH = 65_536  # characters of the stored JSON (schema CHECK length(definition) <= 65536)


@dataclass(frozen=True, kw_only=True)
class ProductInput:
    """Desired state of one product. `id=None` creates it; a known `id` keeps the product and replaces its fields.

    The defaults are the schema defaults: no opening balance, no savings goal. `opening_date` and
    `opening_balance_minor` go together. Savings goal: mode "none" needs both values at 0,
    "percentage" needs `savings_bps` 1-10000 and `savings_fixed_minor` 0, "fixed" needs `savings_fixed_minor`
    1-10^13 and `savings_bps` 0. The type may change after creation.
    """

    id: str | None = None
    name: str
    type: str
    opening_date: str | None = None
    opening_balance_minor: int | None = None
    savings_mode: str = "none"
    savings_bps: int = 0
    savings_fixed_minor: int = 0


@dataclass(frozen=True, kw_only=True)
class GroupInput:
    """Desired state of one group and of its products, in display order (a list; a tuple is accepted too)."""

    id: str | None = None
    name: str
    products: list[ProductInput]


@dataclass(frozen=True, kw_only=True)
class ProductLayout:
    """The complete desired layout of groups and products. Every field is required on purpose: a forgotten list
    would otherwise mean "delete everything in it".

    Order of `groups` = group order; order of each product list = product order. `ungrouped_position` places the
    block of products without a group among the groups: 0 = before the first group, len(groups) = after the last.
    """

    groups: list[GroupInput]
    ungrouped_products: list[ProductInput]
    ungrouped_position: int


@dataclass(frozen=True, kw_only=True)
class CategoryInput:
    """Desired state of one category. Categories have no position: they are listed alphabetically.
    "To classify" is not a category: it is a movement without one (`category_id` NULL)."""

    id: str | None = None
    name: str


@dataclass(frozen=True, kw_only=True)
class RuleInput:
    """Desired state of one classification rule: "the description contains `pattern`" proposes
    `category_id`. The order of the rules list is the priority: the first rule that matches wins.

    `pattern` is stored normalized (see `_normalized_rule_pattern`): outer white space removed, then
    Unicode NFC; case, accents, inner spaces and punctuation are kept. The comparison without case and accents
    happens when rules are applied (`import_preview.normalize_rule_text`). `category_id` must be an existing category that this
    same save does not delete; a category created in the same save has no id yet, so it cannot be used.
    """

    id: str | None = None
    pattern: str
    category_id: str


@dataclass(frozen=True, kw_only=True)
class ImportModelInput:
    """Desired state of one import model: how to read a bank's CSV/XLSX file.

    Only `id` and `product_type` are optional; every configuration field must be given (no invented default).
    - `name`: checked like a category name (NFC, outer white space removed, 1-80 characters, unique without case).
    - `product_type`: None = the model fits every product; otherwise one of PRODUCT_TYPES (a type, not a product).
    - `columns`: bank header of each mapped column; keys from MODEL_COLUMNS. `date` is required; `amount_mode`
      "signed" needs `amount`, "split" (and "split_negative_expense") needs `income` or `expense`. `category` is the
      bank's category column, not a Pecunia category.
    - `description_headers` (1-64), `currency_headers` (0-64: the currency column is optional), `sheet_names` (0-64).
    - `header_row`: None, or the row of the headers, 1-10000.
    - `amount_mode`, `delimiter`, `decimal`, `date_format`: one of AMOUNT_MODES, DELIMITERS, DECIMALS, DATE_FORMATS.
      A model for the import in progress (not saved) may also use one of CURRENT_IMPORT_AMOUNT_MODES.

    Bank headers and sheet names are stored EXACTLY as given: " Data" and "Data" may be different
    headers of a real file, so no strip, NFC or case change. How the importer compares them is not decided here.
    There is no `format_version`: the version belongs to the JSON exchange envelope, not to a model.
    """

    id: str | None = None
    name: str
    product_type: str | None = None
    columns: dict[str, str]
    description_headers: list[str]
    currency_headers: list[str]
    sheet_names: list[str]
    header_row: int | None
    amount_mode: str
    delimiter: str
    decimal: str
    date_format: str


class ProductInUseError(StorageError):
    """`product.in_use`: a product left out of the layout still has movements or planned items.

    The two counts are attributes, so a caller can show them. They are read in the same transaction that refuses.
    """

    def __init__(self, product_id: str, movement_count: int, forecast_count: int) -> None:
        super().__init__(
            "product.in_use",
            f"Product {product_id} has {movement_count} movement(s) and {forecast_count} planned item(s);"
            " it cannot be deleted. Nothing was written.",
        )
        self.product_id = product_id
        self.movement_count = movement_count
        self.forecast_count = forecast_count


def save_settings(
    connection: sqlcipher3.Connection,
    expected_revision: int,
    *,
    product_layout: ProductLayout | None = None,
    categories: list[CategoryInput] | None = None,
    rules: list[RuleInput] | None = None,
    import_models: list[ImportModelInput] | None = None,
) -> int:
    """Save the sections given, in one transaction, and return the new data revision.

    - A section left as None is not touched. A section given is the complete desired state of that section:
      objects without `id` are created (the engine chooses the id), objects with a known `id` are updated and keep
      it, existing objects missing from the section are deleted. An empty list empties the section.
    - A product to delete that has movements or planned items stops the whole save with `ProductInUseError`.
    - Deleting a category is allowed: its movements and planned items become "To classify" and its rules are
      deleted, by the schema's ON DELETE actions. This is the one change a save makes outside the
      sections it was given: with `rules=None`, the rules of a deleted category still go.
    - Import models have no position (they are listed alphabetically) and nothing refers to them: deleting one
      never touches movements, import batches or the other sections.
    - At least one section is required: an empty request is refused before any write.

    New identifiers are not returned: like the GUI, the caller reads them back after the save.
    """
    # 1. Check the input. Nothing is read or written yet.
    check_revision(expected_revision)
    layout, wanted_categories, wanted_rules, wanted_models = _check_settings_sections(
        product_layout, categories, rules, import_models)

    # 2. Write in one transaction; storage.write checks the revision, the invariants and commits.
    # Rules are written before categories: a rule moved from category A to B is updated first, so deleting A
    # afterwards (ON DELETE CASCADE) only removes rules that this save does not keep.
    def operation(db: sqlcipher3.Connection) -> None:
        if layout is not None:
            _replace_product_layout(db, layout)
        if wanted_rules is not None:
            kept_categories = None if wanted_categories is None else {c.id for c in wanted_categories if c.id}
            _replace_rules(db, wanted_rules, kept_categories)
        if wanted_categories is not None:
            _replace_categories(db, wanted_categories)
        if wanted_models is not None:  # independent of the other sections; last only by convention
            _replace_import_models(db, wanted_models)

    return storage.write(connection, expected_revision, operation)


MIN_LOCK_MINUTES = 5
MAX_LOCK_MINUTES = 240  # must match the schema CHECK of meta.lock_minutes


def valid_lock_minutes(value: object) -> bool:
    """The stored and API domain: whole minutes; bool is not a number of minutes."""
    return type(value) is int and MIN_LOCK_MINUTES <= value <= MAX_LOCK_MINUTES


def save_lock_minutes(connection: sqlcipher3.Connection, expected_revision: int, lock_minutes: int) -> int:
    """Save the automatic lock interval of the profile (`meta.lock_minutes`) and return the new data revision.

    One [T] write through `storage.write`: the revision must still be `expected_revision` (`data.conflict`), one
    parameterized UPDATE of the meta row, invariants, revision + 1, COMMIT. The value is stored for a plain profile
    too; only a protected session ever locks. Saving the same value is still a write with a new revision, as
    every `save_settings` call: there is no special no-op. Errors: `data.invalid`, `data.conflict`, `internal`.
    """
    check_revision(expected_revision)
    if not valid_lock_minutes(lock_minutes):
        raise invalid("lock_minutes", "must be an integer from 5 through 240.")
    return storage.write(connection, expected_revision, lambda db: db.execute(
        "UPDATE meta SET lock_minutes = ? WHERE singleton = 1", (lock_minutes,)))


@dataclass(frozen=True)
class SettingsSnapshot:
    """Result of `read_settings`: every accounting setting of the profile from ONE read snapshot.

    The settings use the same types that `save_settings` accepts, with every `id` filled in, so a caller can show
    them, change them and save them back without converting anything:
    - `product_layout`: groups in their order, each with its products in their order; the products without a group
      in `ungrouped_products`; `ungrouped_position` places that block among the groups (stored in `meta`). A
      product's group is the group that holds it.
    - `categories`: alphabetical (by name key, as stored); `rules`: in priority order (the first match wins);
      `import_models`: alphabetical (by name key), each with its full configuration decoded from the stored JSON.
    The snapshot's own collections are tuples; inside an `ImportModelInput` the configuration keeps the types of
    the save contract (a dict for `columns`, lists for headers and sheet names).
    """

    revision: int
    currency_code: str
    product_layout: ProductLayout
    categories: tuple[CategoryInput, ...]
    rules: tuple[RuleInput, ...]
    import_models: tuple[ImportModelInput, ...]


def read_settings(connection: sqlcipher3.Connection) -> SettingsSnapshot:
    """Return the product groups, products, categories, rules and import models of the profile, without writing
    anything. Values are returned as stored: names, rule patterns, bank headers and sheet names
    are not normalized again; an opening balance is None, 0, positive or negative exactly as saved, with its date.
    It is the configured opening balance, not a computed balance (that is `ledger.read_balances`).

    Order: groups and products by their saved position; categories and import models alphabetically by
    their name key (casefold of NFC, the same key that keeps names unique), then by id; rules by priority. Every
    entity appears exactly once: each collection is read with its own SELECT, without joins.

    An import model must decode to the configuration that `save_settings` would store again: its JSON is checked
    with the save's own `_model_definition` and must give back the same text. Anything else means a damaged file
    and is refused (`profile.damaged`), never repaired or completed with defaults.

    All reads run in one read transaction (BEGIN, only SELECT, ROLLBACK), as in `plans.list_plans` and the ledger
    readers: the revision, the currency and the five collections come from the same snapshot, and nothing is
    written. A transaction already open on the connection is refused (`internal`) and left as it is. The
    connection stays open for the caller. Errors: `internal`, `profile.damaged`.
    """
    if connection.in_transaction:
        raise StorageError("internal", "A transaction is already open on this connection.")
    connection.execute("BEGIN")
    try:
        return _read_settings(connection)
    finally:
        if connection.in_transaction:
            connection.execute("ROLLBACK")  # nothing was written: this only ends the snapshot


def _read_settings(db: sqlcipher3.Connection) -> SettingsSnapshot:
    """The reads of `read_settings`, inside its read transaction."""
    revision = storage.read_revision(db)
    currency_code, ungrouped_position = db.execute(
        "SELECT currency_code, ungrouped_position FROM meta WHERE singleton = 1").fetchone()

    # Products first, grouped by their group id in saved order; the groups then take their own lists. The foreign
    # key group_id -> product_groups (checked at every commit and when the profile is opened) means every group id
    # found here belongs to a group read below.
    products_by_group: dict[str | None, list[ProductInput]] = {}
    for (product_id, group_id, name, product_type, opening_date, opening_balance, savings_mode, savings_bps,
         savings_fixed) in db.execute(
            "SELECT id, group_id, name, type, opening_date, opening_balance_minor, savings_mode, savings_bps,"
            " savings_fixed_minor FROM products ORDER BY position, id"):
        products_by_group.setdefault(group_id, []).append(ProductInput(
            id=product_id, name=name, type=product_type, opening_date=opening_date,
            opening_balance_minor=opening_balance, savings_mode=savings_mode, savings_bps=savings_bps,
            savings_fixed_minor=savings_fixed))
    groups = tuple(
        GroupInput(id=group_id, name=name, products=tuple(products_by_group.get(group_id, ())))
        for group_id, name in db.execute("SELECT id, name FROM product_groups ORDER BY position, id"))
    if set(products_by_group) - {None} - {group.id for group in groups}:  # cheap: no product may be left out
        raise StorageError("profile.damaged", "A product refers to a group that does not exist; nothing was returned.")
    product_layout = ProductLayout(groups=groups, ungrouped_products=tuple(products_by_group.get(None, ())),
                                   ungrouped_position=ungrouped_position)

    categories = tuple(CategoryInput(id=category_id, name=name) for category_id, name in db.execute(
        "SELECT id, name FROM categories ORDER BY name_key, id"))
    rules = tuple(RuleInput(id=rule_id, pattern=pattern, category_id=category_id)
                  for rule_id, pattern, category_id in db.execute(
                      "SELECT id, pattern, category_id FROM rules ORDER BY position"))
    import_models = tuple(_stored_import_model(index, *row) for index, row in enumerate(db.execute(
        "SELECT id, name, product_type, definition FROM import_models ORDER BY name_key, id").fetchall()))
    return SettingsSnapshot(revision, currency_code, product_layout, categories, rules, import_models)


def _stored_import_model(index: int, model_id: str, name: str, product_type: str | None,
                         definition: str) -> ImportModelInput:
    """One stored import model as an `ImportModelInput`. Its JSON must be exactly what `_model_definition` writes for
    that model (same keys, values and text): the save's own check is reused, there is no second interpreter."""
    try:
        model = ImportModelInput(id=model_id, name=name, product_type=product_type, **json.loads(definition))
        if _model_definition(model, f"import_models[{index}]") != definition:
            raise ValueError("the stored text is not the one the save writes")
    except (TypeError, ValueError, StorageError):  # unknown or missing keys, bad JSON, a value the save refuses
        raise StorageError("profile.damaged", "A stored import model is not a valid configuration; nothing was"
                           " returned.") from None
    return model


def _replace_product_layout(db: sqlcipher3.Connection, layout: ProductLayout) -> None:
    """Make groups and products equal to `layout`, inside the transaction of `save_settings`.

    SQLite checks UNIQUE (positions, name keys) at every row, not at COMMIT, so the order of the steps matters:
    1. refuse unknown identifiers and products still in use: nothing is written before these checks;
    2. park every existing group and product (see `_park_rows`), so no final value collides with an old one;
    3. delete the products left out of the layout;
    4. write every group, then every product, at its final place; new rows are inserted here. A moved product
       keeps its id, its movements and its planned items: it is updated, never deleted and created again;
    5. delete the groups left out: they are empty now (products moved in step 4 or deleted in step 3);
    6. store where the block of ungrouped products goes.
    """
    placed, removed_products, removed_groups = _layout_references(db, layout)
    for product_id in sorted(removed_products):  # sorted: the same request always reports the same product
        _refuse_product_in_use(db, product_id)

    _park_rows(db, "product_groups", len(layout.groups))
    _park_rows(db, "products", len(placed))
    for product_id in removed_products:
        db.execute("DELETE FROM products WHERE id = ?", (product_id,))

    group_ids = [_save_group(db, group, position) for position, group in enumerate(layout.groups)]
    for _, group_index, position, product in placed:
        _save_product(db, product, None if group_index is None else group_ids[group_index], position)

    for group_id in removed_groups:
        db.execute("DELETE FROM product_groups WHERE id = ?", (group_id,))  # RESTRICT: fails if not empty
    db.execute("UPDATE meta SET ungrouped_position = ? WHERE singleton = 1", (layout.ungrouped_position,))


def _replace_categories(db: sqlcipher3.Connection, categories: tuple[CategoryInput, ...]) -> None:
    """Make the categories equal to `categories`, inside the transaction of `save_settings`.

    Deleting a category relies on the schema: movements and planned items get `category_id` NULL
    (ON DELETE SET NULL; the movement trigger raises `change_count`) and the category's rules are deleted
    (ON DELETE CASCADE). Amounts, dates and every other column stay as they are.
    """
    existing = _category_references(db, categories)
    for category_id in existing - {category.id for category in categories}:
        db.execute("DELETE FROM categories WHERE id = ?", (category_id,))
    _park_rows(db, "categories", len(categories))
    for category in categories:
        key = storage.name_key_for(category.name)
        if category.id is None:
            db.execute("INSERT INTO categories (id, name, name_key) VALUES (?, ?, ?)",
                       (secrets.token_hex(16), category.name, key))
        else:
            db.execute("UPDATE categories SET name = ?, name_key = ? WHERE id = ?", (category.name, key, category.id))


def _replace_rules(
    db: sqlcipher3.Connection, rules: tuple[RuleInput, ...], kept_categories: set[str] | None
) -> None:
    """Make the rules equal to `rules` (list order = priority), inside the transaction of `save_settings`.

    `kept_categories` is None when the save does not touch categories; otherwise it holds the existing categories
    that the same save keeps. A rule may not point to a category deleted by this save: the rule would vanish by
    ON DELETE CASCADE a moment later, so the request is contradictory and refused.
    """
    existing = _rule_references(db, rules, kept_categories)
    for rule_id in existing - {rule.id for rule in rules}:
        db.execute("DELETE FROM rules WHERE id = ?", (rule_id,))
    # position is UNIQUE and checked at each row: first move every rule above all current and final positions
    # (same reason as `_park_rows`; rules have no name key), then write the final positions 0..len-1.
    (highest,) = db.execute("SELECT ifnull(max(position), -1) FROM rules").fetchone()
    db.execute("UPDATE rules SET position = position + ?", (highest + 1 + len(rules),))
    for position, rule in enumerate(rules):
        if rule.id is None:
            db.execute("INSERT INTO rules (id, position, pattern, category_id) VALUES (?, ?, ?, ?)",
                       (secrets.token_hex(16), position, rule.pattern, rule.category_id))
        else:
            db.execute("UPDATE rules SET position = ?, pattern = ?, category_id = ? WHERE id = ?",
                       (position, rule.pattern, rule.category_id, rule.id))


def _replace_import_models(db: sqlcipher3.Connection, models: tuple[tuple[ImportModelInput, str], ...]) -> None:
    """Make the import models equal to `models` (each with its checked JSON definition), inside the transaction of
    `save_settings`. No table refers to import models, so deleting one changes nothing else."""
    existing = _model_references(db, models)
    for model_id in existing - {model.id for model, _ in models}:
        db.execute("DELETE FROM import_models WHERE id = ?", (model_id,))
    _park_rows(db, "import_models", len(models))  # lets two models swap names
    for model, definition in models:
        key = storage.name_key_for(model.name)
        if model.id is None:
            db.execute("INSERT INTO import_models (id, name, name_key, product_type, definition)"
                       " VALUES (?, ?, ?, ?, ?)", (secrets.token_hex(16), model.name, key, model.product_type, definition))
        else:
            db.execute("UPDATE import_models SET name = ?, name_key = ?, product_type = ?, definition = ? WHERE id = ?",
                       (model.name, key, model.product_type, definition, model.id))


def _park_rows(db: sqlcipher3.Connection, table: str, final_count: int) -> None:
    """Move every row of `table` out of the way of the final values written next (one UPDATE per table).

    Why: swapping two positions or two names (A takes B's value while B takes A's) fails if written directly,
    because UNIQUE is checked at each row. So, first, every row gets:
    - position + offset, where offset is larger than every current position and every final position
      (0..final_count-1). Parked positions keep their order, never collide with each other or with a final value,
      and still satisfy CHECK (position >= 0);
    - name_key ' ' + id. A real key never starts with a space (names are stored without outer spaces and
      casefold() never produces one), and ids are unique, so parked keys collide with nothing.
    Each parked row then gets its final values or is deleted in the same transaction. A row left parked by mistake
    would break invariant I4 (name_key = casefold(NFC(name))), and storage.write would roll everything back.
    """
    if table in ("categories", "import_models"):  # no position column: both are listed alphabetically
        db.execute(f"UPDATE {table} SET name_key = ' ' || id")  # constant table name
        return
    (highest,) = db.execute(f"SELECT ifnull(max(position), -1) FROM {table}").fetchone()  # constant table name
    db.execute(f"UPDATE {table} SET position = position + ?, name_key = ' ' || id", (highest + 1 + final_count,))


def _save_group(db: sqlcipher3.Connection, group: GroupInput, position: int) -> str:
    """Insert or update one group at its final position; return its id."""
    key = storage.name_key_for(group.name)
    if group.id is None:
        group_id = secrets.token_hex(16)
        db.execute("INSERT INTO product_groups (id, name, name_key, position) VALUES (?, ?, ?, ?)",
                   (group_id, group.name, key, position))
        return group_id
    db.execute("UPDATE product_groups SET name = ?, name_key = ?, position = ? WHERE id = ?",
               (group.name, key, position, group.id))
    return group.id


def _save_product(db: sqlcipher3.Connection, product: ProductInput, group_id: str | None, position: int) -> None:
    """Insert or update one product in its final group and position. Movements are never touched."""
    values = (group_id, product.name, storage.name_key_for(product.name), product.type, position,
              product.opening_date, product.opening_balance_minor, product.savings_mode, product.savings_bps,
              product.savings_fixed_minor)
    if product.id is None:
        db.execute(
            "INSERT INTO products (group_id, name, name_key, type, position, opening_date, opening_balance_minor,"
            " savings_mode, savings_bps, savings_fixed_minor, id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (*values, secrets.token_hex(16)),
        )
    else:
        db.execute(
            "UPDATE products SET group_id = ?, name = ?, name_key = ?, type = ?, position = ?, opening_date = ?,"
            " opening_balance_minor = ?, savings_mode = ?, savings_bps = ?, savings_fixed_minor = ? WHERE id = ?",
            (*values, product.id),
        )


def _refuse_product_in_use(db: sqlcipher3.Connection, product_id: str) -> None:
    """Raise `ProductInUseError` if movements (transfer sides included) or planned items use the product.

    These are the only tables that reference products (ON DELETE RESTRICT); plan matches go through them.
    """
    movements, forecasts = _product_use_counts(db, product_id)
    if movements or forecasts:
        raise ProductInUseError(product_id, movements, forecasts)


def _ids_of(db: sqlcipher3.Connection, table: str) -> set[str]:
    return {row[0] for row in db.execute(f"SELECT id FROM {table}")}  # constant table name, not input


def _placed_products(layout: ProductLayout) -> list[tuple[str, int | None, int, ProductInput]]:
    """Every product of the layout as (field name, group index or None if ungrouped, position, product)."""
    placed = []
    for group_index, group in enumerate(layout.groups):
        for position, product in enumerate(group.products):
            placed.append((f"product_layout.groups[{group_index}].products[{position}]", group_index, position,
                           product))
    for position, product in enumerate(layout.ungrouped_products):
        placed.append((f"product_layout.ungrouped_products[{position}]", None, position, product))
    return placed


# Input checks of save_settings (the shared ones are in `_validation.py`)


def _check_layout(layout: object) -> ProductLayout:
    """Check a whole `ProductLayout` without the database; return it with names and dates in stored form."""
    if not isinstance(layout, ProductLayout):
        raise invalid("product_layout", "must be a ProductLayout.")
    groups = []
    for index, group in enumerate(_check_list(layout.groups, "product_layout.groups")):
        field = f"product_layout.groups[{index}]"
        if not isinstance(group, GroupInput):
            raise invalid(field, "must be a GroupInput.")
        products = tuple(_check_product(product, f"{field}.products[{position}]")
                         for position, product in enumerate(_check_list(group.products, f"{field}.products")))
        groups.append(GroupInput(id=_check_optional_id(group.id, f"{field}.id"),
                                 name=_check_name(group.name, f"{field}.name"), products=products))
    ungrouped = tuple(_check_product(product, f"product_layout.ungrouped_products[{position}]")
                      for position, product in enumerate(
                          _check_list(layout.ungrouped_products, "product_layout.ungrouped_products")))
    position = layout.ungrouped_position
    if not is_integer(position) or not 0 <= position <= len(groups):
        raise invalid("product_layout.ungrouped_position", "must be a whole number from 0 to the number of groups.")
    checked = ProductLayout(groups=tuple(groups), ungrouped_products=ungrouped, ungrouped_position=position)
    _check_unique([(f"product_layout.groups[{index}]", group) for index, group in enumerate(checked.groups)])
    # Product names are unique across all groups (one name_key UNIQUE on the whole table).
    _check_unique([(field, product) for field, _, _, product in _placed_products(checked)])
    return checked


def _check_product(product: object, field: str) -> ProductInput:
    if not isinstance(product, ProductInput):
        raise invalid(field, "must be a ProductInput.")
    product_id = _check_optional_id(product.id, f"{field}.id")
    name = _check_name(product.name, f"{field}.name")
    if not isinstance(product.type, str) or product.type not in PRODUCT_TYPES:
        raise invalid(f"{field}.type", "must be 'checking', 'prepaid_card', 'wallet' or 'cash'.")
    opening_date = _check_opening_balance(product.opening_date, product.opening_balance_minor, field)
    _check_savings_goal(product.savings_mode, product.savings_bps, product.savings_fixed_minor, field)
    return replace(product, id=product_id, name=name, opening_date=opening_date)


def _check_opening_balance(opening_date: object, amount: object, field: str) -> str | None:
    """Date and amount together or both absent (schema CHECK); the amount may be negative or 0, up to ±10^13."""
    if opening_date is None and amount is None:
        return None
    if opening_date is None or amount is None:
        raise invalid(f"{field}.opening_date", "and opening_balance_minor go together: give both or neither.")
    stored_date = check_date(opening_date, f"{field}.opening_date")
    if not is_integer(amount) or not -AMOUNT_MAX_MINOR <= amount <= AMOUNT_MAX_MINOR:
        raise invalid(f"{field}.opening_balance_minor", "must be a whole number of minor units from -10^13 to 10^13.")
    return stored_date


def _check_savings_goal(mode: object, bps: object, fixed_minor: object, field: str) -> None:
    """Savings goal rule: only the value of the chosen mode may be set; no hidden value is kept."""
    if not isinstance(mode, str) or mode not in SAVINGS_MODES:
        raise invalid(f"{field}.savings_mode", "must be 'none', 'percentage' or 'fixed'.")
    if not is_integer(bps):
        raise invalid(f"{field}.savings_bps", "must be a whole number of basis points.")
    if not is_integer(fixed_minor):
        raise invalid(f"{field}.savings_fixed_minor", "must be a whole number of minor units.")
    if mode == "percentage":
        if not 1 <= bps <= SAVINGS_BPS_MAX:
            raise invalid(f"{field}.savings_bps", "must be from 1 to 10000 when the goal is a percentage.")
    elif bps != 0:
        raise invalid(f"{field}.savings_bps", "must be 0 unless the goal is a percentage.")
    if mode == "fixed":
        if not 1 <= fixed_minor <= AMOUNT_MAX_MINOR:
            raise invalid(f"{field}.savings_fixed_minor", "must be from 1 to 10^13 when the goal is a fixed amount.")
    elif fixed_minor != 0:
        raise invalid(f"{field}.savings_fixed_minor", "must be 0 unless the goal is a fixed amount.")


def _check_categories(categories: object) -> tuple[CategoryInput, ...]:
    checked = []
    for index, category in enumerate(_check_list(categories, "categories")):
        field = f"categories[{index}]"
        if not isinstance(category, CategoryInput):
            raise invalid(field, "must be a CategoryInput.")
        checked.append((field, CategoryInput(id=_check_optional_id(category.id, f"{field}.id"),
                                             name=_check_name(category.name, f"{field}.name"))))
    _check_unique(checked)
    return tuple(category for _, category in checked)


def _check_rules(rules: object) -> tuple[RuleInput, ...]:
    """Each rule: optional id, a pattern normalized by `_normalized_rule_pattern` (D-A); a category id. No id may
    appear twice. Equal patterns are allowed, also when they become equal after normalization: the schema has no
    UNIQUE on them and the first matching rule wins. The returned rules carry the normalized pattern."""
    checked = []
    seen_ids: set[str] = set()
    for index, rule in enumerate(_check_list(rules, "rules")):
        field = f"rules[{index}]"
        if not isinstance(rule, RuleInput):
            raise invalid(field, "must be a RuleInput.")
        _check_optional_id(rule.id, f"{field}.id")
        if rule.id is not None:
            if rule.id in seen_ids:
                raise invalid(f"{field}.id", "appears twice in the request.")
            seen_ids.add(rule.id)
        pattern = _normalized_rule_pattern(rule.pattern, f"{field}.pattern")
        check_id(rule.category_id, f"{field}.category_id")
        checked.append(replace(rule, pattern=pattern))
    return tuple(checked)


def _normalized_rule_pattern(value: object, field: str) -> str:
    """The text of a rule as stored.

    1. `str.strip()` removes outer white space (Unicode White_Space, as Python defines it);
    2. `unicodedata.normalize("NFC", ...)` gives one form to the same visible text (e + combining acute = é);
    3. the RESULT must have 1-200 characters, counted as Unicode code points (`len`), the same unit as the schema's
       `length(pattern)`. NFC may shorten the text (é) or, for a few characters, lengthen it (U+0958).
    Nothing else changes: case, accents, inner spaces and punctuation stay as written. This is the stored text,
    not a matching key. Only text is accepted: other types are refused, never converted.
    """
    check_text(value, field)
    text = unicodedata.normalize("NFC", value.strip())
    if not text:
        raise invalid(field, "must be text that is not only white space.")
    if len(text) > RULE_PATTERN_MAX_LENGTH:
        raise invalid(field, "must have at most 200 characters, not counting outer spaces.")
    return text


def _check_import_models(models: object, *, current_import: bool = False
                         ) -> tuple[tuple[ImportModelInput, str], ...]:
    """Each model with its name normalized and its JSON definition, ready to store. Ids and names (by name key) must
    be unique in the section; at most IMPORT_MODELS_MAX models. Equal configurations under different names are
    allowed: the GUI only warns about them. `current_import` is for a model used only by the import in progress,
    never stored: see `_model_definition`."""
    models = _check_list(models, "import_models")
    if len(models) > IMPORT_MODELS_MAX:
        raise invalid("import_models", f"must have at most {IMPORT_MODELS_MAX} import models.")
    checked = []
    for index, model in enumerate(models):
        field = f"import_models[{index}]"
        if not isinstance(model, ImportModelInput):
            raise invalid(field, "must be an ImportModelInput.")
        _check_optional_id(model.id, f"{field}.id")
        name = _check_name(model.name, f"{field}.name")
        if model.product_type is not None and model.product_type not in PRODUCT_TYPES:
            raise invalid(f"{field}.product_type", "must be None or checking, prepaid_card, wallet or cash.")
        checked.append((field, replace(model, name=name), _model_definition(model, field,
                                                                            current_import=current_import)))
    _check_unique([(field, model) for field, model, _ in checked])
    return tuple((model, definition) for _, model, definition in checked)


def _model_definition(model: ImportModelInput, field: str, *, current_import: bool = False) -> str:
    """Check the configuration fields of `model` and return them as the JSON text stored in `definition`.

    The JSON holds only the configuration: not id, name or product_type (own columns) and no format_version.
    `json.dumps` with sorted keys and no spaces gives the same text for the same model; ensure_ascii=False keeps
    non-ASCII characters as themselves. The size limit is checked on this exact text, counted like
    SQLite's length(): characters, not bytes. Escapes count too, so 512 quote marks take 1024 characters.

    With `current_import` the model is only applied to the uploaded file (model test, preview, commit) and its text
    is never stored, so the amount mode may also be one of CURRENT_IMPORT_AMOUNT_MODES. Every other check is the same.
    """
    if model.amount_mode in CURRENT_IMPORT_AMOUNT_MODES and not current_import:
        raise invalid(f"{field}.amount_mode", f"{model.amount_mode} can be used only for the current import; it"
                                              " cannot be saved or exchanged as a model.")
    if model.amount_mode not in AMOUNT_MODES + CURRENT_IMPORT_AMOUNT_MODES:
        raise invalid(f"{field}.amount_mode", "must be signed or split.")
    if not isinstance(model.columns, dict):
        raise invalid(f"{field}.columns", "must be a dictionary.")
    for key, header in model.columns.items():
        if key not in MODEL_COLUMNS:
            raise invalid(f"{field}.columns", "may only have the keys date, amount, income, expense, category, note.")
        _check_model_text(header, f"{field}.columns.{key}")
    if "date" not in model.columns:
        raise invalid(f"{field}.columns.date", "is required.")
    if model.amount_mode == "signed" and "amount" not in model.columns:
        raise invalid(f"{field}.columns.amount", "is required when amount_mode is signed.")
    if model.amount_mode != "signed" and "income" not in model.columns and "expense" not in model.columns:
        raise invalid(f"{field}.columns", f"needs income or expense (or both) when amount_mode is {model.amount_mode}.")
    if not (model.header_row is None or is_integer(model.header_row) and 1 <= model.header_row <= HEADER_ROW_MAX):
        raise invalid(f"{field}.header_row", f"must be None or a whole number from 1 to {HEADER_ROW_MAX}.")
    if model.delimiter not in DELIMITERS:
        raise invalid(f"{field}.delimiter", "must be auto, ';', ',' or a tab character.")
    if model.decimal not in DECIMALS:
        raise invalid(f"{field}.decimal", "must be auto, comma or dot.")
    if model.date_format not in DATE_FORMATS:
        raise invalid(f"{field}.date_format", "must be auto, dmy, mdy or ymd.")
    definition = json.dumps({
        "columns": dict(model.columns),
        "description_headers": _check_model_texts(model.description_headers, f"{field}.description_headers", 1),
        "currency_headers": _check_model_texts(model.currency_headers, f"{field}.currency_headers", 0),
        "sheet_names": _check_model_texts(model.sheet_names, f"{field}.sheet_names", 0),
        "header_row": model.header_row,
        "amount_mode": model.amount_mode,
        "delimiter": model.delimiter,
        "decimal": model.decimal,
        "date_format": model.date_format,
    }, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if len(definition) > MODEL_DEFINITION_MAX_LENGTH:
        raise invalid(field, f"is too large: its stored configuration must have at most "
                             f"{MODEL_DEFINITION_MAX_LENGTH} characters.")
    return definition


def _check_model_texts(value: object, field: str, minimum: int) -> list[str]:
    """A list (or tuple) of `minimum` to MODEL_TEXT_LIST_MAX bank headers or sheet names, each kept exactly."""
    texts = _check_list(value, field)
    if not minimum <= len(texts) <= MODEL_TEXT_LIST_MAX:
        raise invalid(field, f"must have {minimum} to {MODEL_TEXT_LIST_MAX} entries.")
    return [_check_model_text(text, f"{field}[{index}]") for index, text in enumerate(texts)]


def _check_model_text(value: object, field: str) -> str:
    """A bank header or sheet name, returned UNCHANGED: it must match a real file, where " Data" and
    "Data" may differ. `strip()` is only used to refuse a text that is empty or only white space; it is not stored.
    The limit counts code points (`len`) of the text as given."""
    check_text(value, field)
    if not value.strip():
        raise invalid(field, "must not be empty or only white space.")
    if len(value) > MODEL_TEXT_MAX_LENGTH:
        raise invalid(field, f"must have at most {MODEL_TEXT_MAX_LENGTH} characters.")
    return value


def _check_name(value: object, field: str) -> str:
    """Name of a group, product or category: NFC, outer white space removed, 1-80 characters.
    Letter case and accents are kept as written; uniqueness is decided on `storage.name_key_for`."""
    check_text(value, field)
    text = unicodedata.normalize("NFC", value).strip()
    if not 1 <= len(text) <= NAME_MAX_LENGTH:
        raise invalid(field, "must have 1 to 80 characters, not counting outer spaces.")
    return text


def _check_unique(items: list[tuple[str, GroupInput | ProductInput | CategoryInput | ImportModelInput]]) -> None:
    """In one section no id may appear twice, and no two names may have the same key (case and Unicode form
    ignored, like the schema's name_key). Checked here so the error names the field instead of a SQL failure."""
    seen_ids: set[str] = set()
    seen_keys: set[str] = set()
    for field, item in items:
        if item.id is not None:
            if item.id in seen_ids:
                raise invalid(f"{field}.id", "appears twice in the request.")
            seen_ids.add(item.id)
        key = storage.name_key_for(item.name)
        if key in seen_keys:
            raise invalid(f"{field}.name", "is the same name as another one (letter case and Unicode form ignored).")
        seen_keys.add(key)


def _check_list(value: object, field: str) -> list | tuple:
    if not isinstance(value, (list, tuple)):
        raise invalid(field, "must be a list.")
    return value


def _check_optional_id(value: object, field: str) -> str | None:
    if value is not None:
        check_id(value, field)
    return value


def _check_settings_sections(product_layout, categories, rules, import_models):
    if product_layout is None and categories is None and rules is None and import_models is None:
        raise invalid("settings", "give at least one section: product_layout, categories, rules or import_models.")
    layout = None if product_layout is None else _check_layout(product_layout)
    wanted_categories = None if categories is None else _check_categories(categories)
    wanted_rules = None if rules is None else _check_rules(rules)
    wanted_models = None if import_models is None else _check_import_models(import_models)
    return layout, wanted_categories, wanted_rules, wanted_models


def _layout_references(db, layout):
    placed = _placed_products(layout)
    existing_groups = _ids_of(db, "product_groups")
    existing_products = _ids_of(db, "products")
    for index, group in enumerate(layout.groups):
        if group.id is not None and group.id not in existing_groups:
            raise invalid(f"product_layout.groups[{index}].id", "no group has this identifier.")
    for field, _, _, product in placed:
        if product.id is not None and product.id not in existing_products:
            raise invalid(f"{field}.id", "no product has this identifier.")
    removed_products = existing_products - {product.id for _, _, _, product in placed}
    removed_groups = existing_groups - {group.id for group in layout.groups}
    return placed, removed_products, removed_groups


def _category_references(db, categories):
    existing = _ids_of(db, "categories")
    for index, category in enumerate(categories):
        if category.id is not None and category.id not in existing:
            raise invalid(f"categories[{index}].id", "no category has this identifier.")
    return existing


def _rule_references(db, rules, kept_categories):
    existing = _ids_of(db, "rules")
    existing_categories = _ids_of(db, "categories")
    for index, rule in enumerate(rules):
        if rule.id is not None and rule.id not in existing:
            raise invalid(f"rules[{index}].id", "no rule has this identifier.")
        if rule.category_id not in existing_categories:
            raise invalid(f"rules[{index}].category_id", "no category has this identifier.")
        if kept_categories is not None and rule.category_id not in kept_categories:
            raise invalid(f"rules[{index}].category_id", "the category is deleted by this same save.")
    return existing


def _model_references(db, models):
    existing = _ids_of(db, "import_models")
    for index, (model, _) in enumerate(models):
        if model.id is not None and model.id not in existing:
            raise invalid(f"import_models[{index}].id", "no import model has this identifier.")
    return existing


def _product_use_counts(db, product_id):
    (movements,) = db.execute("SELECT count(*) FROM transactions WHERE product_id = ?", (product_id,)).fetchone()
    (forecasts,) = db.execute("SELECT count(*) FROM planned WHERE product_id = ?", (product_id,)).fetchone()
    return movements, forecasts


@dataclass(frozen=True)
class OpeningChange:
    field: str
    product_id: str | None
    name: str
    previous_date: str | None
    previous_minor: int | None
    proposed_date: str | None
    proposed_minor: int | None
    previous_balance_minor: int
    proposed_balance_minor: int
    balance_delta_minor: int
    included_transaction_ids: tuple[str, ...]
    excluded_transaction_ids: tuple[str, ...]


@dataclass(frozen=True)
class ProductRemoval:
    product_id: str
    movement_count: int
    forecast_count: int


@dataclass(frozen=True)
class CategoryRemoval:
    category_id: str
    transaction_ids: tuple[str, ...]
    planned_ids: tuple[str, ...]
    removed_rule_ids: tuple[str, ...]
    previous_category_transaction_ids: tuple[str, ...]


@dataclass(frozen=True)
class SettingsPreview:
    revision: int
    currency_code: str
    as_of_date: str
    can_save: bool
    opening_changes: tuple[OpeningChange, ...]
    removed_products: tuple[ProductRemoval, ...]
    removed_categories: tuple[CategoryRemoval, ...]
    global_balance_delta_minor: int | None
    income_total_delta_minor: int = 0
    expense_total_delta_minor: int = 0


def preview_settings(connection: sqlcipher3.Connection, expected_revision: int, *,
                     product_layout: ProductLayout | None = None, categories: list[CategoryInput] | None = None,
                     rules: list[RuleInput] | None = None, import_models: list[ImportModelInput] | None = None,
                     today: calendar_date | None = None) -> SettingsPreview:
    """Validate the proposed sections and describe effects without writes or new IDs.

    A used product is reported with exact counts and can_save=False; save_settings
    still raises ProductInUseError. The save checks everything again in its own transaction.
    """
    check_revision(expected_revision)
    wanted = _check_settings_sections(product_layout, categories, rules, import_models)
    as_of = ledger._check_today(today)
    if connection.in_transaction:
        raise StorageError("internal", "A transaction is already open on this connection.")
    connection.execute("BEGIN")
    try:
        result = _read_settings_preview(connection, expected_revision, as_of, *wanted)
    except BaseException as primary:
        storage._rollback_after_error(connection, primary)
        raise
    connection.execute("ROLLBACK")
    return result


def _read_settings_preview(db, expected_revision, as_of, layout, categories, rules, models):
    revision = storage.read_revision(db)
    if revision != expected_revision:
        raise StorageError("data.conflict", "The configuration changed; read it again.")
    current = _read_settings(db)
    placed, removed_products = [], set()
    if layout is not None:
        placed, removed_products, _ = _layout_references(db, layout)
    if rules is not None:
        _rule_references(db, rules, None if categories is None else {c.id for c in categories if c.id})
    if categories is not None:
        existing_categories = _category_references(db, categories)
    if models is not None:
        _model_references(db, models)
    removals = tuple(ProductRemoval(p, *_product_use_counts(db, p)) for p in sorted(removed_products))
    can_save = not any(p.movement_count or p.forecast_count for p in removals)
    before = ledger._read_balances(db, as_of, None)
    old_products = {p.id:p for group in current.product_layout.groups for p in group.products}
    old_products.update({p.id:p for p in current.product_layout.ungrouped_products})
    balances = {p.product_id:p.balance_minor for p in before.product_balances}
    delta = -sum(balances[p] for p in removed_products) if can_save else None
    changes = []
    for field, _, _, product in placed:
        previous = old_products.get(product.id)
        old_date = None if previous is None else previous.opening_date
        old_minor = None if previous is None else previous.opening_balance_minor
        if (old_date, old_minor) == (product.opening_date, product.opening_balance_minor):
            continue
        old_balance = 0 if previous is None else balances[product.id]
        proposed = ledger._opening_preview_balance(db, product.id, product.opening_date,
                                                   product.opening_balance_minor, as_of)
        # The movements are selected with exactly the same date condition as the balance sum; comparing their ids
        # explains the effect of the change, it does not calculate a second balance.
        old_ids = set() if previous is None else set(ledger._opening_transaction_ids(db, product.id, old_date, as_of))
        new_ids = set(ledger._opening_transaction_ids(db, product.id, product.opening_date, as_of))
        change = proposed - old_balance
        if delta is not None:
            delta += change
        changes.append(OpeningChange(field, product.id, product.name, old_date, old_minor,
            product.opening_date, product.opening_balance_minor, old_balance, proposed, change,
            tuple(sorted(new_ids-old_ids)), tuple(sorted(old_ids-new_ids))))
    category_effects = []
    if categories is not None:
        for category_id in sorted(existing_categories-{c.id for c in categories}):
            transaction_ids = tuple(r[0] for r in db.execute(
                "SELECT id FROM transactions WHERE category_id=? ORDER BY id", (category_id,)))
            planned_ids = tuple(r[0] for r in db.execute(
                "SELECT id FROM planned WHERE category_id=? ORDER BY id", (category_id,)))
            old_rule_ids = tuple(r[0] for r in db.execute(
                "SELECT id FROM rules WHERE category_id=? ORDER BY id", (category_id,)))
            kept_rule_ids = set() if rules is None else {r.id for r in rules}
            removed_rule_ids = old_rule_ids if rules is None else tuple(r for r in old_rule_ids if r not in kept_rule_ids)
            previous_ids = tuple(r[0] for r in db.execute(
                "SELECT id FROM transactions WHERE category_before_transfer_id=? ORDER BY id", (category_id,)))
            category_effects.append(CategoryRemoval(category_id, transaction_ids, planned_ids, removed_rule_ids, previous_ids))
    values = [delta, *(v for c in changes for v in (c.previous_balance_minor,c.proposed_balance_minor,c.balance_delta_minor))]
    if delta is not None:
        values.append(before.global_balance_minor+delta)
    if any(v is not None and abs(v)>ledger.JSON_SAFE_INTEGER_MAX for v in values):
        raise StorageError("amount.aggregate_limit", "A preview balance is too large to return exactly.")
    return SettingsPreview(revision, current.currency_code, as_of, can_save, tuple(changes), removals,
                           tuple(category_effects), delta)
