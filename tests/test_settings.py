"""Tests of `settings/save` (`pecunia.settings.save_settings`): product layout, categories, rules and
 import models.

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -W error::ResourceWarning -m unittest tests.test_settings -v

Every test creates a real encrypted profile with `pecunia.profiles` in its own temporary data folder and opens it
under the instance lock, exactly like the runtime. Groups, products, categories and rules are created only
with `save_settings`, movements only with `save_movement`. Planned items (and the two transfer sides of one test) are
 inserted with plain SQL through `storage.write`, so these fixtures do not depend on other operations. Passwords are
random and never printed.
"""

from __future__ import annotations

import json
import secrets
import shutil
import tempfile
import unicodedata
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from pecunia import ledger, profiles, settings, storage
from pecunia.settings import CategoryInput, GroupInput, ImportModelInput, ProductInput, ProductLayout, RuleInput
from pecunia.storage import StorageError

TIMESTAMP = "2026-11-01T10:00:00Z"
PRODUCT_COLUMNS = ("id, group_id, name, name_key, type, position, opening_date, opening_balance_minor, savings_mode,"
                   " savings_bps, savings_fixed_minor")


def layout(groups=(), ungrouped=(), ungrouped_position=0) -> ProductLayout:
    return ProductLayout(groups=list(groups), ungrouped_products=list(ungrouped),
                         ungrouped_position=ungrouped_position)


class SettingsTestCase(unittest.TestCase):
    """One data folder and one open, still empty profile (`self.db`)."""

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="pecunia-settings-test-"))
        self.addCleanup(shutil.rmtree, self.root)  # fails on Windows if a connection is still open
        self.data_dir = self.root / "data"
        self.password = secrets.token_urlsafe(12) + "'ü"
        self.lock = profiles.acquire_instance_lock(self.data_dir)
        self.addCleanup(self.lock.release)
        self.profile = profiles.create_profile(self.lock, "Alba", self.password, "EUR")
        self.db = self.open()

    # Session

    def open(self):
        connection = profiles.open_profile(self.lock, self.profile.id, self.password)
        self.addCleanup(connection.close)
        return connection

    def reopen(self) -> None:
        """Close the session connection and open the encrypted file again, so reads come from disk."""
        self.db.close()
        self.db = self.open()

    @property
    def revision(self) -> int:
        return storage.read_revision(self.db)

    # Engine operations

    def save(self, **sections) -> int:
        expected = sections.pop("expected_revision", self.revision)
        return settings.save_settings(self.db, expected, **sections)

    def add_movement(self, product_id: str, amount: int = 1000, category_id: str | None = None) -> str:
        return ledger.save_movement(self.db, self.revision, product_id=product_id, kind="expense",
                                    amount_minor=amount, date="2026-11-20", description="Shop",
                                    category_id=category_id).id

    def standard_settings(self) -> None:
        """Bank group (Checking, Card), Cash group (Wallet), ungrouped Coins between them; Food and Home."""
        self.save(
            product_layout=layout(
                groups=[
                    GroupInput(name="Bank", products=[
                        ProductInput(name="Checking", type="checking", opening_date="2026-01-01",
                                     opening_balance_minor=150_000),
                        ProductInput(name="Card", type="prepaid_card", savings_mode="percentage", savings_bps=1250),
                    ]),
                    GroupInput(name="Cash", products=[
                        ProductInput(name="Wallet", type="wallet", savings_mode="fixed", savings_fixed_minor=5000),
                    ]),
                ],
                ungrouped=[ProductInput(name="Coins", type="cash")],
                ungrouped_position=1,
            ),
            categories=[CategoryInput(name="Food"), CategoryInput(name="Home")],
        )

    # Reads (what the GUI would reload)

    def current_layout(self) -> ProductLayout:
        """The stored layout as a `ProductLayout` with ids, like the GUI after reloading the state."""
        def products_of(group_id: str | None) -> list[ProductInput]:
            rows = self.db.execute(
                f"SELECT {PRODUCT_COLUMNS} FROM products WHERE group_id IS ? ORDER BY position", (group_id,))
            return [ProductInput(id=r[0], name=r[2], type=r[4], opening_date=r[6], opening_balance_minor=r[7],
                                 savings_mode=r[8], savings_bps=r[9], savings_fixed_minor=r[10]) for r in rows]

        groups = [GroupInput(id=group_id, name=name, products=products_of(group_id))
                  for group_id, name in self.db.execute("SELECT id, name FROM product_groups ORDER BY position")]
        position = self.db.execute("SELECT ungrouped_position FROM meta").fetchone()[0]
        return layout(groups, products_of(None), position)

    def current_categories(self) -> list[CategoryInput]:
        rows = self.db.execute("SELECT id, name FROM categories ORDER BY name")
        return [CategoryInput(id=category_id, name=name) for category_id, name in rows]

    def display_order(self) -> list[str]:
        """Group and product names in display order; '-' marks the ungrouped block (as in the GUI)."""
        current = self.current_layout()
        blocks = [[g.name] + [p.name for p in g.products] for g in current.groups]
        blocks.insert(current.ungrouped_position, ["-"] + [p.name for p in current.ungrouped_products])
        return [name for block in blocks for name in block]

    def id_of(self, table: str, name: str) -> str:
        return self.db.execute(f"SELECT id FROM {table} WHERE name = ?", (name,)).fetchone()[0]

    def product(self, name: str) -> dict:
        cursor = self.db.execute(f"SELECT {PRODUCT_COLUMNS} FROM products WHERE name = ?", (name,))
        return dict(zip([c[0] for c in cursor.description], cursor.fetchone()))

    def table(self, name: str) -> list[tuple]:
        return self.db.execute(f"SELECT * FROM {name} ORDER BY 1").fetchall()

    def snapshot(self) -> tuple:
        """Every table a settings save may touch, the revision included (in meta), and the import batches."""
        return tuple(self.table(name) for name in (
            "meta", "product_groups", "products", "categories", "rules", "import_models", "transactions", "planned",
            "plan_matches", "import_batches"))

    def fixture(self, statements: list[tuple[str, tuple]]) -> None:
        def run(db) -> None:
            for sql, parameters in statements:
                db.execute(sql, parameters)

        storage.write(self.db, self.revision, run)

    def add_planned(self, product_id: str, category_id: str | None = None) -> str:
        planned_id = secrets.token_hex(16)
        self.fixture([("INSERT INTO planned (id, product_id, date, kind, amount_minor, category_id, description,"
                       " created_at, updated_at) VALUES (?, ?, '2026-12-01', 'expense', -500, ?, 'Rent', ?, ?)",
                       (planned_id, product_id, category_id, TIMESTAMP, TIMESTAMP))])
        return planned_id

    def current_rules(self) -> list[RuleInput]:
        rows = self.db.execute("SELECT id, pattern, category_id FROM rules ORDER BY position")
        return [RuleInput(id=rule_id, pattern=pattern, category_id=category_id)
                for rule_id, pattern, category_id in rows]

    def add_rule(self, category_id: str, pattern: str = "shop") -> str:
        """Append a rule with `save_settings` (rules section only) and return its id, read back like the GUI."""
        before = {rule.id for rule in self.current_rules()}
        self.save(rules=[*self.current_rules(), RuleInput(pattern=pattern, category_id=category_id)])
        (rule_id,) = {rule.id for rule in self.current_rules()} - before
        return rule_id

    def assertRefused(self, code: str, **sections) -> StorageError:
        """The save must fail with `code`, change nothing (revision included) and leave no transaction open."""
        before = self.snapshot()
        with self.assertRaises(StorageError) as caught:
            self.save(**sections)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        self.assertEqual(self.snapshot(), before, "a refused save changed data")
        self.assertFalse(self.db.in_transaction, "a refused save left a transaction open")
        return caught.exception


class CreateSettings(SettingsTestCase):
    def test_groups_products_and_categories_are_created_and_read_back_from_the_encrypted_file(self) -> None:
        revision = self.revision
        self.assertEqual(self.save(product_layout=layout(), categories=[]), revision + 1)
        self.standard_settings()
        self.assertEqual(self.revision, revision + 2)
        self.reopen()
        self.assertEqual(self.display_order(), ["Bank", "Checking", "Card", "-", "Coins", "Cash", "Wallet"])
        bank, cash = self.id_of("product_groups", "Bank"), self.id_of("product_groups", "Cash")
        self.assertEqual(self.product("Checking"), {
            "id": self.id_of("products", "Checking"), "group_id": bank, "name": "Checking", "name_key": "checking",
            "type": "checking", "position": 0, "opening_date": "2026-01-01", "opening_balance_minor": 150_000,
            "savings_mode": "none", "savings_bps": 0, "savings_fixed_minor": 0})
        self.assertEqual((self.product("Card")["type"], self.product("Card")["savings_bps"]), ("prepaid_card", 1250))
        self.assertEqual((self.product("Wallet")["group_id"], self.product("Wallet")["savings_fixed_minor"]),
                         (cash, 5000))
        self.assertEqual((self.product("Coins")["group_id"], self.product("Coins")["type"]), (None, "cash"))
        self.assertEqual([c.name for c in self.current_categories()], ["Food", "Home"])
        for table in ("product_groups", "products", "categories"):
            for (object_id,) in self.db.execute(f"SELECT id FROM {table}"):
                self.assertRegex(object_id, r"\A[0-9a-f]{32}\Z")

    def test_names_are_stored_in_nfc_without_outer_spaces(self) -> None:
        decomposed = unicodedata.normalize("NFD", "Café")
        self.save(product_layout=layout(ungrouped=[ProductInput(name=f"  {decomposed}\t", type="cash")]),
                  categories=[CategoryInput(name=" Svago ")])
        self.assertEqual(self.product("Café")["name_key"], "café")
        self.assertEqual([c.name for c in self.current_categories()], ["Svago"])

    def test_a_request_without_sections_is_refused_without_a_new_revision(self) -> None:
        error = self.assertRefused("data.invalid")
        self.assertIn("'settings'", str(error))


