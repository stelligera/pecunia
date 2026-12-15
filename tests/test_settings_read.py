"""Tests of the read-only snapshot of the accounting settings (`pecunia.settings.read_settings`).

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -W error::ResourceWarning -m unittest tests.test_settings_read -v

Every test uses real encrypted SQLCipher profiles under the instance lock (fixtures of `tests/test_settings.py`).
Groups, products, categories, rules and import models are written only with `settings.save_settings`; test-only SQL
is used only for the deliberately damaged rows of the refusal tests. Every expected value is written by hand.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import unittest
from dataclasses import replace
from unittest import mock

import sqlcipher3

from pecunia import ledger, profiles, settings, storage
from pecunia.settings import CategoryInput, GroupInput, ImportModelInput, ProductInput, ProductLayout, RuleInput
from pecunia.storage import StorageError
from tests.test_balances import state
from tests.test_import_commit import RecordingAllStatements
from tests.test_settings import ImportModelsTestCase, import_model, layout

TAB = chr(9)


class SettingsReadTestCase(ImportModelsTestCase):
    """One open, still empty EUR profile (`self.db`) and the helpers of the settings tests."""

    def read(self, connection=None) -> settings.SettingsSnapshot:
        """Read; nothing may change, no transaction may stay open, and the result has the current revision."""
        connection = connection or self.db
        before = state(connection)
        result = settings.read_settings(connection)
        self.assertEqual(state(connection), before, "the reader changed data, the revision or a counter")
        self.assertFalse(connection.in_transaction, "the reader left a transaction open")
        self.assertIsInstance(result, settings.SettingsSnapshot)
        self.assertEqual(result.revision, before[1])
        return result

    def assertReadRefused(self, code: str, connection=None) -> StorageError:
        connection = connection or self.db
        before = state(connection)
        with self.assertRaises(StorageError) as caught:
            settings.read_settings(connection)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        self.assertEqual(state(connection), before, "a refused read changed something")
        self.assertFalse(connection.in_transaction, "a refused read left a transaction open")
        return caught.exception

    def ids(self, table: str) -> dict[str, str]:
        return dict(self.db.execute(f"SELECT name, id FROM {table}").fetchall())

    def damage(self, sql: str, parameters: tuple = ()) -> None:
        """Test-only SQL through storage.write, foreign keys off on this connection: a row the engine never writes."""
        self.db.execute("PRAGMA foreign_keys = OFF")
        try:
            self.fixture([(sql, parameters)])
        finally:
            self.db.execute("PRAGMA foreign_keys = ON")


class FreshProfiles(SettingsReadTestCase):
    def test_a_new_profile_has_no_settings_and_its_own_currency(self) -> None:
        self.assertEqual(self.read(), settings.SettingsSnapshot(
            revision=0, currency_code="EUR",
            product_layout=ProductLayout(groups=(), ungrouped_products=(), ungrouped_position=0),
            categories=(), rules=(), import_models=()))
        other = profiles.create_profile(self.lock, "Bruno", self.password, "CHF")
        connection = profiles.open_profile(self.lock, other.id, self.password)
        self.addCleanup(connection.close)
        self.assertEqual((self.read(connection).currency_code, self.read(connection).revision), ("CHF", 0))


class GroupsAndProducts(SettingsReadTestCase):
    def test_groups_products_and_the_ungrouped_block_in_saved_order(self) -> None:
        self.standard_settings()  # Bank (Checking, Card), Cash (Wallet), ungrouped Coins at position 1
        self.save(product_layout=replace(self.current_layout(), groups=[*self.current_layout().groups,
                                                                        GroupInput(name="Empty", products=[])]))
        groups, products = self.ids("product_groups"), self.ids("products")
        expected = ProductLayout(
            groups=(
                GroupInput(id=groups["Bank"], name="Bank", products=(
                    ProductInput(id=products["Checking"], name="Checking", type="checking", opening_date="2026-01-01",
                                 opening_balance_minor=150_000),
                    ProductInput(id=products["Card"], name="Card", type="prepaid_card", savings_mode="percentage",
                                 savings_bps=1250))),
                GroupInput(id=groups["Cash"], name="Cash", products=(
                    ProductInput(id=products["Wallet"], name="Wallet", type="wallet", savings_mode="fixed",
                                 savings_fixed_minor=5000),)),
                GroupInput(id=groups["Empty"], name="Empty", products=()),  # a group without products stays
            ),
            ungrouped_products=(ProductInput(id=products["Coins"], name="Coins", type="cash"),),
            ungrouped_position=1)
        self.assertEqual(self.read().product_layout, expected)

    def test_reordering_and_moving_products_are_read_back_in_the_new_order(self) -> None:
        self.standard_settings()
        current = self.current_layout()
        bank, cash = current.groups
        checking, card = bank.products
        moved = layout(groups=[replace(cash, products=[*cash.products, checking]), replace(bank, products=[card])],
                       ungrouped=current.ungrouped_products, ungrouped_position=2)
        self.save(product_layout=moved)
        result = self.read().product_layout
        self.assertEqual([g.name for g in result.groups], ["Cash", "Bank"])
        self.assertEqual([[p.name for p in g.products] for g in result.groups], [["Wallet", "Checking"], ["Card"]])
        self.assertEqual(result.ungrouped_position, 2)
        self.assertEqual(result.groups[0].products[1].id, checking.id)  # moved, same id, its opening kept
        self.assertEqual(result.groups[0].products[1].opening_balance_minor, 150_000)

    def test_opening_balances_absent_zero_positive_negative_and_their_limits(self) -> None:
        self.save(product_layout=layout(ungrouped=[
            ProductInput(name="None", type="wallet"),
            ProductInput(name="Zero", type="cash", opening_date="2026-11-10", opening_balance_minor=0),
            ProductInput(name="Max", type="checking", opening_date="1900-01-01", opening_balance_minor=10**13),
            ProductInput(name="Min", type="checking", opening_date="2199-12-31", opening_balance_minor=-10**13),
            ProductInput(name="Cent", type="prepaid_card", opening_date="2026-11-25", opening_balance_minor=-1)]))
        products = {p.name: p for p in self.read().product_layout.ungrouped_products}
        self.assertEqual({name: (p.opening_date, p.opening_balance_minor) for name, p in products.items()},
                         {"None": (None, None), "Zero": ("2026-11-10", 0), "Max": ("1900-01-01", 10**13),
                          "Min": ("2199-12-31", -10**13), "Cent": ("2026-11-25", -1)})
        self.assertTrue(all(type(p.opening_balance_minor) is int for n, p in products.items() if n != "None"))
        self.assertIsNot(products["Zero"].opening_balance_minor, None)  # zero is a configured balance, not "none"

    def test_the_opening_is_the_configuration_not_the_computed_balance(self) -> None:
        self.save(product_layout=layout(ungrouped=[ProductInput(name="P", type="checking", opening_date="2026-11-01",
                                                                opening_balance_minor=100_000)]))
        product_id = self.ids("products")["P"]
        self.add_movement(product_id, amount=2500)  # an expense on 2026-11-20
        (product,) = self.read().product_layout.ungrouped_products
        self.assertEqual(product.opening_balance_minor, 100_000)
        balances = ledger.read_balances(self.db, as_of_date="2026-11-25")
        self.assertEqual(balances.global_balance_minor, 97_500)  # read_balances stays the place of the real balance


class CategoriesAndRules(SettingsReadTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.save(categories=[CategoryInput(name="zeta"), CategoryInput(name="Alfa"), CategoryInput(name="École"),
                              CategoryInput(name="beta"), CategoryInput(name="Caffè ☕")])
        self.category = self.ids("categories")

    def test_every_category_alphabetically_by_name_key_also_unused_ones(self) -> None:
        # Name keys: alfa, beta, caffè ☕, zeta, école (é sorts after z by code point, as stored).
        self.assertEqual(self.read().categories, tuple(CategoryInput(id=self.category[name], name=name)
                                                       for name in ("Alfa", "beta", "Caffè ☕", "zeta", "École")))

    def test_rules_keep_their_priority_and_their_own_category(self) -> None:
        wanted = [RuleInput(pattern="zz", category_id=self.category["Alfa"]),
                  RuleInput(pattern="aa", category_id=self.category["zeta"]),
                  RuleInput(pattern="aa", category_id=self.category["beta"]),  # same text, another category
                  RuleInput(pattern="  Spesa  Bar ", category_id=self.category["École"])]
        self.save(rules=wanted)
        rules = self.read().rules
        self.assertEqual([(r.pattern, r.category_id) for r in rules],
                         [("zz", self.category["Alfa"]), ("aa", self.category["zeta"]), ("aa", self.category["beta"]),
                          ("Spesa  Bar", self.category["École"])])  # priority, not A-Z; stored form (D-A)
        self.assertEqual(len({r.id for r in rules}), 4)
        self.save(rules=[rules[3], rules[0], rules[2], rules[1]])  # a new priority
        self.assertEqual([r.id for r in self.read().rules], [rules[3].id, rules[0].id, rules[2].id, rules[1].id])

    def test_a_deleted_category_takes_its_rules_with_it(self) -> None:
        self.save(rules=[RuleInput(pattern="a", category_id=self.category["Alfa"]),
                         RuleInput(pattern="b", category_id=self.category["beta"])])
        revision = self.revision
        self.save(categories=[c for c in self.current_categories() if c.name != "Alfa"])
        result = self.read()
        self.assertEqual(result.revision, revision + 1)
        self.assertNotIn(self.category["Alfa"], [c.id for c in result.categories])
        self.assertEqual([(r.pattern, r.category_id) for r in result.rules], [("b", self.category["beta"])])


class ImportModels(SettingsReadTestCase):
    def test_every_configuration_field_with_its_optional_values(self) -> None:
        full = import_model(name="Banca completa", product_type="checking",
                            columns={"date": " Data", "amount": "Importo", "income": "Entrate", "expense": "Uscite",
                                     "category": "Categoria", "note": "Note"},
                            description_headers=["Descrizione", "Causale "], currency_headers=["Divisa"],
                            sheet_names=[" Foglio 1 ", "Nov"], header_row=7, delimiter=TAB, decimal="dot",
                            date_format="ymd")
        minimal = import_model(name="alfa minimale", product_type=None, columns={"date": "D", "expense": "U"},
                               description_headers=["T"], currency_headers=[], sheet_names=[], header_row=None,
                               amount_mode="split", delimiter="auto", decimal="auto", date_format="auto")
        self.save(import_models=[full, minimal])
        models = self.ids("import_models")
        expected = (replace(minimal, id=models["alfa minimale"]), replace(full, id=models["Banca completa"]))
        self.assertEqual(self.read().import_models, expected)  # alphabetical; None, [] and exact spaces kept
        stored = dict(self.db.execute("SELECT id, definition FROM import_models").fetchall())
        for model in self.read().import_models:  # the same text the save stored
            self.assertEqual(settings._model_definition(model, "check"), stored[model.id])

    def test_a_stored_model_that_the_save_would_not_write_is_refused(self) -> None:
        self.save(import_models=[import_model()])
        (model_id,) = self.ids("import_models").values()
        (good,) = self.db.execute("SELECT definition FROM import_models").fetchone()
        current_import_definition = good.replace('"amount_mode":"signed"', '"amount_mode":"split_negative_expense"') \
            .replace('"columns":{"amount":"Importo","date":"Data"}', '"columns":{"date":"Data","expense":"Importo"}')
        current = ImportModelInput(name="Bank CSV", **json.loads(current_import_definition))
        # Exactly the text the check writes for the import in progress: only the amount mode keeps it from storage.
        self.assertEqual(settings._model_definition(current, "check", current_import=True), current_import_definition)
        for label, definition in (
            ("unknown key", good[:-1] + ',"extra":1}'),
            ("missing key", good.replace('"header_row":1,', "")),
            ("value the save refuses", good.replace('"amount_mode":"signed"', '"amount_mode":"other"')),
            # A mode only for the current import: Pecunia 1.0.0 refuses it too, so the stored grammar stays strict.
            ("current-import amount mode", current_import_definition),
            ("not an object", "[1, 2]"),
            ("same content, other text", good.replace('"decimal":"comma"', '"decimal": "comma"')),
        ):
            with self.subTest(label):
                self.fixture([("UPDATE import_models SET definition = ? WHERE id = ?", (definition, model_id))])
                self.assertReadRefused("profile.damaged")
        self.fixture([("UPDATE import_models SET definition = ? WHERE id = ?", (good, model_id))])
        self.assertEqual(len(self.read().import_models), 1)  # the restored model reads again


class RoundTrip(SettingsReadTestCase):
    def test_the_snapshot_saved_back_changes_nothing_but_the_revision(self) -> None:
        self.standard_settings()
        category = self.ids("categories")
        self.save(rules=[RuleInput(pattern="shop", category_id=category["Home"]),
                         RuleInput(pattern="bar", category_id=category["Food"])],
                  import_models=[import_model(), import_model(name="Altro", sheet_names=["S"], header_row=None)])
        before, snapshot = self.snapshot(), self.read()
        revision = settings.save_settings(self.db, snapshot.revision, product_layout=snapshot.product_layout,
                                          categories=list(snapshot.categories), rules=list(snapshot.rules),
                                          import_models=list(snapshot.import_models))
        self.assertEqual(revision, snapshot.revision + 1)
        after = self.snapshot()
        self.assertEqual(after[1:], before[1:])  # every settings table byte for byte; meta differs only by revision
        again = self.read()
        self.assertEqual(replace(again, revision=snapshot.revision), snapshot)

    def test_changes_and_deletions_are_read_from_the_new_revision(self) -> None:
        self.standard_settings()
        self.save(import_models=[import_model(), import_model(name="Old")])
        first = self.read()
        self.save(categories=[CategoryInput(id=c.id, name=c.name + " 2") for c in first.categories],
                  import_models=[replace(first.import_models[0], header_row=3)])  # "Bank CSV" kept, "Old" deleted
        second = self.read()
        self.assertEqual(second.revision, first.revision + 1)
        self.assertEqual([c.name for c in second.categories], ["Food 2", "Home 2"])
        self.assertEqual([(m.name, m.header_row) for m in second.import_models], [("Bank CSV", 3)])
        self.assertEqual(self.read(), second)  # repeated reads are identical


class Snapshot(SettingsReadTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.standard_settings()
        self.save(rules=[RuleInput(pattern="shop", category_id=self.ids("categories")["Food"])],
                  import_models=[import_model()])

    def test_one_read_transaction_with_only_selects(self) -> None:
        statements: list[str] = []
        settings.read_settings(RecordingAllStatements(self.db, statements))
        self.assertEqual((statements[0], statements[-1]), ("BEGIN", "ROLLBACK"))
        self.assertTrue(all(s.split()[0].upper() == "SELECT" for s in statements[1:-1]), statements)
        self.assertEqual(len(statements), 2 + 7)  # revision, meta, products, groups, categories, rules, models

    def test_a_transaction_of_the_caller_is_refused_and_left_alone(self) -> None:
        self.db.execute("BEGIN")
        self.db.execute("UPDATE categories SET name = 'Uncommitted', name_key = 'uncommitted' WHERE name = 'Food'")
        with self.assertRaises(StorageError) as caught:
            settings.read_settings(self.db)
        self.assertEqual(caught.exception.code, "internal")
        self.assertTrue(self.db.in_transaction)  # not committed or rolled back by the reader
        self.assertEqual(self.db.execute("SELECT count(*) FROM categories WHERE name = 'Uncommitted'").fetchone()[0], 1)
        self.db.execute("ROLLBACK")  # the caller ends its own transaction
        self.assertEqual([c.name for c in self.read().categories], ["Food", "Home"])

    def test_a_concurrent_write_cannot_slip_into_the_snapshot(self) -> None:
        # While read_settings holds its snapshot (after the revision is read, before the collections), a second
        # connection to the same profile tries to commit new settings; it cannot, so the result is ONE revision.
        other = self.open()
        other.execute("PRAGMA busy_timeout = 0")  # fail at once instead of waiting for the reader
        revision, before, attempt = self.revision, self.read(), []
        original = storage.read_revision

        def read_revision_then_write(db):
            value = original(db)
            if db is not self.db:  # storage.write on the other connection reads its own revision: pass through
                return value
            try:
                settings.save_settings(other, value, categories=[*before.categories, CategoryInput(name="Concurrent")])
                attempt.append("committed")
            except Exception as error:  # the expected refusal of the concurrent commit
                attempt.append(type(error).__name__ + ": " + str(error))
            return value

        with mock.patch.object(storage, "read_revision", read_revision_then_write):
            result = settings.read_settings(self.db)
        self.assertEqual(len(attempt), 1)
        self.assertIn("locked", attempt[0])
        self.assertEqual(result, before)  # same revision, same collections: nothing of the other write
        self.assertFalse(other.in_transaction)
        settings.save_settings(other, revision, categories=[*before.categories, CategoryInput(name="Concurrent")])
        after = self.read()  # after the read the same write goes on
        self.assertEqual((after.revision, [c.name for c in after.categories]), (revision + 1, ["Concurrent", "Food",
                                                                                             "Home"]))

    def test_an_error_while_reading_returns_nothing_and_ends_only_the_own_transaction(self) -> None:
        # Fault injection (a test double on the real connection): a SELECT in the middle fails.
        failing = FailingConnection(self.db, "FROM categories", sqlcipher3.OperationalError("disk I/O error"))
        with self.assertRaisesRegex(sqlcipher3.OperationalError, "disk I/O error"):
            settings.read_settings(failing)
        self.assertEqual(failing.statements[-1], "ROLLBACK")
        self.assertFalse(self.db.in_transaction)
        # BEGIN itself fails: the original error comes out and nothing else is run.
        failing = FailingConnection(self.db, "BEGIN", sqlcipher3.OperationalError("database is locked"))
        with self.assertRaisesRegex(sqlcipher3.OperationalError, "database is locked"):
            settings.read_settings(failing)
        self.assertEqual(failing.statements, ["BEGIN"])
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(len(self.read().categories), 2)  # the connection is still usable

    def test_a_product_in_a_missing_group_is_refused_not_dropped(self) -> None:
        self.damage("INSERT INTO products (id, group_id, name, name_key, type, position) VALUES (?, ?, 'Lost',"
                    " 'lost', 'cash', 0)", (secrets.token_hex(16), secrets.token_hex(16)))
        self.assertReadRefused("profile.damaged")

    def test_the_encrypted_file_is_unchanged_by_reads(self) -> None:
        path = self.data_dir / "profiles" / f"{self.profile.id}.db"
        self.db.close()
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        self.db = self.open()
        self.read()
        self.read()
        self.db.close()
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)
        self.db = self.open()


class FailingConnection(RecordingAllStatements):
    """Test double, passed explicitly: records every statement; the first one containing `marker` raises `error`."""

    def __init__(self, connection, marker: str, error: Exception) -> None:
        super().__init__(connection, [])
        self.statements = self._statements
        self._marker, self._error = marker, error

    def execute(self, sql: str, *parameters):
        if self._error is not None and self._marker in sql:
            error, self._error = self._error, None
            self._statements.append(sql.strip())
            raise error
        return super().execute(sql, *parameters)


if __name__ == "__main__":
    unittest.main()