class AcceptanceSettingsThenMovement(SettingsTestCase):
    def test_product_created_by_save_settings_takes_a_movement_from_save_movement(self) -> None:
        """Acceptance: no SQL writes a product; the movement is saved on the product just created."""
        revision = self.save(product_layout=layout(ungrouped=[ProductInput(name="Checking", type="checking")]),
                             categories=[CategoryInput(name="Food")])
        product_id = self.id_of("products", "Checking")  # read back, like the GUI
        category_id = self.id_of("categories", "Food")
        saved = ledger.save_movement(self.db, revision, product_id=product_id, kind="expense", amount_minor=1250,
                                     date="2026-11-23", description="Groceries", category_id=category_id)
        self.assertEqual(saved.revision, revision + 1)
        self.reopen()
        self.assertEqual(self.db.execute(
            "SELECT t.product_id, t.amount_minor, t.category_id, p.name, p.type FROM transactions t"
            " JOIN products p ON p.id = t.product_id WHERE t.id = ?", (saved.id,)).fetchone(),
            (product_id, -1250, category_id, "Checking", "checking"))
        self.assertEqual(self.revision, saved.revision)
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])


class EditSettings(SettingsTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.standard_settings()
        self.checking = self.id_of("products", "Checking")
        self.food = self.id_of("categories", "Food")
        self.movement = self.add_movement(self.checking, category_id=self.food)

    def edit_product(self, target: str, **changes) -> None:
        current = self.current_layout()
        groups = [replace(g, products=[replace(p, **changes) if p.name == target else p for p in g.products])
                  for g in current.groups]
        ungrouped = [replace(p, **changes) if p.name == target else p for p in current.ungrouped_products]
        self.save(product_layout=replace(current, groups=groups, ungrouped_products=ungrouped))

    def test_rename_type_goal_and_opening_balance_change_without_touching_movements(self) -> None:
        movements = self.table("transactions")
        self.edit_product("Checking", name="Main account", type="cash")
        self.assertEqual(self.product("Main account")["id"], self.checking)
        self.assertEqual(self.product("Main account")["type"], "cash")
        self.edit_product("Main account", opening_date=None, opening_balance_minor=None)
        self.assertEqual(self.product("Main account")["opening_date"], None)
        self.edit_product("Main account", opening_date="2025-12-31", opening_balance_minor=-2500)
        self.assertEqual(self.product("Main account")["opening_balance_minor"], -2500)
        goals = [dict(savings_mode="percentage", savings_bps=10_000, savings_fixed_minor=0),
                 dict(savings_mode="fixed", savings_bps=0, savings_fixed_minor=10**13),
                 dict(savings_mode="none", savings_bps=0, savings_fixed_minor=0)]
        for goal in goals:
            with self.subTest(goal=goal):
                self.edit_product("Main account", **goal)
                stored = self.product("Main account")
                self.assertEqual({k: stored[k] for k in goal}, goal)
        self.assertEqual(self.table("transactions"), movements, "a settings save changed a movement")

    def test_goal_values_must_match_the_mode(self) -> None:
        wrong = [dict(savings_mode="none", savings_bps=1), dict(savings_mode="none", savings_fixed_minor=1),
                 dict(savings_mode="percentage", savings_bps=0), dict(savings_mode="percentage", savings_bps=10_001),
                 dict(savings_mode="percentage", savings_bps=100, savings_fixed_minor=1),
                 dict(savings_mode="fixed", savings_fixed_minor=0),
                 dict(savings_mode="fixed", savings_fixed_minor=10**13 + 1),
                 dict(savings_mode="fixed", savings_fixed_minor=100, savings_bps=1),
                 dict(savings_mode="weekly"), dict(savings_mode="percentage", savings_bps=12.5),
                 dict(savings_mode="fixed", savings_fixed_minor=True)]
        for goal in wrong:
            with self.subTest(goal=goal):
                changed = replace(ProductInput(name="Extra", type="cash"), **goal)
                current = self.current_layout()
                self.assertRefused("data.invalid", product_layout=replace(
                    current, ungrouped_products=[*current.ungrouped_products, changed]))

    def test_product_fields_are_checked(self) -> None:
        wrong = [dict(type="savings"), dict(type="Checking"), dict(opening_date="2026-01-01"),
                 dict(opening_balance_minor=100), dict(opening_date="2026-02-30", opening_balance_minor=1),
                 dict(opening_date="1899-12-31", opening_balance_minor=1),
                 dict(opening_date="2026-01-01", opening_balance_minor=10**13 + 1),
                 dict(opening_date="2026-01-01", opening_balance_minor=1.0)]
        for fields in wrong:
            with self.subTest(fields=fields):
                current = self.current_layout()
                product = replace(ProductInput(name="Extra", type="cash"), **fields)
                self.assertRefused("data.invalid", product_layout=replace(
                    current, ungrouped_products=[*current.ungrouped_products, product]))

    def test_error_messages_do_not_repeat_the_name(self) -> None:
        secret_name = "Conto segreto " + "x" * 80
        with self.assertRaises(StorageError) as caught:
            self.save(categories=[CategoryInput(name=secret_name)])
        self.assertNotIn("segreto", str(caught.exception))


class Reorder(SettingsTestCase):
    """Swaps and moves under the schema's immediate UNIQUE constraints, on the real encrypted database."""

    def setUp(self) -> None:
        super().setUp()
        self.standard_settings()

    def test_groups_and_products_swap_positions(self) -> None:
        current = self.current_layout()
        bank, cash = current.groups
        swapped_bank = replace(bank, products=list(reversed(bank.products)))
        self.save(product_layout=replace(current, groups=[cash, swapped_bank]))
        self.assertEqual(self.display_order(), ["Cash", "Wallet", "-", "Coins", "Bank", "Card", "Checking"])
        self.assertEqual([r[0] for r in self.db.execute("SELECT position FROM product_groups ORDER BY position")],
                         [0, 1])

    def test_product_in_use_moves_between_groups_and_keeps_its_id_and_movements(self) -> None:
        checking = self.id_of("products", "Checking")
        movement = self.add_movement(checking)
        planned = self.add_planned(checking)
        current = self.current_layout()
        bank, cash = current.groups
        moved = bank.products[0]
        self.save(product_layout=replace(current, groups=[
            replace(bank, products=bank.products[1:]), replace(cash, products=[moved, *cash.products])]))
        self.assertEqual(self.display_order(), ["Bank", "Card", "-", "Coins", "Cash", "Checking", "Wallet"])
        self.assertEqual(self.product("Checking")["id"], checking)
        self.assertEqual(self.db.execute("SELECT product_id FROM transactions WHERE id = ?", (movement,)).fetchone(),
                         (checking,))
        self.assertEqual(self.db.execute("SELECT product_id FROM planned WHERE id = ?", (planned,)).fetchone(),
                         (checking,))

    def test_products_move_into_and_out_of_the_ungrouped_block_which_moves_among_groups(self) -> None:
        current = self.current_layout()
        bank, cash = current.groups
        coins = current.ungrouped_products[0]
        self.save(product_layout=layout(
            [replace(bank, products=[coins, *bank.products]), replace(cash, products=[])], [cash.products[0]],
            ungrouped_position=2))
        self.assertEqual(self.display_order(), ["Bank", "Coins", "Checking", "Card", "Cash", "-", "Wallet"])
        self.reopen()
        current = self.current_layout()
        self.save(product_layout=replace(current, ungrouped_position=0))
        self.assertEqual(self.display_order()[:2], ["-", "Wallet"])

    def test_ungrouped_position_ranges_from_zero_to_the_number_of_groups(self) -> None:
        current = self.current_layout()
        for wrong in (-1, 3, True, 1.0, None):
            with self.subTest(ungrouped_position=wrong):
                self.assertRefused("data.invalid", product_layout=replace(current, ungrouped_position=wrong))

    def test_two_products_two_groups_and_two_categories_swap_names(self) -> None:
        current = self.current_layout()
        bank, cash = current.groups
        checking, card = bank.products
        food, home = self.current_categories()
        self.save(
            product_layout=replace(current, groups=[
                replace(bank, name="Cash", products=[replace(checking, name="Card"), replace(card, name="Checking")]),
                replace(cash, name="Bank")]),
            categories=[replace(food, name="Home"), replace(home, name="Food")])
        self.assertEqual(self.id_of("products", "Card"), checking.id)
        self.assertEqual(self.id_of("products", "Checking"), card.id)
        self.assertEqual(self.id_of("product_groups", "Cash"), bank.id)
        self.assertEqual(self.id_of("categories", "Home"), food.id)
        self.assertEqual(self.product("Card")["name_key"], "card")

    def test_a_removed_name_can_be_reused_by_a_new_object_in_the_same_save(self) -> None:
        current = self.current_layout()
        bank, cash = current.groups
        self.save(product_layout=replace(current, groups=[
            bank, GroupInput(name="Cash", products=cash.products)]))  # old Cash group deleted, new one created
        self.assertNotEqual(self.id_of("product_groups", "Cash"), cash.id)
        self.assertEqual(self.product("Wallet")["id"], cash.products[0].id)


class Sections(SettingsTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.standard_settings()
        self.food = self.id_of("categories", "Food")
        self.movement = self.add_movement(self.id_of("products", "Checking"), category_id=self.food)

    def test_layout_alone_leaves_categories_unchanged(self) -> None:
        categories, transactions = self.table("categories"), self.table("transactions")
        self.save(product_layout=replace(self.current_layout(), ungrouped_position=0))
        self.assertEqual(self.table("categories"), categories)
        self.assertEqual(self.table("transactions"), transactions)

    def test_categories_alone_leave_groups_products_and_ungrouped_position_unchanged(self) -> None:
        before = (self.table("product_groups"), self.table("products"), self.current_layout().ungrouped_position)
        self.save(categories=[*self.current_categories(), CategoryInput(name="Travel")])
        after = (self.table("product_groups"), self.table("products"), self.current_layout().ungrouped_position)
        self.assertEqual(after, before)

    def test_empty_list_empties_the_section_unlike_an_omitted_section(self) -> None:
        self.save(categories=[])
        self.assertEqual(self.table("categories"), [])
        self.assertIsNone(self.db.execute("SELECT category_id FROM transactions").fetchone()[0])
        self.assertEqual(len(self.table("products")), 4)

    def test_empty_layout_deletes_unused_products_and_groups(self) -> None:
        checking = self.id_of("products", "Checking")
        self.save(product_layout=layout(ungrouped=[ProductInput(id=checking, name="Checking", type="checking")]))
        self.assertEqual(self.table("product_groups"), [])
        self.assertEqual(self.display_order(), ["-", "Checking"])


class Identity(SettingsTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.standard_settings()

    def test_unknown_wrong_or_repeated_identifiers_are_refused(self) -> None:
        current = self.current_layout()
        bank, cash = current.groups
        coins = current.ungrouped_products[0]
        food, home = self.current_categories()
        new_id = secrets.token_hex(16)
        cases = {
            "unknown product": dict(product_layout=replace(current, ungrouped_products=[replace(coins, id=new_id)])),
            "unknown group": dict(product_layout=replace(current, groups=[replace(bank, id=new_id), cash])),
            "group id as product": dict(product_layout=replace(current, ungrouped_products=[
                replace(coins, id=bank.id)])),
            "category id as group": dict(product_layout=replace(current, groups=[replace(bank, id=food.id), cash])),
            "product id as category": dict(categories=[replace(food, id=coins.id), home]),
            "repeated product": dict(product_layout=replace(current, ungrouped_products=[
                coins, replace(coins, name="Coins 2")])),
            "repeated group": dict(product_layout=replace(current, groups=[bank, replace(bank, name="Other",
                                                                                     products=[])])),
            "repeated category": dict(categories=[food, replace(food, name="Other")]),
            "uppercase id": dict(categories=[replace(food, id=food.id.upper()), home]),
            "integer id": dict(categories=[replace(food, id=12345), home]),
            "short id": dict(categories=[replace(food, id=food.id[:31]), home]),
        }
        for label, sections in cases.items():
            with self.subTest(label):
                self.assertRefused("data.invalid", **sections)

    def test_wrong_container_types_are_refused(self) -> None:
        current = self.current_layout()
        cases = [dict(product_layout={"groups": []}), dict(categories="Food"), dict(categories=[{"name": "Food"}]),
                 dict(categories=[GroupInput(name="Food", products=[])]),
                 dict(product_layout=replace(current, groups=None)),
                 dict(product_layout=replace(current, ungrouped_products=[CategoryInput(name="X")])),
                 dict(product_layout=replace(current, groups=[CategoryInput(name="X")]))]
        for sections in cases:
            with self.subTest(sections=sections):
                self.assertRefused("data.invalid", **sections)

    def test_known_id_keeps_the_object_and_new_object_gets_a_new_id(self) -> None:
        before = {name: self.id_of("products", name) for name in ("Checking", "Card", "Wallet", "Coins")}
        current = self.current_layout()
        self.save(product_layout=replace(current, ungrouped_products=[
            *current.ungrouped_products, ProductInput(name="Spare", type="wallet")]))
        after = {name: self.id_of("products", name) for name in before}
        self.assertEqual(after, before)
        self.assertNotIn(self.id_of("products", "Spare"), before.values())


class Names(SettingsTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.standard_settings()

    def test_equal_names_are_refused_in_every_section(self) -> None:
        current = self.current_layout()
        bank, cash = current.groups
        nfd = unicodedata.normalize("NFD", "Caffè")
        cases = {
            "product case, other group": replace(current, groups=[
                bank, replace(cash, products=[*cash.products, ProductInput(name="CHECKING", type="cash")])]),
            "product in ungrouped block": replace(current, ungrouped_products=[
                *current.ungrouped_products, ProductInput(name="wallet", type="cash")]),
            "product NFC/NFD": replace(current, ungrouped_products=[
                ProductInput(name="Caffè", type="cash"), ProductInput(name=nfd, type="cash")]),
            "product ß/ss": replace(current, ungrouped_products=[
                ProductInput(name="Straße", type="cash"), ProductInput(name="STRASSE", type="cash")]),
            "group case": replace(current, groups=[bank, replace(cash, name=" bank ")]),
        }
        for label, wanted in cases.items():
            with self.subTest(label):
                self.assertRefused("data.invalid", product_layout=wanted)
        self.assertRefused("data.invalid", categories=[CategoryInput(name="Straße"), CategoryInput(name="strasse")])

    def test_a_group_and_a_product_may_share_a_name(self) -> None:
        current = self.current_layout()
        self.save(product_layout=replace(current, groups=[replace(current.groups[0], name="Checking"),
                                                          current.groups[1]]))
        self.assertEqual(self.current_layout().groups[0].name, "Checking")

    def test_name_length_and_type(self) -> None:
        for wrong in ("", "   ", "\t\n", "x" * 81, None, 7):
            with self.subTest(name=wrong):
                self.assertRefused("data.invalid", categories=[CategoryInput(name=wrong)])
        self.save(categories=[CategoryInput(name="y" * 80), CategoryInput(name=" " + "z" * 80 + " ")])
        self.assertEqual(sorted(len(c.name) for c in self.current_categories()), [80, 80])


class ProductInUse(SettingsTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.standard_settings()

    def without(self, name: str) -> ProductLayout:
        current = self.current_layout()
        return replace(current, groups=[replace(g, products=[p for p in g.products if p.name != name])
                                        for g in current.groups],
                       ungrouped_products=[p for p in current.ungrouped_products if p.name != name])

    def test_product_with_movements_and_planned_items_is_not_deleted(self) -> None:
        checking = self.id_of("products", "Checking")
        self.add_movement(checking)
        self.add_movement(checking, amount=2000)
        self.add_planned(checking)
        error = self.assertRefused("product.in_use", product_layout=self.without("Checking"),
                                   categories=[])  # the other section is rolled back too
        self.assertIsInstance(error, settings.ProductInUseError)
        self.assertEqual((error.product_id, error.movement_count, error.forecast_count), (checking, 2, 1))

    def test_planned_items_alone_and_transfer_sides_count(self) -> None:
        card, wallet = self.id_of("products", "Card"), self.id_of("products", "Wallet")
        self.add_planned(card)
        error = self.assertRefused("product.in_use", product_layout=self.without("Card"))
        self.assertEqual((error.movement_count, error.forecast_count), (0, 1))
        transfer_id = secrets.token_hex(16)
        sql = ("INSERT INTO transactions (id, product_id, date, kind, amount_minor, transfer_id, transfer_leg,"
               " transfer_peer_leg, transfer_peer_amount_minor, description, created_at, updated_at)"
               " VALUES (?, ?, '2026-11-02', 'transfer', ?, ?, ?, ?, ?, 'Move', ?, ?)")
        self.fixture([(sql, (secrets.token_hex(16), card, -300, transfer_id, "out", "in", 300, TIMESTAMP, TIMESTAMP)),
                      (sql, (secrets.token_hex(16), wallet, 300, transfer_id, "in", "out", -300, TIMESTAMP,
                             TIMESTAMP))])
        error = self.assertRefused("product.in_use", product_layout=self.without("Wallet"))
        self.assertEqual((error.movement_count, error.forecast_count), (1, 0))

    def test_unused_product_is_deleted(self) -> None:
        self.add_movement(self.id_of("products", "Checking"))
        self.save(product_layout=self.without("Coins"))
        self.assertEqual(self.db.execute("SELECT count(*) FROM products WHERE name = 'Coins'").fetchone(), (0,))


class CategoryRemoval(SettingsTestCase):
    def test_movements_and_planned_items_become_to_classify_and_rules_go(self) -> None:
        self.standard_settings()
        checking = self.id_of("products", "Checking")
        food, home = self.id_of("categories", "Food"), self.id_of("categories", "Home")
        movement = self.add_movement(checking, amount=4200, category_id=food)
        other_movement = self.add_movement(checking, amount=100, category_id=home)
        planned = self.add_planned(checking, category_id=food)
        food_rule, home_rule = self.add_rule(food, "market"), self.add_rule(home, "rent")
        before = self.db.execute("SELECT amount_minor, date, description, change_count FROM transactions WHERE id = ?",
                                 (movement,)).fetchone()
        other_before = self.db.execute("SELECT * FROM transactions WHERE id = ?", (other_movement,)).fetchone()
        self.save(categories=[CategoryInput(id=home, name="Home")])
        self.reopen()
        after = self.db.execute("SELECT amount_minor, date, description, change_count, category_id FROM transactions"
                                " WHERE id = ?", (movement,)).fetchone()
        self.assertEqual(after, (*before[:3], before[3] + 1, None))
        self.assertEqual(self.db.execute("SELECT * FROM transactions WHERE id = ?", (other_movement,)).fetchone(),
                         other_before)
        self.assertEqual(self.db.execute("SELECT category_id, amount_minor FROM planned WHERE id = ?",
                                         (planned,)).fetchone(), (None, -500))
        self.assertEqual([r[0] for r in self.table("rules")], [home_rule])
        self.assertNotEqual(food_rule, home_rule)

    def test_omitted_categories_section_deletes_nothing(self) -> None:
        self.standard_settings()
        food = self.id_of("categories", "Food")
        self.add_rule(food)
        before = (self.table("categories"), self.table("rules"))
        self.save(product_layout=self.current_layout())
        self.assertEqual((self.table("categories"), self.table("rules")), before)


class RevisionAndRollback(SettingsTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.standard_settings()

    def test_stale_revision_is_a_conflict(self) -> None:
        self.assertRefused("data.conflict", categories=[], expected_revision=self.revision - 1)
        for wrong in (-1, True, 1.0, "3"):
            with self.subTest(expected_revision=wrong):
                self.assertRefused("data.invalid", categories=[], expected_revision=wrong)

    def test_failure_on_the_second_product_rolls_back_every_write(self) -> None:
        current = self.current_layout()
        bank, cash = current.groups
        # Test-only TEMP trigger (not part of the schema): the second product write fails, after the parking
        # updates, the first product and the group writes.
        self.db.execute("CREATE TEMP TRIGGER fail_second BEFORE UPDATE OF name ON main.products"
                        " WHEN NEW.name = 'Card 2' BEGIN SELECT RAISE(ABORT, 'injected'); END")
        wanted = replace(current, groups=[
            replace(cash, name="Cash 2"),
            replace(bank, name="Bank 2", products=[replace(p, name=p.name + " 2") for p in bank.products])],
            ungrouped_products=[], ungrouped_position=0)  # Coins would be deleted
        before = self.snapshot()
        with self.assertRaises(Exception) as caught:
            self.save(product_layout=wanted, categories=[])
        self.assertIn("injected", str(caught.exception))
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(self.snapshot(), before)
        self.db.execute("DROP TRIGGER temp.fail_second")
        self.reopen()
        self.assertEqual(self.snapshot(), before)

    def test_failure_in_categories_rolls_back_the_layout(self) -> None:
        current = self.current_layout()
        self.db.execute("CREATE TEMP TRIGGER fail_category BEFORE INSERT ON main.categories"
                        " BEGIN SELECT RAISE(ABORT, 'injected'); END")
        self.addCleanup(self.db.execute, "DROP TRIGGER IF EXISTS temp.fail_category")
        before = self.snapshot()
        with self.assertRaises(Exception):
            self.save(product_layout=replace(current, groups=list(reversed(current.groups))),
                      categories=[CategoryInput(name="New")])
        self.assertEqual(self.snapshot(), before)

    def test_invalid_second_object_is_refused_before_any_write(self) -> None:
        current = self.current_layout()
        self.assertRefused("data.invalid", product_layout=replace(current, ungrouped_products=[
            ProductInput(name="Fine", type="cash"), ProductInput(name="Bad", type="cash", savings_bps=5)]))

    def test_failure_at_the_revision_step_rolls_back_and_the_session_stays_usable(self) -> None:
        """The last statement of storage.write fails after every settings write: nothing stays, the next save works."""
        self.db.execute("CREATE TEMP TRIGGER fail_revision BEFORE UPDATE OF data_revision ON main.meta"
                        " BEGIN SELECT RAISE(ABORT, 'injected'); END")
        before = self.snapshot()
        with self.assertRaises(Exception):
            self.save(categories=[])
        self.db.execute("DROP TRIGGER temp.fail_revision")
        self.assertEqual(self.snapshot(), before)
        self.save(categories=[])
        self.assertEqual(self.table("categories"), [])


class Rules(SettingsTestCase):
    """Increment 2: classification rules in the same `save_settings` (; list order = priority)."""

    def setUp(self) -> None:
        super().setUp()
        self.standard_settings()
        self.food, self.home = self.id_of("categories", "Food"), self.id_of("categories", "Home")

    def rules(self) -> list[tuple]:
        return self.db.execute("SELECT id, position, pattern, category_id FROM rules ORDER BY position").fetchall()

    def test_bulk_delete_failure_after_actual_rule_removal_rolls_back(self) -> None:
        self.add_rule(self.food, "market")
        self.add_rule(self.home, "rent")
        self.add_movement(self.id_of("products", "Checking"), category_id=self.food)
        before = self.snapshot()
        replace_rules = settings._replace_rules

        def fail_after_delete(db, rules, kept_categories):
            replace_rules(db, rules, kept_categories)
            self.assertEqual(db.execute("SELECT count(*) FROM rules").fetchone()[0], 0)
            raise StorageError("data.invalid", "Synthetic failure after actual deletion")

        with patch.object(settings, "_replace_rules", side_effect=fail_after_delete):
            with self.assertRaises(StorageError):
                self.save(rules=[])
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(self.snapshot(), before)
        self.reopen()
        self.assertEqual(self.snapshot(), before)

    def test_product_movement_then_rule_without_sql_and_read_back_from_the_encrypted_file(self) -> None:
        """Acceptance: product and category by save_settings, movement by save_movement, rule
        by save_settings again; no SQL writes any of them."""
        checking = self.id_of("products", "Checking")
        movement = self.add_movement(checking, category_id=self.food)
        financial = (self.table("transactions"), self.table("planned"), self.table("plan_matches"))
        others = (self.table("product_groups"), self.table("products"), self.table("categories"))
        revision = self.revision
        self.assertEqual(self.save(rules=[RuleInput(pattern="Esselunga", category_id=self.food)]), revision + 1)
        self.reopen()
        (rule_id, position, pattern, category_id), = self.rules()
        self.assertRegex(rule_id, r"\A[0-9a-f]{32}\Z")
        self.assertEqual((position, pattern, category_id), (0, "Esselunga", self.food))
        self.assertEqual((self.table("transactions"), self.table("planned"), self.table("plan_matches")), financial)
        self.assertEqual((self.table("product_groups"), self.table("products"), self.table("categories")), others)
        self.assertEqual(self.db.execute("SELECT category_id FROM transactions WHERE id = ?", (movement,)).fetchone(),
                         (self.food,), "saving a rule must not classify existing movements")
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_rules_are_updated_reordered_deleted_and_added_in_one_save(self) -> None:
        first, second, third = (self.add_rule(self.food, "a"), self.add_rule(self.home, "b"),
                                self.add_rule(self.food, "c"))
        self.save(rules=[RuleInput(id=third, pattern="c", category_id=self.food),
                         RuleInput(id=first, pattern="  A changed ", category_id=self.home),
                         RuleInput(pattern="new", category_id=self.food)])  # second is deleted
        rows = self.rules()
        # the updated pattern "  A changed " is stored without outer spaces
        self.assertEqual([row[:3] for row in rows[:2]], [(third, 0, "c"), (first, 1, "A changed")])
        self.assertEqual(rows[1][3], self.home)
        self.assertEqual((rows[2][1], rows[2][2]), (2, "new"))
        self.assertNotIn(second, [row[0] for row in rows])
        self.reopen()
        self.assertEqual(self.rules(), rows)

    def test_two_rules_swap_priority(self) -> None:
        first, second = self.add_rule(self.food, "a"), self.add_rule(self.home, "b")
        self.save(rules=list(reversed(self.current_rules())))
        self.assertEqual([row[0] for row in self.rules()], [second, first])

    def test_patterns_are_normalized_and_may_repeat(self) -> None:
        # The stored form of each pattern is tested in RulePatternNormalization.
        self.save(rules=[RuleInput(pattern="shop", category_id=self.food),
                         RuleInput(pattern="shop", category_id=self.home),
                         RuleInput(pattern=" Cafe\u0301 ", category_id=self.food),  # outer spaces, NFD
                         RuleInput(pattern="x" * 200, category_id=self.home)])
        self.assertEqual([row[2] for row in self.rules()], ["shop", "shop", "Caf\u00e9", "x" * 200])

    def test_rules_section_alone_leaves_every_other_section_unchanged(self) -> None:
        self.add_movement(self.id_of("products", "Card"), category_id=self.home)
        tables = ("product_groups", "products", "categories", "transactions", "planned")
        before = [self.table(name) for name in tables]
        position = self.current_layout().ungrouped_position
        self.save(rules=[RuleInput(pattern="rent", category_id=self.home)])
        self.assertEqual([self.table(name) for name in tables], before)
        self.assertEqual(self.current_layout().ungrouped_position, position)

    def test_omitted_rules_stay_and_an_empty_list_deletes_only_rules(self) -> None:
        self.add_rule(self.food)
        rules = self.table("rules")
        self.save(categories=[*self.current_categories(), CategoryInput(name="Travel")],
                  product_layout=self.current_layout())
        self.assertEqual(self.table("rules"), rules)
        categories = self.table("categories")
        self.save(rules=[])
        self.assertEqual(self.table("rules"), [])
        self.assertEqual(self.table("categories"), categories)

    def test_deleted_category_takes_only_its_rules_when_rules_are_omitted(self) -> None:
        self.add_rule(self.food, "market")
        home_rule = self.add_rule(self.home, "rent")
        self.save(categories=[CategoryInput(id=self.home, name="Home")])  # Food deleted, rules section omitted
        self.assertEqual([row[0] for row in self.rules()], [home_rule])

    def test_rule_moved_off_a_category_deleted_in_the_same_save_is_kept(self) -> None:
        rule = self.add_rule(self.food, "market")
        self.save(categories=[CategoryInput(id=self.home, name="Home")],
                  rules=[RuleInput(id=rule, pattern="market", category_id=self.home)])
        self.assertEqual(self.rules(), [(rule, 0, "market", self.home)])

    def test_rule_pointing_to_a_category_deleted_in_the_same_save_is_refused(self) -> None:
        rule = self.add_rule(self.food, "market")
        for rules in ([RuleInput(id=rule, pattern="market", category_id=self.food)],
                      [RuleInput(pattern="new", category_id=self.food)]):
            with self.subTest(rules=rules):
                error = self.assertRefused("data.invalid", categories=[CategoryInput(id=self.home, name="Home")],
                                           rules=rules)
                self.assertIn("deleted by this same save", str(error))

    def test_wrong_rules_are_refused_without_writing(self) -> None:
        rule = self.add_rule(self.food, "market")
        unknown = secrets.token_hex(16)
        product = self.id_of("products", "Checking")
        cases = {
            "unknown rule id": [RuleInput(id=unknown, pattern="a", category_id=self.food)],
            "category id as rule id": [RuleInput(id=self.food, pattern="a", category_id=self.food)],
            "repeated rule id": [RuleInput(id=rule, pattern="a", category_id=self.food),
                                 RuleInput(id=rule, pattern="b", category_id=self.food)],
            "uppercase rule id": [RuleInput(id=rule.upper(), pattern="a", category_id=self.food)],
            "integer rule id": [RuleInput(id=7, pattern="a", category_id=self.food)],
            "unknown category": [RuleInput(pattern="a", category_id=unknown)],
            "product id as category": [RuleInput(pattern="a", category_id=product)],
            "missing category": [RuleInput(pattern="a", category_id=None)],
            "empty pattern": [RuleInput(pattern="", category_id=self.food)],
            "blank pattern": [RuleInput(pattern=" \t\n", category_id=self.food)],
            "pattern too long": [RuleInput(pattern="x" * 201, category_id=self.food)],
            "pattern not text": [RuleInput(pattern=12, category_id=self.food)],
            "not a RuleInput": [CategoryInput(name="a")],
            "valid then invalid": [RuleInput(pattern="ok", category_id=self.food),
                                   RuleInput(pattern="a", category_id=unknown)],
            "not a list": {"pattern": "a"},
        }
        for label, rules in cases.items():
            with self.subTest(label):
                self.assertRefused("data.invalid", rules=rules)

    def test_stale_revision_is_a_conflict(self) -> None:
        self.assertRefused("data.conflict", rules=[], expected_revision=self.revision - 1)

    def test_failure_on_a_rule_rolls_back_every_section_of_the_save(self) -> None:
        first, second = self.add_rule(self.food, "a"), self.add_rule(self.home, "b")
        current = self.current_layout()
        # Test-only TEMP trigger: the last rule insert fails after the layout, the rule deletion, the parking and
        # the update of the other rule were written.
        self.db.execute("CREATE TEMP TRIGGER fail_rule BEFORE INSERT ON main.rules WHEN NEW.pattern = 'boom'"
                        " BEGIN SELECT RAISE(ABORT, 'injected'); END")
        before = self.snapshot()
        with self.assertRaises(Exception) as caught:
            self.save(product_layout=replace(current, groups=list(reversed(current.groups))),
                      categories=[CategoryInput(id=self.food, name="Food"), CategoryInput(id=self.home, name="House")],
                      rules=[RuleInput(id=second, pattern="b2", category_id=self.food),
                             RuleInput(pattern="boom", category_id=self.home)])  # first is deleted
        self.assertIn("injected", str(caught.exception))
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(self.snapshot(), before)
        self.db.execute("DROP TRIGGER temp.fail_rule")
        self.reopen()
        self.assertEqual(self.snapshot(), before)
        self.assertEqual([row[0] for row in self.rules()], [first, second])


class RulePatternNormalization(SettingsTestCase):
    """The stored pattern is `str.strip()` then NFC, 1-200 code points after
    both (same fixture as `Rules`: Food and Home categories, standard products)."""

    def setUp(self) -> None:
        super().setUp()
        self.standard_settings()
        self.food, self.home = self.id_of("categories", "Food"), self.id_of("categories", "Home")

    def rules(self) -> list[tuple]:
        return self.db.execute("SELECT id, position, pattern, category_id FROM rules ORDER BY position").fetchall()

    def patterns(self) -> list[str]:
        return [row[2] for row in self.rules()]

    def test_outer_spaces_are_removed_on_create_and_on_update_and_survive_reopening(self) -> None:
        self.save(rules=[RuleInput(pattern="  Esselunga\t", category_id=self.food)])
        (rule_id, _, pattern, _), = self.rules()
        self.assertEqual(pattern, "Esselunga")
        self.save(rules=[RuleInput(id=rule_id, pattern="　 Coop  \n", category_id=self.food)])
        self.reopen()
        self.assertEqual(self.rules(), [(rule_id, 0, "Coop", self.food)])

    def test_nfc_keeps_case_accents_inner_spaces_and_punctuation(self) -> None:
        self.save(rules=[RuleInput(pattern="  Café   BAR  ", category_id=self.food),
                         RuleInput(pattern="ÉCOLE  -  Via   Roma, 3! ", category_id=self.home)])
        self.assertEqual(self.patterns(), ["Café   BAR", "ÉCOLE  -  Via   Roma, 3!"])
        self.assertTrue(all(unicodedata.is_normalized("NFC", text) for text in self.patterns()))

    def test_blank_after_strip_is_refused_without_writing(self) -> None:
        for blank in ("", " ", "\t\n", " 　 "):
            with self.subTest(blank=repr(blank)):
                self.assertRefused("data.invalid", rules=[RuleInput(pattern=blank, category_id=self.food)])

    def test_the_limit_counts_code_points_of_the_normalized_text(self) -> None:
        accepted = {
            "200 after removing outer spaces (204 given)": "  " + "x" * 200 + "  ",
            "300 code points that NFC turns into 150": "é" * 150,
            "200 emoji outside the BMP (400 UTF-16 units)": "\U0001F600" * 200,
            "100 x U+0958 that NFC turns into 200": "क़" * 100,
        }
        refused = {
            "201 after removing outer spaces": " " + "x" * 201 + " ",
            "402 code points that NFC turns into 201": "é" * 201,
            "201 emoji": "\U0001F600" * 201,
            "101 x U+0958 that NFC turns into 202": "क़" * 101,
        }
        for label, text in accepted.items():
            with self.subTest(accepted=label):
                self.save(rules=[RuleInput(pattern=text, category_id=self.food)])
                (stored,) = self.patterns()
                self.assertEqual(stored, unicodedata.normalize("NFC", text.strip()))
                self.assertLessEqual(len(stored), 200)
        for label, text in refused.items():
            with self.subTest(refused=label):
                error = self.assertRefused("data.invalid", rules=[RuleInput(pattern=text, category_id=self.food)])
                self.assertIn("at most 200 characters", str(error))

    def test_existing_texts_are_normalized_only_when_their_rules_are_given(self) -> None:
        rule_id = secrets.token_hex(16)  # a rule stored with outer spaces, written outside save_settings (synthetic)
        self.fixture([("INSERT INTO rules (id, position, pattern, category_id) VALUES (?, 0, ?, ?)",
                       (rule_id, " Café ", self.food))])
        self.save(categories=self.current_categories())  # rules section omitted
        self.save(product_layout=self.current_layout())
        self.assertEqual(self.patterns(), [" Café "], "no retroactive rewriting")
        self.save(rules=self.current_rules())  # the same rule given again: normalized, id/position/category kept
        self.assertEqual(self.rules(), [(rule_id, 0, "Café", self.food)])

    def test_texts_equal_after_normalization_are_still_allowed(self) -> None:
        self.save(rules=[RuleInput(pattern="Café", category_id=self.food),
                         RuleInput(pattern=" Café", category_id=self.home),
                         RuleInput(pattern="Café ", category_id=self.food)])
        rows = self.rules()
        self.assertEqual([(row[1], row[2], row[3]) for row in rows],
                         [(0, "Café", self.food), (1, "Café", self.home), (2, "Café", self.food)])
        self.assertEqual(len({row[0] for row in rows}), 3)

    def test_conflict_and_invalid_pattern_after_other_sections_write_nothing(self) -> None:
        self.add_rule(self.food, "market")
        self.assertRefused("data.conflict", rules=[RuleInput(pattern="  new  ", category_id=self.food)],
                           expected_revision=self.revision - 1)
        self.assertRefused("data.invalid",
                           product_layout=self.current_layout(),
                           categories=[CategoryInput(id=self.food, name="Groceries"),
                                       CategoryInput(id=self.home, name="Home")],
                           rules=[RuleInput(pattern=" ok ", category_id=self.food),
                                  RuleInput(pattern=" 　 ", category_id=self.home)])
        self.assertEqual(self.patterns(), ["market"])

    def test_saving_rules_touches_no_movement_and_keeps_references_valid(self) -> None:
        checking = self.id_of("products", "Checking")
        self.add_movement(checking, category_id=self.food)
        self.add_movement(checking)  # "To classify"
        movements = self.table("transactions")  # includes category_id and change_count
        self.save(rules=[RuleInput(pattern="  Esselunga ", category_id=self.food)])
        self.reopen()
        self.assertEqual(self.table("transactions"), movements)
        self.assertEqual(self.patterns(), ["Esselunga"])
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])


# Import models

DEFINITION_KEYS = ("amount_mode", "columns", "currency_headers", "date_format", "decimal", "delimiter",
                   "description_headers", "header_row", "sheet_names")


def import_model(**changes) -> ImportModelInput:
    """A valid synthetic import model; `changes` replace some of its fields."""
    fields = dict(name="Bank CSV", columns={"date": "Data", "amount": "Importo"}, description_headers=["Descrizione"],
                  currency_headers=["Divisa"], sheet_names=[], header_row=1, amount_mode="signed", delimiter=";",
                  decimal="comma", date_format="dmy")
    fields.update(changes)
    return ImportModelInput(**fields)


def stored_definition(model: ImportModelInput) -> str:
    """The `definition` text of an import model: the configuration only, as canonical `json.dumps` output."""
    return json.dumps({key: getattr(model, key) for key in DEFINITION_KEYS},
                      ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class ImportModelsTestCase(SettingsTestCase):
    def current_models(self) -> list[ImportModelInput]:
        """The stored models as inputs with ids, alphabetically (by name key), like the GUI after reloading."""
        rows = self.db.execute("SELECT id, name, product_type, definition FROM import_models ORDER BY name_key")
        return [ImportModelInput(id=model_id, name=name, product_type=product_type, **json.loads(definition))
                for model_id, name, product_type, definition in rows]

    def financial_tables(self) -> tuple:
        return tuple(self.table(name) for name in ("transactions", "planned", "import_batches", "products",
                                                   "categories", "rules"))

    def add_import_batch(self) -> None:
        """Fixture only: an import batch written with test-only SQL."""
        self.fixture([("INSERT INTO import_batches (id, created_at, file_name, file_sha256, sheet_name, created_count)"
                       " VALUES (?, ?, 'bank.csv', ?, NULL, 1)", (secrets.token_hex(16), TIMESTAMP, "0" * 64))])


class ImportModels(ImportModelsTestCase):
    def test_a_model_is_created_and_read_back_from_the_encrypted_file(self) -> None:
        wanted = import_model(product_type="checking")
        before = self.revision
        self.assertEqual(self.save(import_models=[wanted]), before + 1)
        self.reopen()
        (stored,) = self.current_models()
        self.assertRegex(stored.id, "^[0-9a-f]{32}$")
        self.assertEqual(replace(stored, id=None), wanted)
        definition, valid, key = self.db.execute(
            "SELECT definition, json_valid(definition), name_key FROM import_models").fetchone()
        self.assertEqual(definition, stored_definition(wanted))  # deterministic text, no spaces, sorted keys
        self.assertEqual(valid, 1)
        # Only the configuration: no id, name, product_type or format_version inside the JSON.
        self.assertEqual(tuple(json.loads(definition)), DEFINITION_KEYS)
        self.assertEqual(key, storage.name_key_for("Bank CSV"))

    def test_name_product_type_and_configuration_change_and_the_id_stays(self) -> None:
        self.save(import_models=[import_model()])
        (old,) = self.current_models()
        changed = replace(old, name="Bank XLSX", product_type="wallet", amount_mode="split",
                          columns={"date": "Date", "income": "In", "expense": "Out", "category": "Cat"},
                          description_headers=["Text", "More"], currency_headers=[], sheet_names=["Movimenti"],
                          header_row=None, delimiter="auto", decimal="dot", date_format="auto")
        self.save(import_models=[changed])
        self.reopen()
        self.assertEqual(self.current_models(), [changed])
        self.save(import_models=[replace(changed, product_type=None)])
        self.assertEqual(self.current_models(), [replace(changed, product_type=None)])

    def test_one_model_or_all_models_are_deleted_without_touching_financial_data(self) -> None:
        self.standard_settings()
        self.add_movement(self.id_of("products", "Checking"), category_id=self.id_of("categories", "Food"))
        self.add_import_batch()
        self.save(import_models=[import_model(name="One"), import_model(name="Two")])
        one, two = self.current_models()
        financial = self.financial_tables()
        self.save(import_models=[two])
        self.assertEqual(self.current_models(), [two])
        self.save(import_models=[])
        self.assertEqual(self.table("import_models"), [])
        self.reopen()
        self.assertEqual(self.table("import_models"), [])
        self.assertEqual(self.financial_tables(), financial)

    def test_an_omitted_section_keeps_the_models_and_a_models_only_save_touches_nothing_else(self) -> None:
        self.standard_settings()
        self.add_rule(self.id_of("categories", "Food"))
        others = ("product_groups", "products", "categories", "rules", "transactions", "planned", "plan_matches",
                  "import_batches")
        before = [self.table(name) for name in others]
        self.save(import_models=[import_model()])
        self.assertEqual([self.table(name) for name in others], before)
        models = self.table("import_models")
        self.save(categories=[*self.current_categories(), CategoryInput(name="Travel")])
        self.save(product_layout=replace(self.current_layout(), ungrouped_position=0))
        self.save(rules=[])
        self.assertEqual(self.table("import_models"), models)

    def test_every_section_in_one_save_gives_one_revision(self) -> None:
        self.standard_settings()
        food = self.id_of("categories", "Food")
        before = self.revision
        new_revision = self.save(product_layout=replace(self.current_layout(), ungrouped_position=0),
                                 categories=[*self.current_categories(), CategoryInput(name="Travel")],
                                 rules=[RuleInput(pattern="shop", category_id=food)],
                                 import_models=[import_model()])
        self.assertEqual(new_revision, before + 1)
        self.reopen()
        self.assertEqual(self.revision, before + 1)
        self.assertEqual(self.display_order()[:2], ["-", "Coins"])
        self.assertEqual([c.name for c in self.current_categories()], ["Food", "Home", "Travel"])
        self.assertEqual([r.pattern for r in self.current_rules()], ["shop"])
        self.assertEqual([m.name for m in self.current_models()], ["Bank CSV"])

    def test_models_have_no_position_and_equal_configurations_may_have_different_names(self) -> None:
        columns = [row[1] for row in self.db.execute("PRAGMA table_info(import_models)")]
        self.assertEqual(columns, ["id", "name", "name_key", "product_type", "definition"])
        self.save(import_models=[import_model(name="zeta"), import_model(name="Alfa"), import_model(name="beta")])
        stored = self.current_models()
        self.assertEqual([m.name for m in stored], ["Alfa", "beta", "zeta"])
        self.assertEqual({stored_definition(m) for m in stored}, {stored_definition(import_model())})
        rows = self.table("import_models")
        self.save(import_models=list(reversed(stored)))  # the request order is not stored anywhere
        self.assertEqual(self.table("import_models"), rows)

    def test_two_models_swap_names_and_a_name_may_change_only_its_case(self) -> None:
        self.save(import_models=[import_model(name="A", delimiter=";"), import_model(name="B", delimiter=",")])
        a, b = self.current_models()
        self.save(import_models=[replace(a, name="B"), replace(b, name="A")])
        self.reopen()
        self.assertEqual({m.id: (m.name, m.delimiter) for m in self.current_models()},
                         {a.id: ("B", ";"), b.id: ("A", ",")})
        self.save(import_models=[replace(model, name=model.name.lower()) for model in self.current_models()])
        self.assertEqual([m.name for m in self.current_models()], ["a", "b"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM import_models WHERE name_key LIKE ' %'").fetchone(),
                         (0,), "a row was left parked")

    def test_bank_headers_and_sheet_names_are_stored_exactly_while_the_name_is_normalized(self) -> None:
        """ " Data" and "Data" may be different headers of a real file, so they are kept as given."""
        exact = import_model(
            name="  Banca  Café ",
            columns={"date": " Data", "amount": "Importo ", "note": "Café\tnote"},
            description_headers=["Data", " Data", "DATA", "Café", "Café"],
            currency_headers=[" Divisa　"],
            sheet_names=[" Foglio 1 ", "Ｆoglio"])  # a full-width letter: no NFKC either
        self.save(import_models=[exact])
        self.reopen()
        (stored,) = self.current_models()
        self.assertEqual(stored.name, "Banca  Café")  # the model name: strip + NFC, inner spaces kept
        self.assertEqual(replace(stored, id=None, name=exact.name), exact)
        self.assertEqual(len(stored.description_headers[3]), 5)  # still decomposed: e + combining accent
        self.assertEqual(self.db.execute("SELECT definition FROM import_models").fetchone()[0],
                         stored_definition(exact))


class ImportModelValidation(ImportModelsTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.standard_settings()
        self.save(import_models=[import_model(name="Existing")])
        (self.existing,) = self.current_models()

    def refused(self, *models, **with_sections) -> StorageError:
        """A save of the existing model plus `models` must fail with data.invalid and change nothing."""
        return self.assertRefused("data.invalid", import_models=[self.existing, *models], **with_sections)

    def accepted(self, model: ImportModelInput) -> ImportModelInput:
        """Save the existing model plus `model` and return `model` as stored."""
        self.save(import_models=[self.existing, model])
        (stored,) = [m for m in self.current_models() if m.id != self.existing.id]
        return stored

    def test_unknown_repeated_malformed_or_foreign_identifiers_are_refused(self) -> None:
        category, product = self.id_of("categories", "Food"), self.id_of("products", "Checking")
        cases = {
            "unknown": import_model(id=secrets.token_hex(16)),
            "repeated": replace(self.existing, name="Other"),
            "uppercase": import_model(id=self.existing.id.upper()),
            "short": import_model(id=self.existing.id[:31]),
            "integer": import_model(id=12345),
            "category id": import_model(id=category),
            "product id": import_model(id=product),
        }
        for label, model in cases.items():
            with self.subTest(label):
                self.refused(model)

    def test_names_follow_the_category_name_rule(self) -> None:
        for name in ("", "   ", "x" * 81, 5, None, b"Bank"):
            with self.subTest(name=name):
                self.refused(import_model(name=name))
        for first, second in (("bank", "BANK"), ("Straße", "STRASSE"), ("Café", "Café")):
            with self.subTest(duplicate=(first, second)):
                self.refused(import_model(name=first), import_model(name=second))
        self.refused(import_model(name=" existing "))  # same key as the model kept in the same save
        self.assertEqual(self.accepted(import_model(name="  " + "x" * 80 + " ")).name, "x" * 80)
        self.assertEqual(self.accepted(import_model(name="\U0001F600" * 80)).name, "\U0001F600" * 80)

    def test_columns_are_checked(self) -> None:
        refused = {
            "unknown key": dict(columns={"date": "D", "amount": "A", "value_date": "V"}),
            "no date": dict(columns={"amount": "A"}),
            "signed without amount": dict(columns={"date": "D", "income": "I"}),
            "split without income or expense": dict(columns={"date": "D", "amount": "A"}, amount_mode="split"),
            "not a dictionary": dict(columns=[("date", "D"), ("amount", "A")]),
            "key not text": dict(columns={"date": "D", "amount": "A", 1: "X"}),
            "value not text": dict(columns={"date": None, "amount": "A"}),
            "value blank": dict(columns={"date": "D", "amount": "  "}),
        }
        for label, changes in refused.items():
            with self.subTest(label):
                self.refused(import_model(**changes))
        for columns in ({"date": "D", "income": "I"}, {"date": "D", "expense": "E"},
                        {"date": "D", "income": "I", "expense": "E", "amount": "A"}):
            with self.subTest(split=columns):
                self.assertEqual(self.accepted(import_model(columns=columns, amount_mode="split")).columns, columns)
        signed = {"date": "D", "amount": "A", "category": "Bank category", "note": "Note"}
        self.assertEqual(self.accepted(import_model(columns=signed)).columns, signed)

    def test_each_bank_text_has_1_to_512_code_points_as_given(self) -> None:
        places = {
            "columns": lambda text: import_model(columns={"date": text, "amount": "A"}),
            "description_headers": lambda text: import_model(description_headers=[text]),
            "currency_headers": lambda text: import_model(currency_headers=[text]),
            "sheet_names": lambda text: import_model(sheet_names=[text]),
        }
        for place, build in places.items():
            for text in ("x" * 512, "\U0001F600" * 512, " " + "x" * 510 + " "):  # an emoji is one code point
                with self.subTest(place=place, accepted=len(text)):
                    self.assertEqual(replace(self.accepted(build(text)), id=None), build(text))
            for text in ("", " ", "\t　", "x" * 513, " " + "x" * 512, 5, None, b"Data"):
                with self.subTest(place=place, refused=text if not isinstance(text, str) else len(text)):
                    self.refused(build(text))

    def test_lists_have_the_allowed_number_of_entries(self) -> None:
        for field, minimum in (("description_headers", 1), ("currency_headers", 0), ("sheet_names", 0)):
            for count in sorted({minimum, 1, 64}):
                with self.subTest(field=field, accepted=count):
                    self.assertEqual(len(getattr(self.accepted(import_model(**{field: ["H"] * count})), field)), count)
            for wrong in [["H"] * 65, "Data", None, {"H": 1}] + ([[]] if minimum else []):
                with self.subTest(field=field, refused=wrong if not isinstance(wrong, list) else len(wrong)):
                    self.refused(import_model(**{field: wrong}))
        self.assertEqual(self.accepted(import_model(sheet_names=("One", "Two"))).sheet_names, ["One", "Two"])

    def test_header_row_choices_and_product_type(self) -> None:
        for value in (None, 1, 10_000):
            with self.subTest(header_row=value):
                self.assertEqual(self.accepted(import_model(header_row=value)).header_row, value)
        for value in (0, -1, 10_001, True, False, 1.0, "1"):
            with self.subTest(header_row=value):
                self.refused(import_model(header_row=value))
        allowed = {"amount_mode": ("signed",), "delimiter": ("auto", ";", ",", "\t"),
                   "decimal": ("auto", "comma", "dot"), "date_format": ("auto", "dmy", "mdy", "ymd"),
                   "product_type": (None, "checking", "prepaid_card", "wallet", "cash")}
        for field, values in allowed.items():
            for value in values:
                with self.subTest(field=field, accepted=value):
                    self.assertEqual(getattr(self.accepted(import_model(**{field: value})), field), value)
        wrong = {"amount_mode": ("Signed", "", None), "delimiter": ("tab", "|", ";;", None),
                 "decimal": ("Comma", None), "date_format": ("DMY", "dd/mm/yyyy", None),
                 "product_type": ("savings", "", "Checking", 1)}
        for field, values in wrong.items():
            for value in values:
                with self.subTest(field=field, refused=value):
                    self.refused(import_model(**{field: value}))

    def test_fields_outside_the_contract_cannot_be_given(self) -> None:
        for extra in ("value_date", "format_version", "bank_id", "position"):
            with self.subTest(extra=extra), self.assertRaises(TypeError):
                import_model(**{extra: 1})
        with self.assertRaises(TypeError):  # no invented default: every configuration field must be given
            ImportModelInput(name="M", columns={"date": "D", "amount": "A"}, description_headers=["T"],
                             currency_headers=[], sheet_names=[], amount_mode="signed", delimiter="auto",
                             decimal="auto", date_format="auto")
        portable = {"name": "Bank", "format_version": 1, "columns": {"date": "D", "amount": "A"}}
        for sections in (dict(import_models=[portable]), dict(import_models=[CategoryInput(name="X")]),
                         dict(import_models="Bank"), dict(import_models={"name": "Bank"})):
            with self.subTest(sections=sections):
                self.assertRefused("data.invalid", **sections)

    def test_at_most_200_models(self) -> None:
        self.save(import_models=[import_model(name=f"Model {number:03}") for number in range(200)])
        self.assertEqual(self.db.execute("SELECT count(*) FROM import_models").fetchone(), (200,))
        error = self.assertRefused("data.invalid",
                                   import_models=[*self.current_models(), import_model(name="One more")])
        self.assertIn("'import_models'", str(error))

    def sized_model(self, length: int) -> ImportModelInput:
        """A valid model whose stored definition has exactly `length` characters, built from 512-character headers
        of 'é' (2 bytes in UTF-8, 1 character: the limit counts characters)."""
        description, currency = ["é" * 512] * 64, ["é" * 512] * 64
        excess = len(stored_definition(import_model(description_headers=description, currency_headers=currency)))
        excess -= length
        self.assertGreaterEqual(excess, 0)
        for index in range(63, -1, -1):  # shorten currency headers from the end; each keeps at least 1 character
            cut = min(excess, 511)
            currency[index] = "é" * (512 - cut)
            excess -= cut
            if not excess:
                break
        model = import_model(description_headers=description, currency_headers=currency)
        self.assertEqual(len(stored_definition(model)), length)
        return model

    def test_the_stored_configuration_has_at_most_65536_characters(self) -> None:
        """Every text is within its own limits, but the JSON written to `definition` is too long.
        The engine refuses with data.invalid before SQL; the schema CHECK stays only as a second safety net."""
        error = self.assertRefused("data.invalid", import_models=[self.sized_model(65_537)])
        self.assertIn("'import_models[0]'", str(error))
        quotes = import_model(description_headers=['"' * 512] * 64)  # each quote mark becomes \" in JSON
        self.assertGreater(len(stored_definition(quotes)), 65_536)
        self.refused(quotes)
        at_limit = self.sized_model(65_536)
        self.save(import_models=[at_limit])
        self.reopen()
        self.assertEqual(self.db.execute(
            "SELECT length(definition), length(CAST(definition AS BLOB)) > 65536 FROM import_models").fetchone(),
            (65_536, 1))
        self.assertEqual([replace(m, id=None) for m in self.current_models()], [at_limit])


class ImportModelAtomicity(ImportModelsTestCase):
    def test_bulk_delete_failure_after_actual_model_removal_rolls_back(self) -> None:
        before = self.snapshot()
        replace_models = settings._replace_import_models

        def fail_after_delete(db, models):
            replace_models(db, models)
            self.assertEqual(db.execute("SELECT count(*) FROM import_models").fetchone()[0], 0)
            raise StorageError("data.invalid", "Synthetic failure after actual deletion")

        with patch.object(settings, "_replace_import_models", side_effect=fail_after_delete):
            with self.assertRaises(StorageError):
                self.save(import_models=[])
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(self.snapshot(), before)
        self.reopen()
        self.assertEqual(self.snapshot(), before)

    def setUp(self) -> None:
        super().setUp()
        self.standard_settings()
        self.food = self.id_of("categories", "Food")
        self.add_movement(self.id_of("products", "Checking"), category_id=self.food)
        self.add_import_batch()
        self.save(import_models=[import_model(name="Kept")])

    def other_sections(self) -> dict:
        """Changes to every other section; each one writes before the models step of the transaction."""
        return dict(product_layout=replace(self.current_layout(), ungrouped_position=0),
                    categories=[*self.current_categories(), CategoryInput(name="Travel")],
                    rules=[RuleInput(pattern="shop", category_id=self.food)])

    def test_conflict_and_invalid_models_with_the_other_sections_write_nothing(self) -> None:
        before = self.snapshot()
        self.assertRefused("data.conflict", **self.other_sections(), import_models=[import_model(name="New")],
                           expected_revision=self.revision - 1)
        self.assertRefused("data.invalid", **self.other_sections(), import_models=[import_model(header_row=0)])
        # An unknown id is found inside the transaction, after the other sections have written: all rolled back.
        self.assertRefused("data.invalid", **self.other_sections(),
                           import_models=[import_model(id=secrets.token_hex(16))])
        self.reopen()
        self.assertEqual(self.snapshot(), before)

    def test_a_sql_failure_in_the_models_step_rolls_back_every_section(self) -> None:
        # Test-only TEMP trigger (not part of the schema): the insert of the new model fails after the parking
        # update of the models and after the layout, rules and categories were written.
        self.db.execute("CREATE TEMP TRIGGER fail_model BEFORE INSERT ON main.import_models"
                        " BEGIN SELECT RAISE(ABORT, 'injected'); END")
        (kept,) = self.current_models()
        wanted = dict(**self.other_sections(), import_models=[replace(kept, name="Renamed"), import_model()])
        before = self.snapshot()
        with self.assertRaises(Exception) as caught:
            self.save(**wanted)
        self.assertIn("injected", str(caught.exception))
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(self.snapshot(), before)
        self.db.execute("DROP TRIGGER temp.fail_model")
        self.reopen()
        self.assertEqual(self.snapshot(), before)
        revision = self.revision
        self.assertEqual(self.save(**wanted), revision + 1)  # the session stays usable: the same save now works
        self.assertEqual([m.name for m in self.current_models()], ["Bank CSV", "Renamed"])

    def test_saving_models_touches_no_movement_or_batch_and_keeps_references_valid(self) -> None:
        financial = self.financial_tables()  # movements with amount, category and change_count; import batches
        (kept,) = self.current_models()
        self.save(import_models=[replace(kept, name="Changed"), import_model(name="Second", product_type="cash")])
        self.save(import_models=[])
        self.save(import_models=[import_model()])
        self.reopen()
        self.assertEqual(self.financial_tables(), financial)
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])
        for name, key in self.db.execute("SELECT name, name_key FROM import_models"):
            self.assertEqual(key, storage.name_key_for(name))  # invariant I4
        self.add_movement(self.id_of("products", "Card"))  # settings -> ledger still works
        self.assertEqual(len(self.table("transactions")), 2)


# Lone surrogates: not valid Unicode text

LONE_SURROGATES = {"U+D800": chr(0xD800), "U+DFFF": chr(0xDFFF),
                   "U+D83D U+DE00 (a UTF-16 pair, not one code point)": chr(0xD83D) + chr(0xDE00)}


class LoneSurrogates(ImportModelsTestCase):
    """A Python `str` may hold surrogate code points (U+D800-U+DFFF) that are not characters and cannot be stored
    as UTF-8. Every free text of settings/save must refuse them with data.invalid, never UnicodeEncodeError.
    Labels name the code points; the texts themselves are never printed."""

    def setUp(self) -> None:
        super().setUp()
        self.standard_settings()
        self.food = self.id_of("categories", "Food")
        self.add_movement(self.id_of("products", "Checking"), category_id=self.food)
        self.add_rule(self.food)
        self.save(import_models=[import_model()])

    def cases(self, bad: str) -> dict[str, dict]:
        """One request per free-text field, creating or changing an object; only the text is wrong."""
        current = self.current_layout()
        bank, cash = current.groups
        checking = bank.products[0]
        (rule,) = self.current_rules()
        (model,) = self.current_models()
        categories = self.current_categories()
        models = lambda **changes: [replace(model, **changes)]  # noqa: E731
        return {
            "new group name": dict(product_layout=replace(current, groups=[
                *current.groups, GroupInput(name="G" + bad, products=[])])),
            "changed product name": dict(product_layout=replace(current, groups=[
                replace(bank, products=[replace(checking, name=bad + "Checking"), *bank.products[1:]]), cash])),
            "new category name": dict(categories=[*categories, CategoryInput(name=bad)]),
            "changed category name": dict(categories=[replace(categories[0], name="Food" + bad), *categories[1:]]),
            "new rule pattern": dict(rules=[rule, RuleInput(pattern="shop" + bad, category_id=self.food)]),
            "changed rule pattern": dict(rules=[replace(rule, pattern=" " + bad + " ")]),
            "new model name": dict(import_models=[model, import_model(name="New" + bad)]),
            "changed model name": dict(import_models=models(name=bad + "Bank")),
            "columns value": dict(import_models=models(columns={"date": "Data", "amount": "Importo" + bad})),
            "description header": dict(import_models=models(description_headers=["Descrizione", bad])),
            "currency header": dict(import_models=models(currency_headers=[" " + bad])),
            "sheet name": dict(import_models=models(sheet_names=["Foglio" + bad])),
        }

    def test_every_free_text_refuses_lone_surrogates_with_data_invalid(self) -> None:
        for label, bad in LONE_SURROGATES.items():
            for field, sections in self.cases(bad).items():
                with self.subTest(field, code_points=label):
                    error = self.assertRefused("data.invalid", **sections)  # no write, no open transaction
                    self.assertIn("lone surrogate", str(error))
                    self.assertNotIn(bad[0], str(error))  # the message never repeats the text
                    self.assertIsNone(error.__cause__)
                    self.assertTrue(error.__suppress_context__)  # the encoder's message (quoting it) is dropped

    def test_valid_text_keeps_its_contract(self) -> None:
        """Characters outside the BMP (one code point each), combining marks and NFC behave as before."""
        emoji = "\U0001F600"
        (rule,) = self.current_rules()
        (model,) = self.current_models()
        self.save(categories=[*self.current_categories(), CategoryInput(name=" Café " + emoji)],
                  rules=[replace(rule, pattern=" Café " + emoji + " ")],
                  import_models=[replace(model, name="Banca " + emoji, columns={"date": " Café", "amount": emoji},
                                         sheet_names=[" " + emoji + " "])])
        self.reopen()
        self.assertIn("Café " + emoji, [c.name for c in self.current_categories()])
        self.assertEqual([r.pattern for r in self.current_rules()], ["Café " + emoji])
        (stored,) = self.current_models()
        self.assertEqual(stored.name, "Banca " + emoji)
        # Exact: no strip, no NFC (headers are kept as given)
        self.assertEqual(stored.columns, {"date": " Café", "amount": emoji})
        self.assertEqual(stored.sheet_names, [" " + emoji + " "])

    def test_a_refused_text_rolls_back_the_valid_sections_and_the_session_stays_usable(self) -> None:
        before = self.snapshot()  # revision, settings, movements with change_count, import batches
        omitted = ("categories", "rules", "import_models", "transactions", "import_batches")
        omitted_before = [self.table(name) for name in omitted]
        current = self.current_layout()
        valid_layout = replace(current, ungrouped_position=0)
        (model,) = self.current_models()
        self.assertRefused("data.invalid", product_layout=valid_layout,
                           categories=[*self.current_categories(), CategoryInput(name="Travel")],
                           import_models=[replace(model, sheet_names=["\udfff"])])
        self.reopen()
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])
        revision = self.revision
        self.assertEqual(self.save(product_layout=valid_layout), revision + 1)
        self.assertEqual(self.display_order()[0], "-")
        self.assertEqual([self.table(name) for name in omitted], omitted_before)  # omitted sections stay as they were


if __name__ == "__main__":
    unittest.main()


class BulkCategoryRemoval(SettingsTestCase):
    """The GUI's empty-list contract, with native financial links and an independent SQL oracle."""

    def setUp(self) -> None:
        super().setUp()
        from pecunia import import_commit, import_preview, plans
        self.standard_settings()
        self.food = self.id_of("categories", "Food")
        home = self.id_of("categories", "Home")
        checking, cash = self.id_of("products", "Checking"), self.id_of("products", "Coins")
        model = ImportModelInput(name="Synthetic category file", columns={"date":"Date", "amount":"Amount", "category":"Category"},
                                 description_headers=["Description"], currency_headers=["Currency"], sheet_names=[],
                                 header_row=1, amount_mode="signed", delimiter=";", decimal="dot", date_format="ymd")
        self.save(import_models=[model], rules=[RuleInput(pattern="food", category_id=self.food), RuleInput(pattern="home", category_id=home)])
        self.add_movement(checking, 500, self.food)
        received = ledger.save_movement(self.db, self.revision, product_id=checking, kind="income", amount_minor=1000,
                                       date="2026-11-20", description="Synthetic matched income", category_id=home).id
        self.add_movement(checking, 100)
        planned = plans.save_plan(self.db, self.revision, product_id=checking, kind="income", amount_minor=1000,
                                  date="2026-11-20", description="Synthetic matched plan", category_id=home).id
        plans.match_plan(self.db, self.revision, planned_id=planned, transaction_id=received, accept_differences=False)
        self.add_planned(checking, self.food)
        data = b"Date;Amount;Description;Currency;Category\n2026-11-20;-30.00;Synthetic bank side;EUR;Original bank label\n"
        preview = import_preview.preview_import_duplicates(self.db, data, file_name="synthetic.csv", model=model, product_id=checking)
        result = import_commit.commit_import_movements(self.db, preview, data, file_name="synthetic.csv", model=model,
                 product_id=checking, sheet_name=None, rows=[import_commit.ImportRowChoice(source_row=2, category_id=self.food,
                 confirm_possible=False, confirm_contended=False)], confirm_missing_currency=False)
        self.batch_id = result.batch_id
        imported = self.db.execute("SELECT id FROM transactions WHERE import_batch_id=?", (self.batch_id,)).fetchone()[0]
        counterpart = ledger.save_movement(self.db, self.revision, product_id=cash, kind="income", amount_minor=3000,
                                          date="2026-11-20", description="Synthetic bank counterpart", category_id=home).id
        ledger.link_transfer(self.db, self.revision, a_id=imported, b_id=counterpart)
        self.save(categories=[*self.current_categories(), CategoryInput(name="Unused synthetic")])

    def rows(self, table):
        cursor = self.db.execute("SELECT * FROM " + table + " ORDER BY 1")
        return [dict(zip([column[0] for column in cursor.description], row)) for row in cursor]

    def test_preview_and_single_commit_preserve_finances_provenance_and_links(self):
        before = {name:self.rows(name) for name in ("meta", "products", "product_groups", "categories", "rules", "import_models", "transactions", "planned", "plan_matches", "import_batches")}
        revision = self.revision
        preview = settings.preview_settings(self.db, revision, categories=[])
        self.assertTrue(preview.can_save)
        for item in preview.removed_categories:
            for field, table, column in (("transaction_ids", "transactions", "category_id"),
                                        ("planned_ids", "planned", "category_id"),
                                        ("removed_rule_ids", "rules", "category_id"),
                                        ("previous_category_transaction_ids", "transactions", "category_before_transfer_id")):
                self.assertEqual(set(getattr(item, field)), {row["id"] for row in before[table] if row[column] == item.category_id})
        self.assertEqual(self.revision, revision)
        self.assertEqual({name:self.rows(name) for name in before}, before)
        self.assertEqual(self.save(categories=[]), revision + 1)
        self.assertEqual(self.table("categories"), [])
        self.assertEqual(self.table("rules"), [])
        for name in ("products", "product_groups", "import_models", "plan_matches", "import_batches"):
            self.assertEqual(self.rows(name), before[name])
        for old, new in zip(before["transactions"], self.rows("transactions")):
            affected = old["category_id"] is not None or old["category_before_transfer_id"] is not None
            self.assertEqual(new, old | {"category_id":None, "category_before_transfer_id":None,
                                        "change_count":old["change_count"] + int(affected)})
        for old, new in zip(before["planned"], self.rows("planned")):
            self.assertEqual(new, old | {"category_id":None})
        self.assertEqual(self.rows("meta"), [row | {"data_revision":revision + 1} for row in before["meta"]])
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(self.db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        # Classification changes still require the batch's separate modified-row consent.
        batch = ledger.preview_delete_import_batch(self.db, batch_id=self.batch_id)
        self.assertTrue(batch.needs_second_confirmation)
        self.reopen()
        self.assertEqual(self.table("categories"), [])
        self.assertEqual(self.table("rules"), [])

    def test_injected_failure_after_real_deletes_rolls_back_every_table(self):
        from unittest.mock import patch
        original = settings._replace_categories
        before = self.snapshot()
        def fail_after_deletion(db, wanted):
            original(db, wanted)
            self.assertEqual(db.execute("SELECT count(*) FROM categories").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM rules").fetchone()[0], 0)
            raise RuntimeError("synthetic category rollback")
        with patch.object(settings, "_replace_categories", fail_after_deletion):
            with self.assertRaisesRegex(RuntimeError, "synthetic category rollback"):
                self.save(categories=[])
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(self.snapshot(), before)
        self.reopen()
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(self.db.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_concurrent_new_category_survives_stale_empty_list(self):
        revision = self.revision
        settings.preview_settings(self.db, revision, categories=[])
        self.save(categories=[*self.current_categories(), CategoryInput(name="Concurrent synthetic")])
        self.assertRefused("data.conflict", categories=[], expected_revision=revision)
        self.assertIn("Concurrent synthetic", [row.name for row in self.current_categories()])
