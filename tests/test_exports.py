"""Tests of the XLSX export of real movements (`pecunia.exports.export_movements_xlsx`).

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -W error::ResourceWarning -m unittest tests.test_exports -v

Every test uses real encrypted SQLCipher profiles under the instance lock (fixtures of `tests/test_balances.py`) and
synthetic names and amounts only. Movements are written through the engine operations; test-only SQL is used for
large synthetic sets (one transaction, as `BalancesTestCase.bulk`) and for deliberately damaged files.

Each workbook is read back in two independent ways, never by calling the exporter again:
- openpyxl (a development dependency, `data_only=False`, here only as a test tool) for values and cell types;
- the raw ZIP parts with `zipfile` and `xml.etree.ElementTree`, for formulas, links, relationships, metadata, the
  exact number and date serials, and the OOXML text escapes. `decode_xstring` is a test-only reference decoder of
  the ST_Xstring escapes `_xHHHH_` (ECMA-376 Part 1), applied left to right as a reader does. openpyxl itself does
  not decode every escape (it keeps `_x000D_` as written), so it is not used as the oracle for those texts.
The local clock is replaced by patching `exports._local_now` (NOW: 00:30:15 local on 26 November at UTC+1, which is
still 25 November in UTC); no production code was changed for the tests.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import re
import secrets
import shutil
import sys
import tempfile
import unittest
import zipfile
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree

import openpyxl
import sqlcipher3
import xlsxwriter
import xlsxwriter.workbook
import xlsxwriter.worksheet

from pecunia import exports, languages, ledger, plans, profiles, settings, storage
from pecunia.settings import CategoryInput, GroupInput, ProductInput, ProductLayout
from pecunia.storage import StorageError
from pecunia.import_commit import commit_import_movements
from pecunia.import_preview import preview_import_duplicates
from tests.test_balances import BalancesTestCase, state
from tests.test_import_commit import RecordingAllStatements, choice
from tests.test_import_preview import model
from tests.test_movements_read import FailingConnection

NOW = datetime(2026, 11, 26, 0, 30, 15, tzinfo=timezone(timedelta(hours=1)))
OLD_TIME = "2026-01-01T00:00:00Z"
MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
IT_HEADERS = ("Data", "Gruppo", "Tipologia", "Prodotto", "Tipo", "Categoria", "Descrizione", "Importo", "Detrazione",
              "Note")
EN_HEADERS = ("Date", "Group", "Product type", "Product", "Type", "Category", "Description", "Amount",
              "Tax deduction", "Notes")


@contextlib.contextmanager
def synthetic_locales(change):
    """A copy of web/locales changed by `change(folder)`, used as the language resources for the block: the same
    reading and validation code as the distribution, never a Python table. Restored on exit."""
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary) / "locales"
        shutil.copytree(languages.LOCALES, folder)
        change(folder)
        registry = languages.load(folder / "languages.json")
        with mock.patch.multiple(languages, LOCALES=folder, REGISTRY=registry, CODES=registry.codes,
                                 DEFAULT=registry.default):
            yield folder


def edit_catalog(folder: Path, code: str, changes: dict) -> None:
    """Set (or, with None, remove) catalogue keys of `code` in a synthetic resource folder."""
    path = folder / (code + ".json")
    catalog = json.loads(path.read_text(encoding="utf-8"))
    for key, value in changes.items():
        if value is None:
            catalog.pop(key, None)
        else:
            catalog[key] = value
    path.write_text(json.dumps(catalog), encoding="utf-8")  # ASCII escapes: a lone surrogate stays testable


def add_language(folder: Path, code: str, name: str, date_format: str) -> None:
    """Register a synthetic language with the EN texts marked by its region ("FI ..."): two JSON files only."""
    marker = code.split("-")[1] + " "
    english = json.loads((folder / "en-GB.json").read_text(encoding="utf-8"))
    catalog = {key: (value if isinstance(value, dict) else marker + value) for key, value in english.items()}
    catalog["exports.xlsx.file_name_prefix"] = code.split("-")[1] + "_movements"
    (folder / (code + ".json")).write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")
    registry = json.loads((folder / "languages.json").read_text(encoding="utf-8"))
    registry["languages"].append({"code": code, "name": name, "xlsx_date_format": date_format})
    (folder / "languages.json").write_text(json.dumps(registry, ensure_ascii=False), encoding="utf-8")


def decode_xstring(text: str) -> str:
    """Test-only reference decoder of the OOXML ST_Xstring escapes: each `_xHHHH_`, left to right, is one character
    (`_x005F_` is the underscore itself). re.sub scans left to right without overlaps, as a reader does."""
    return re.sub(r"_x([0-9A-Fa-f]{4})_", lambda match: chr(int(match.group(1), 16)), text)


def parts(file_bytes: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(file_bytes)) as archive:
        return {entry.filename: archive.read(entry) for entry in archive.infolist()}


def raw_cells(file_bytes: bytes) -> dict[str, dict]:
    """Every cell of the sheet XML: reference -> its attributes, the <v> text, and whether it has a formula."""
    root = ElementTree.fromstring(parts(file_bytes)["xl/worksheets/sheet1.xml"])
    cells = {}
    for cell in root.iter(MAIN + "c"):
        value = cell.find(MAIN + "v")
        cells[cell.get("r")] = {"t": cell.get("t"), "s": cell.get("s"), "v": None if value is None else value.text,
                                "formula": cell.find(MAIN + "f") is not None}
    return cells


def shared_strings(file_bytes: bytes) -> list[str]:
    """The shared strings as a reader sees them: the text of every <t> of one <si>, then decoded."""
    data = parts(file_bytes).get("xl/sharedStrings.xml")
    if data is None:
        return []
    root = ElementTree.fromstring(data)
    return [decode_xstring("".join(t.text or "" for t in item.iter(MAIN + "t"))) for item in root.findall(MAIN + "si")]


def raw_texts(file_bytes: bytes) -> dict[str, str]:
    """Reference -> decoded text, for the string cells of the sheet."""
    strings = shared_strings(file_bytes)
    return {ref: strings[int(cell["v"])] for ref, cell in raw_cells(file_bytes).items() if cell["t"] == "s"}


def matrix(file_bytes: bytes) -> list[tuple]:
    """The sheet as openpyxl reads it: dates as `date`, numbers as `Decimal` (from the float's shortest repr),
    texts as `str`, empty cells as None. Also checks there is one sheet and that no cell is a formula."""
    workbook = openpyxl.load_workbook(io.BytesIO(file_bytes), data_only=False)
    try:
        assert len(workbook.worksheets) == 1, workbook.sheetnames
        rows = []
        for row in workbook.worksheets[0].iter_rows():
            values = []
            for cell in row:
                value = cell.value
                assert cell.data_type != "f", cell.coordinate
                if isinstance(value, datetime):
                    assert cell.is_date and value.time() == datetime.min.time(), cell.coordinate
                    value = value.date()
                elif isinstance(value, (int, float)) and not isinstance(value, bool):
                    value = Decimal(repr(float(value)))
                values.append(value)
            rows.append(tuple(values))
        return rows
    finally:
        workbook.close()


def cents(value: Decimal) -> int:
    """A cell number back to minor units at cent precision (the value Excel would show with two decimals)."""
    return int((value * 100).to_integral_value())


class ExportTestCase(BalancesTestCase):
    def export(self, connection, ids, *, revision=None, language="it-IT", now=NOW) -> exports.MovementExport:
        """Export; nothing may change, no transaction may stay open, the result is complete bytes."""
        revision = storage.read_revision(connection) if revision is None else revision
        before = state(connection)
        with mock.patch.object(exports, "_local_now", return_value=now) as clock:
            result = exports.export_movements_xlsx(connection, ids=ids, expected_revision=revision,
                                                   language=language)
        clock.assert_called_once_with()  # one clock reading per export
        self.assertEqual(state(connection), before, "the export changed data, the revision or a counter")
        self.assertFalse(connection.in_transaction, "the export left a transaction open")
        self.assertIs(type(result), exports.MovementExport)
        self.assertIs(type(result.file_bytes), bytes)
        self.assertTrue(result.file_bytes.startswith(b"PK\x03\x04"))
        return result

    def assertExportRefused(self, connection, code: str, field: str | None = None, *, ids, revision=None,
                            language="it-IT") -> tuple[StorageError, list[str]]:
        """The export must fail with `code` (naming `field`), change nothing and leave no transaction open.
        Returns the error and the SQL statements that ran."""
        revision = storage.read_revision(connection) if revision is None else revision
        before, statements = state(connection), []
        with self.assertRaises(StorageError) as caught:
            exports.export_movements_xlsx(RecordingAllStatements(connection, statements), ids=ids,
                                          expected_revision=revision, language=language)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        if field is not None:
            self.assertIn(f"'{field}'", str(caught.exception))
        self.assertEqual(state(connection), before, "a refused export changed something")
        self.assertFalse(connection.in_transaction, "a refused export left a transaction open")
        return caught.exception, statements

    def layout_profile(self, currency: str = "EUR"):
        """The reference profile: group "Banche" with Conto (checking) and Carta (prepaid card);
        Portafoglio (wallet) and Cassa (cash) without a group; categories Salute and Stipendio."""
        db, _ = self.new_profile([], currency=currency)
        settings.save_settings(db, storage.read_revision(db), categories=[
            CategoryInput(name="Salute"), CategoryInput(name="Stipendio")], product_layout=ProductLayout(
            groups=[GroupInput(name="Banche", products=[ProductInput(name="Conto", type="checking"),
                                                        ProductInput(name="Carta", type="prepaid_card")])],
            ungrouped_products=[ProductInput(name="Portafoglio", type="wallet"), ProductInput(name="Cassa", type="cash")],
            ungrouped_position=1))
        ids = dict(db.execute("SELECT name, id FROM products UNION ALL SELECT name, id FROM product_groups"
                              " UNION ALL SELECT name, id FROM categories").fetchall())
        return db, ids

    @staticmethod
    def save(connection, product_id: str, kind: str, amount: int, day: str, description: str = "Mov", *,
             note: str = "", category_id: str | None = None, deduction_minor: int | None = None) -> str:
        return ledger.save_movement(connection, storage.read_revision(connection), product_id=product_id, kind=kind,
                                    amount_minor=amount, date=day, description=description, note=note,
                                    category_id=category_id, deduction_minor=deduction_minor).id

    @staticmethod
    def transfer(connection, source: str, target: str, amount: int, out_day: str, in_day: str,
                 description: str = "Giro") -> ledger.SavedTransfer:
        saved = ledger.save_transfer(connection, storage.read_revision(connection), from_product_id=source,
                                     to_product_id=target, amount_minor=amount, date=out_day, description=description)
        if in_day != out_day:
            ledger.update_transfer(connection, storage.read_revision(connection), transfer_id=saved.transfer_id,
                                   in_date=in_day)
        return saved

    @staticmethod
    def bulk(connection, product_id: str, count: int, *, category_id: str | None = None) -> list[str]:
        """Test-only SQL: `count` ordinary movements in one transaction, spread over 300 days, with distinct texts."""
        ids = []

        def run(db) -> None:
            for number in range(count):
                movement_id = secrets.token_hex(16)
                amount = (number % 997 + 1) * (1 if number % 3 else -1)
                db.execute("INSERT INTO transactions (id, product_id, date, kind, amount_minor, category_id,"
                           " description, note, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                           (movement_id, product_id, (date(2026, 1, 1) + timedelta(days=number % 300)).isoformat(),
                            "income" if amount > 0 else "expense", amount, category_id, f"Voce {number}",
                            f"Nota {number % 7}", OLD_TIME, OLD_TIME))
                ids.append(movement_id)

        storage.write(connection, storage.read_revision(connection), run)
        return ids

    @staticmethod
    def profile_path(connection) -> Path:
        (file_name,) = [row[2] for row in connection.execute("PRAGMA database_list") if row[1] == "main"]
        return Path(file_name)

    def damage(self, connection, sql: str, parameters=()) -> None:
        """Test-only damage written with foreign keys and CHECK constraints off on this connection only."""
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.execute("PRAGMA ignore_check_constraints = ON")
        try:
            storage.write(connection, storage.read_revision(connection), lambda db: db.execute(sql, parameters))
        finally:
            connection.execute("PRAGMA ignore_check_constraints = OFF")
            connection.execute("PRAGMA foreign_keys = ON")


class OwnerExample(ExportTestCase):
    """The reference oracle, written by hand."""

    def setUp(self) -> None:
        super().setUp()
        self.p, self.ids = self.layout_profile()
        conto, carta, portafoglio = self.ids["Conto"], self.ids["Carta"], self.ids["Portafoglio"]
        self.salary = self.save(self.p, conto, "income", 210_000, "2026-11-25", "Accredito", note="001234",
                                category_id=self.ids["Stipendio"])
        self.health = self.save(self.p, carta, "expense", 12_000, "2026-11-24", "=1+1", note="@SUM(A1)",
                                category_id=self.ids["Salute"], deduction_minor=8_550)
        self.inner = self.transfer(self.p, conto, carta, 30_000, "2026-11-22", "2026-11-23", "Versamento interno")
        self.cent = self.save(self.p, portafoglio, "expense", 1, "2026-11-21", "001234", note="https://example.com")
        self.all = [self.cent, self.inner.out_id, self.health, self.inner.in_id, self.salary]  # any order

    def test_print_snapshot_keeps_exact_rows_totals_and_an_empty_selection(self) -> None:
        before = state(self.p)
        document = exports.read_movement_print(self.p, ids=self.all, expected_revision=storage.read_revision(self.p))
        self.assertEqual([row.id for row in document.rows],
                         [self.salary, self.health, self.inner.in_id, self.inner.out_id, self.cent])
        self.assertEqual((document.currency_code, document.money_in_minor, document.money_out_minor,
                          document.deduction_minor), ("EUR", 240_000, 42_001, 8_550))
        self.assertNotIn("Accredito", repr(document))
        empty = exports.read_movement_print(self.p, ids=[], expected_revision=document.revision)
        self.assertEqual((empty.rows, empty.money_in_minor, empty.money_out_minor, empty.deduction_minor),
                         ((), 0, 0, 0))
        self.assertEqual(state(self.p), before)
        self.assertFalse(self.p.in_transaction)

    def test_print_refuses_stale_or_invalid_sets_and_releases_a_failed_read(self) -> None:
        revision = storage.read_revision(self.p)
        before = state(self.p)
        for ids, expected, code in [([], revision - 1, "data.conflict"),
                                    ([self.salary, self.salary], revision, "data.invalid"),
                                    (["0" * 32], revision, "data.invalid")]:
            with self.subTest(code=code, count=len(ids)):
                with self.assertRaises(storage.StorageError) as caught:
                    exports.read_movement_print(self.p, ids=ids, expected_revision=expected)
                self.assertEqual(caught.exception.code, code)
                self.assertFalse(self.p.in_transaction)
                self.assertEqual(state(self.p), before)
        with mock.patch.object(exports, "_read_rows", side_effect=storage.StorageError("storage.io", "Synthetic read failure.")):
            with self.assertRaises(storage.StorageError):
                exports.read_movement_print(self.p, ids=self.all, expected_revision=revision)
        self.assertFalse(self.p.in_transaction)
        self.assertEqual(state(self.p), before)

    def test_print_of_one_transfer_side_does_not_add_its_peer(self) -> None:
        result = exports.read_movement_print(self.p, ids=[self.inner.out_id], expected_revision=storage.read_revision(self.p))
        self.assertEqual([row.id for row in result.rows], [self.inner.out_id])
        self.assertEqual((result.money_in_minor, result.money_out_minor, result.deduction_minor), (0, 30_000, 0))

    def test_print_keeps_each_supported_profile_currency_and_large_aggregates_exact(self) -> None:
        for currency in ("EUR", "USD", "GBP", "CHF"):
            with self.subTest(currency=currency):
                db, ids = self.new_profile([settings.ProductInput(name="Print product", type="checking")], currency=currency)
                BalancesTestCase.bulk(db, ids["Print product"], [12_345, -56], "2026-01-01")
                selection = [row[0] for row in db.execute("SELECT id FROM transactions")]
                before = state(db)
                result = exports.read_movement_print(db, ids=selection, expected_revision=storage.read_revision(db))
                self.assertEqual((result.currency_code, result.money_in_minor, result.money_out_minor), (currency, 12_345, 56))
                self.assertEqual(state(db), before)
        BalancesTestCase.bulk(db, ids["Print product"], [10**13] * 901 + [-10**13] * 901, "2026-01-02")
        selection = [row[0] for row in db.execute("SELECT id FROM transactions")]
        result = exports.read_movement_print(db, ids=selection, expected_revision=storage.read_revision(db))
        self.assertEqual(result.money_in_minor, 9_010_000_000_012_345)
        self.assertEqual(result.money_out_minor, 9_010_000_000_000_056)
        self.assertFalse(db.in_transaction)

    def test_the_oracle_in_italian(self) -> None:
        result = self.export(self.p, self.all)
        self.assertEqual(result.file_name, "movimenti_20261126_003015.xlsx")
        rows = matrix(result.file_bytes)
        self.assertEqual(rows, [
            IT_HEADERS,
            (date(2026, 11, 25), "Banche", "Conto corrente", "Conto", "Entrata", "Stipendio", "Accredito",
             Decimal("2100.00"), None, "001234"),
            (date(2026, 11, 24), "Banche", "Carta prepagata", "Carta", "Spesa", "Salute", "=1+1", Decimal("-120.00"),
             Decimal("85.50"), "@SUM(A1)"),
            (date(2026, 11, 23), "Banche", "Carta prepagata", "Carta", "Trasferimento", None, "Versamento interno",
             Decimal("300.00"), None, None),
            (date(2026, 11, 22), "Banche", "Conto corrente", "Conto", "Trasferimento", None, "Versamento interno",
             Decimal("-300.00"), None, None),
            (date(2026, 11, 21), None, "Portafoglio digitale", "Portafoglio", "Spesa", None, "001234",
             Decimal("-0.01"), None, "https://example.com"),
        ])
        # Test-only totals, never a formula in the file.
        self.assertEqual(sum(cents(row[7]) for row in rows[1:]), 197_999)
        self.assertEqual(sum(cents(row[8]) for row in rows[1:] if row[8] is not None), 8_550)
        cells = raw_cells(result.file_bytes)
        self.assertEqual(sorted({ref[0] for ref in cells}), list("ABCDEFGHIJ"))
        for ref, cell in cells.items():
            self.assertFalse(cell["formula"], ref)
            expected_type = "s" if ref[0] in "BCDEFGJ" or ref[1:] == "1" else None  # row 1: the headers
            self.assertEqual(cell["t"], expected_type, ref)  # numbers and dates: no t attribute, never text

    def test_the_oracle_in_english(self) -> None:
        rows = matrix(self.export(self.p, self.all, language="en-GB").file_bytes)
        self.assertEqual(rows[0], EN_HEADERS)
        self.assertEqual(rows[1], (date(2026, 11, 25), "Banche", "Current account", "Conto", "Income", "Stipendio",
                                   "Accredito", Decimal("2100.00"), None, "001234"))
        self.assertEqual([row[2] for row in rows[1:]], ["Current account", "Prepaid card", "Prepaid card",
                                                        "Current account", "Digital wallet"])
        self.assertEqual([row[4] for row in rows[1:]], ["Income", "Expense", "Transfer", "Transfer", "Expense"])
        self.assertEqual(self.export(self.p, self.all, language="en-GB").file_name, "movements_20261126_003015.xlsx")

    def test_only_the_incoming_side_of_the_transfer(self) -> None:
        rows = matrix(self.export(self.p, [self.inner.in_id]).file_bytes)
        self.assertEqual(rows[1:], [(date(2026, 11, 23), "Banche", "Carta prepagata", "Carta", "Trasferimento", None,
                                     "Versamento interno", Decimal("300.00"), None, None)])  # the peer is not added

    def test_an_empty_selection_gives_the_headers_only(self) -> None:
        result = self.export(self.p, [])
        self.assertEqual(matrix(result.file_bytes), [IT_HEADERS])
        self.assertEqual(sorted(raw_cells(result.file_bytes)), sorted(f"{c}1" for c in "ABCDEFGHIJ"))

    def test_a_missing_id_or_a_stale_revision_gives_no_file(self) -> None:
        unknown = secrets.token_hex(16)
        self.assertExportRefused(self.p, "data.invalid", "ids[2]", ids=[self.salary, self.health, unknown])
        revision = storage.read_revision(self.p)
        self.save(self.p, self.ids["Cassa"], "income", 5, "2026-11-26")
        error, _ = self.assertExportRefused(self.p, "data.conflict", ids=self.all, revision=revision)
        self.assertNotIn(self.salary, str(error))
        self.assertExportRefused(self.p, "data.conflict", ids=[], revision=revision)  # also with nothing selected

    def test_current_names_at_the_new_revision_and_the_old_revision_refused(self) -> None:
        old_revision = storage.read_revision(self.p)
        layout = settings.read_settings(self.p).product_layout
        conto, carta = layout.groups[0].products
        settings.save_settings(self.p, old_revision, categories=[
            CategoryInput(id=self.ids["Salute"], name="Salute e cura"), CategoryInput(id=self.ids["Stipendio"],
                                                                                       name="Stipendio")],
            product_layout=ProductLayout(
                groups=[GroupInput(id=self.ids["Banche"], name="Istituti", products=[
                    ProductInput(id=conto.id, name="Conto principale", type="checking")])],
                ungrouped_products=[ProductInput(id=carta.id, name="Carta", type="wallet"),
                                    ProductInput(id=self.ids["Portafoglio"], name="Portafoglio", type="wallet"),
                                    ProductInput(id=self.ids["Cassa"], name="Cassa", type="cash")],
                ungrouped_position=1))
        self.assertExportRefused(self.p, "data.conflict", ids=self.all, revision=old_revision)
        rows = matrix(self.export(self.p, [self.salary, self.health]).file_bytes)
        self.assertEqual([row[1:6] for row in rows[1:]], [
            ("Istituti", "Conto corrente", "Conto principale", "Entrata", "Stipendio"),
            (None, "Portafoglio digitale", "Carta", "Spesa", "Salute e cura")])  # Carta: no group, new type now

    def test_only_the_real_movements_asked_for_each_once(self) -> None:
        conto = self.ids["Conto"]
        settings_now = settings.read_settings(self.p).product_layout
        cassa = [p for p in settings_now.ungrouped_products if p.name == "Cassa"][0]
        settings.save_settings(self.p, storage.read_revision(self.p), product_layout=ProductLayout(
            groups=[GroupInput(id=self.ids["Banche"], name="Banche", products=list(settings_now.groups[0].products))],
            ungrouped_products=[p for p in settings_now.ungrouped_products if p.name != "Cassa"] + [
                ProductInput(id=cassa.id, name="Cassa", type="cash", opening_date="2026-11-01",
                             opening_balance_minor=1_000)], ungrouped_position=1))
        before_opening = self.save(self.p, cassa.id, "income", 10, "2026-01-15", "Prima")
        future = self.save(self.p, conto, "expense", 20, "2199-12-31", "Futuro")
        planned = plans.save_plan(self.p, storage.read_revision(self.p), product_id=conto, date="2026-11-25",
                                  kind="income", amount_minor=210_000, description="Previsto").id
        plans.match_plan(self.p, storage.read_revision(self.p), planned_id=planned, transaction_id=self.salary,
                         accept_differences=False)
        plans.save_plan(self.p, storage.read_revision(self.p), product_id=conto, date="2026-12-01", kind="expense",
                        amount_minor=-5, description="Pendente")
        rows = matrix(self.export(self.p, [before_opening, self.salary, future]).file_bytes)
        self.assertEqual([(row[0], row[6]) for row in rows[1:]], [
            (date(2199, 12, 31), "Futuro"), (date(2026, 11, 25), "Accredito"), (date(2026, 1, 15), "Prima")])
        self.assertExportRefused(self.p, "data.invalid", "ids[1]", ids=[self.salary, planned])  # a planned item


class Columns(ExportTestCase):
    def test_every_product_type_and_kind_has_its_label(self) -> None:
        db, ids = self.new_profile([ProductInput(name=name, type=kind) for name, kind in (
            ("K", "checking"), ("P", "prepaid_card"), ("W", "wallet"), ("C", "cash"))])
        movements = [self.save(db, ids[name], kind, 100, "2026-11-01", f"{name}{kind}")
                     for name in "KPWC" for kind in ("income", "expense")]
        saved = self.transfer(db, ids["K"], ids["W"], 7, "2026-10-01", "2026-10-01")
        for language, types, kinds in (
                ("it-IT", {"K": "Conto corrente", "P": "Carta prepagata", "W": "Portafoglio digitale", "C": "Contanti"},
                 {"income": "Entrata", "expense": "Spesa", "transfer": "Trasferimento"}),
                ("en-GB", {"K": "Current account", "P": "Prepaid card", "W": "Digital wallet", "C": "Cash"},
                 {"income": "Income", "expense": "Expense", "transfer": "Transfer"})):
            rows = matrix(self.export(db, movements + [saved.out_id, saved.in_id], language=language).file_bytes)
            for row in rows[1:9]:
                name, kind = row[6][0], row[6][1:]
                self.assertEqual((row[2], row[3], row[4]), (types[name], name, kinds[kind]))
            self.assertEqual({(row[3], row[4], row[7]) for row in rows[9:]},
                             {("K", kinds["transfer"], Decimal("-0.07")), ("W", kinds["transfer"], Decimal("0.07"))})
            self.assertNotIn("checking", str(rows))  # no technical key as a label

    def test_kind_validity_does_not_depend_on_the_labels(self) -> None:
        # The labels are presentation only: an altered catalogue text changes the cell, never the validity of a
        # stored transfer, a value or the domain. The resource folder is a copy; no Python table is touched.
        db, ids = self.new_profile([ProductInput(name="K", type="checking"), ProductInput(name="W", type="wallet")])
        saved = self.transfer(db, ids["K"], ids["W"], 7, "2026-10-01", "2026-10-01")
        before = matrix(self.export(db, [saved.out_id, saved.in_id], language="en-GB").file_bytes)

        def alter(folder: Path) -> None:
            edit_catalog(folder, "en-GB", {"exports.xlsx.kinds.transfer": "Moved", "products.types.wallet": "Pocket"})

        with synthetic_locales(alter):
            rows = matrix(self.export(db, [saved.out_id, saved.in_id], language="en-GB").file_bytes)
        self.assertEqual({(row[2], row[3], row[4]) for row in rows[1:]},
                         {("Current account", "K", "Moved"), ("Pocket", "W", "Moved")})
        self.assertEqual([(row[0], row[3], row[7]) for row in rows], [(row[0], row[3], row[7]) for row in before])
        # The concept maps cover exactly the schema domains, independently of any translation.
        self.assertEqual(set(exports.KIND_KEYS), set(ledger.LISTED_KINDS))
        self.assertEqual(set(exports.PRODUCT_TYPE_KEYS), set(settings.PRODUCT_TYPES))
        self.assertEqual(len(exports.HEADER_KEYS), len(exports.COLUMN_WIDTHS))

    def test_a_registered_language_needs_only_its_two_json_resources(self) -> None:
        # L10N-LANGUAGE-EXTENSION: a third language is a registry entry plus its catalogue (synthetic markers
        # here, not translations), in a copy of web/locales; no Python changes. Without a complete catalogue it is
        # refused before any read, never exported in another language.
        db, ids = self.new_profile([ProductInput(name="K", type="checking"), ProductInput(name="W", type="wallet")])
        income = self.save(db, ids["K"], "income", 123_45, "2026-10-02", "Entrata")
        saved = self.transfer(db, ids["K"], ids["W"], 7, "2026-10-01", "2026-10-01")
        chosen = [income, saved.out_id, saved.in_id]
        italian = self.export(db, chosen, language="it-IT").file_bytes
        self.assertExportRefused(db, "data.invalid", "language", ids=chosen, language="fi-FI")  # not registered

        with synthetic_locales(lambda folder: add_language(folder, "fi-FI", "Suomi", "dd.mm.yyyy")):
            result = self.export(db, chosen, language="fi-FI")
        self.assertEqual(result.file_name, "FI_movements_20261126_003015.xlsx")
        workbook = openpyxl.load_workbook(io.BytesIO(result.file_bytes))
        try:
            self.assertEqual(workbook.sheetnames, ["FI Movements"])
            sheet = workbook.worksheets[0]
            self.assertEqual(tuple(cell.value for cell in sheet[1]), tuple("FI " + title for title in EN_HEADERS))
            self.assertEqual(sheet["A2"].number_format, "dd.mm.yyyy")
        finally:
            workbook.close()
        rows, italian_rows = matrix(result.file_bytes), matrix(italian)
        # Same rows, dates, amounts and currency as the Italian export; only the labels differ.
        self.assertEqual([(row[0], row[3], row[6], row[7], row[8]) for row in rows[1:]],
                         [(row[0], row[3], row[6], row[7], row[8]) for row in italian_rows[1:]])
        self.assertEqual({(row[2], row[4]) for row in rows[1:]},
                         {("FI Current account", "FI Income"), ("FI Current account", "FI Transfer"),
                          ("FI Digital wallet", "FI Transfer")})
        self.assertEqual(raw_cells(result.file_bytes)["H2"]["v"], raw_cells(italian)["H2"]["v"])
        self.assertIn('formatCode="#,##0.00 &quot;EUR&quot;"', parts(result.file_bytes)["xl/styles.xml"].decode())
        # A registered language whose catalogue is missing, damaged or incomplete: refused before reading.
        for name, damage in (("missing", lambda folder: (folder / "fi-FI.json").unlink()),
                             ("damaged", lambda folder: (folder / "fi-FI.json").write_bytes(b'{"a": 1, "a": 2}')),
                             ("incomplete", lambda folder: edit_catalog(folder, "fi-FI", {"exports.xlsx.headers.notes": None}))):
            def broken(folder: Path, damage=damage) -> None:
                add_language(folder, "fi-FI", "Suomi", "dd.mm.yyyy")
                damage(folder)

            with self.subTest(name), synthetic_locales(broken):
                self.assertNotEqual(exports.export_text_problems("fi-FI"), [])
                _, statements = self.assertExportRefused(db, "data.invalid", "language", ids=chosen, language="fi-FI")
                self.assertEqual(statements, [], "refused before reading")

    def test_export_texts_are_validated(self) -> None:
        for code in languages.CODES:
            self.assertEqual(exports.export_text_problems(code), [], code)
        broken = [
            ({"exports.xlsx.headers.notes": None}, "headers"), ({"exports.xlsx.headers.notes": " Notes"}, "headers"),
            ({"exports.xlsx.headers.date": ""}, "headers"), ({"exports.xlsx.headers.date": "<b>Date</b>"}, "headers"),
            ({"exports.xlsx.headers.date": "Date {name}"}, "headers"), ({"exports.xlsx.headers.date": "Da\x07te"}, "headers"),
            ({"exports.xlsx.headers.date": "\ud800"}, "headers"), ({"exports.xlsx.headers.date": 1}, "headers"),
            ({"exports.xlsx.sheet_name": "A/B"}, "sheet name"), ({"exports.xlsx.sheet_name": "x" * 32}, "sheet name"),
            ({"exports.xlsx.sheet_name": "'Movements"}, "sheet name"), ({"exports.xlsx.sheet_name": "History"}, "sheet name"),
            ({"exports.xlsx.sheet_name": "A[1]"}, "sheet name"),
            ({"exports.xlsx.file_name_prefix": "../movements"}, "file name prefix"),
            ({"exports.xlsx.file_name_prefix": "a/b"}, "file name prefix"),
            ({"exports.xlsx.file_name_prefix": "a\\b"}, "file name prefix"),
            ({"exports.xlsx.file_name_prefix": "C:movements"}, "file name prefix"),
            ({"exports.xlsx.file_name_prefix": "movements.exe"}, "file name prefix"),
            ({"exports.xlsx.file_name_prefix": "my movements"}, "file name prefix"),
            ({"exports.xlsx.file_name_prefix": "movements\r\nX-Evil: 1"}, "file name prefix"),
            ({"exports.xlsx.file_name_prefix": "mov%ements"}, "file name prefix"),
            ({"exports.xlsx.file_name_prefix": "mov\u202eements"}, "file name prefix"),
            ({"exports.xlsx.file_name_prefix": "_movements"}, "file name prefix"),
            ({"exports.xlsx.file_name_prefix": "%Y%m%d"}, "file name prefix"),
            ({"exports.xlsx.file_name_prefix": "m" * 65}, "file name prefix"),
            ({"products.types.cash": ""}, "product types"), ({"exports.xlsx.kinds.transfer": None}, "kinds"),
        ]
        for change, problem in broken:
            with self.subTest(change=change), synthetic_locales(lambda folder: edit_catalog(folder, "en-GB", change)):
                self.assertEqual(exports.export_text_problems("en-GB"), [problem])
                self.assertEqual(exports.export_text_problems("it-IT"), [], "another language is not affected")
        # Unicode letters and digits of any script are a valid prefix, delivered percent-encoded (see test_http_files).
        for prefix in ("movements", "movimenti", "liikkeet", "Überweisungen", "движения", "movements-2026", "a_b"):
            with self.subTest(prefix=prefix), synthetic_locales(
                    lambda folder: edit_catalog(folder, "en-GB", {"exports.xlsx.file_name_prefix": prefix})):
                self.assertEqual(exports.export_text_problems("en-GB"), [])
        self.assertEqual(exports.export_text_problems("fi-FI"), ["catalogue"], "unregistered: no file is read")

    def test_the_currency_is_in_the_number_format_and_independent_of_the_language(self) -> None:
        for currency in storage.CURRENCIES:
            db, ids = self.new_profile([ProductInput(name="A", type="checking")], currency=currency)
            movement = self.save(db, ids["A"], "expense", 12_345, "2026-11-01", deduction_minor=45)
            for language in languages.CODES:
                file_bytes = self.export(db, [movement], language=language).file_bytes
                styles = parts(file_bytes)["xl/styles.xml"].decode()
                self.assertIn(f'formatCode="#,##0.00 &quot;{currency}&quot;"', styles)
                self.assertEqual([c for c in storage.CURRENCIES if f"&quot;{c}&quot;" in styles], [currency])
                cells = raw_cells(file_bytes)
                self.assertEqual((cells["H2"]["v"], cells["I2"]["v"]), ("-123.45", "0.45"))
                self.assertEqual(cells["H2"]["s"], cells["I2"]["s"])  # the same money format

    def test_headers_sheet_and_document_properties(self) -> None:
        db, ids = self.new_profile([ProductInput(name="A", type="checking")])
        movement = self.save(db, ids["A"], "income", 1, "2026-11-01")
        for language, headers, sheet_name, date_format in (("it-IT", IT_HEADERS, "Movimenti", "dd/mm/yyyy"),
                                                           ("en-GB", EN_HEADERS, "Movements", "yyyy-mm-dd")):
            file_bytes = self.export(db, [movement], language=language).file_bytes
            workbook = openpyxl.load_workbook(io.BytesIO(file_bytes))
            try:
                self.assertEqual(workbook.sheetnames, [sheet_name])
                sheet = workbook.worksheets[0]
                self.assertEqual((sheet.max_row, sheet.max_column), (2, 10))
                self.assertEqual(tuple(cell.value for cell in sheet[1]), headers)
                self.assertTrue(all(cell.font.b for cell in sheet[1]))
                self.assertEqual(sheet["A2"].number_format, date_format)
                self.assertEqual(sheet.freeze_panes, "A2")
            finally:
                workbook.close()
            members = parts(file_bytes)
            core = members["docProps/core.xml"].decode()
            self.assertIn("<dc:creator></dc:creator>", core)
            self.assertIn("<cp:lastModifiedBy></cp:lastModifiedBy>", core)
            self.assertIn(">2026-11-25T23:30:15Z</dcterms:created>", core)  # NOW in UTC: the same clock reading
            self.assertNotIn("<dc:title>", core)
            app = members["docProps/app.xml"].decode()
            self.assertEqual(re.findall(r"<vt:lpstr>([^<]*)</vt:lpstr>", app), ["Worksheets", sheet_name])

    def test_no_technical_or_private_data_in_any_part(self) -> None:
        db, ids = self.layout_profile()
        data = "Data;Descrizione;Importo;Categoria\n16/11/2026;Importata;-1,20;CATEGORIABANCA\n".encode()
        bank_model = model(columns={"date": "Data", "amount": "Importo", "category": "Categoria"})
        preview = preview_import_duplicates(db, data, file_name="estratto-segreto.csv", model=bank_model,
                                            product_id=ids["Conto"])
        commit_import_movements(db, preview, data, file_name="estratto-segreto.csv", model=bank_model,
                                product_id=ids["Conto"], sheet_name=preview.application.sheet_name, rows=[choice(2)],
                                confirm_missing_currency=True)
        (imported, batch, key) = db.execute("SELECT id, import_batch_id, import_key FROM transactions").fetchone()
        saved = self.transfer(db, ids["Conto"], ids["Carta"], 5, "2026-11-02", "2026-11-02")
        planned = plans.save_plan(db, storage.read_revision(db), product_id=ids["Conto"], date="2026-11-02",
                                  kind="expense", amount_minor=-5, description="Pianificata").id
        selected = [imported, saved.out_id, saved.in_id]
        self.assertEqual(db.execute("SELECT bank_category FROM transactions WHERE id = ?", (imported,)).fetchone(),
                         ("CATEGORIABANCA",))
        everything = b"".join(parts(self.export(db, selected).file_bytes).values()).decode("utf-8")
        for secret in [imported, batch, key, saved.out_id, saved.in_id, saved.transfer_id, planned, *ids.values(),
                       # Prefix of the profile names created by tests/test_balances.py
                       "CATEGORIABANCA", "estratto-segreto", "Balance profile ",
                       self.profile_path(db).stem, "Pianificata", "Pecunia"]:
            self.assertNotIn(secret, everything)
        self.assertEqual(sorted(parts(self.export(db, selected).file_bytes)), sorted([
            "[Content_Types].xml", "_rels/.rels", "docProps/app.xml", "docProps/core.xml", "xl/_rels/workbook.xml.rels",
            "xl/sharedStrings.xml", "xl/styles.xml", "xl/theme/theme1.xml", "xl/workbook.xml",
            "xl/worksheets/sheet1.xml"]))  # no comments, links, macros, external links, hidden sheets or drawings


class Amounts(ExportTestCase):
    def test_limits_and_adjacent_values_are_exact_to_the_cent(self) -> None:
        db, ids = self.new_profile([ProductInput(name="A", type="checking"), ProductInput(name="B", type="cash")])
        top = 10**13
        cases = []  # (movement id, signed amount, deduction)
        for amount in (1, 2, 99, 100, 101, 12_345_678_901, top - 1, top):
            cases.append((self.save(db, ids["A"], "income", amount, "2026-11-01", f"I{amount}"), amount, None))
            cases.append((self.save(db, ids["A"], "expense", amount, "2026-11-01", f"E{amount}",
                                     deduction_minor=amount), -amount, amount))
            cases.append((self.save(db, ids["A"], "expense", amount, "2026-11-01", f"N{amount}"), -amount, None))
        for amount in (1, top - 1, top):
            saved = self.transfer(db, ids["A"], ids["B"], amount, "2026-11-02", "2026-11-02", f"T{amount}")
            cases += [(saved.out_id, -amount, None), (saved.in_id, amount, None)]
        file_bytes = self.export(db, [movement for movement, _, _ in cases]).file_bytes
        expected = {movement: (amount, deduction) for movement, amount, deduction in cases}
        by_text = {}
        for movement, amount, deduction in cases:
            by_text.setdefault(db.execute("SELECT description FROM transactions WHERE id = ?",
                                          (movement,)).fetchone()[0], []).append((amount, deduction))
        rows, cells, texts = matrix(file_bytes), raw_cells(file_bytes), raw_texts(file_bytes)
        self.assertEqual(len(rows) - 1, len(expected))
        seen = []
        for number, row in enumerate(rows[1:], start=2):
            amount_text, deduction_cell = cells[f"H{number}"]["v"], cells.get(f"I{number}")
            seen.append((texts[f"G{number}"], cents(Decimal(amount_text)),
                         None if deduction_cell is None else cents(Decimal(deduction_cell["v"]))))
            # The OOXML text is within half a cent of the exact value, and openpyxl reads the same cent.
            exact = Decimal(seen[-1][1]).scaleb(-2)
            self.assertLess(abs(Decimal(amount_text) - exact), Decimal("0.005"), amount_text)
            self.assertEqual(cents(row[7]), seen[-1][1])
            self.assertEqual(row[8] is None, deduction_cell is None)  # no deduction: empty cell, never 0
        self.assertEqual(sorted(seen), sorted((text, amount, deduction) for text, values in by_text.items()
                                              for amount, deduction in values))
        for case in ("100000000000", "-100000000000", "99999999999.99001", "-99999999999.99001", "0.01", "-0.01"):
            self.assertIn(case, [cell["v"] for cell in cells.values()])  # the extreme serializations, as written


class Dates(ExportTestCase):
    def test_true_excel_dates_with_their_serials(self) -> None:
        db, ids = self.new_profile([ProductInput(name="A", type="checking")])
        days = {"1900-01-01": "1", "1900-02-28": "59", "1900-03-01": "61", "2000-02-29": "36585",
                "2024-02-29": "45351", "2026-11-26": "46352", "2199-12-31": "109574"}
        movements = {self.save(db, ids["A"], "income", 1, day, day): day for day in days}
        file_bytes = self.export(db, list(movements)).file_bytes
        rows, cells = matrix(file_bytes), raw_cells(file_bytes)
        self.assertEqual([row[0].isoformat() for row in rows[1:]], sorted(days, reverse=True))
        for number, row in enumerate(rows[1:], start=2):
            self.assertEqual(cells[f"A{number}"]["v"], days[row[0].isoformat()])
            self.assertIsNone(cells[f"A{number}"]["t"])  # a number with a date format, never text
        self.assertNotIn("60", [cells[f"A{n}"]["v"] for n in range(2, len(rows) + 1)])  # never 29 February 1900

    def test_the_file_name_uses_the_local_clock_read_once(self) -> None:
        db, ids = self.new_profile([ProductInput(name="A", type="checking")])
        movement = self.save(db, ids["A"], "income", 1, "2000-01-01")
        late = datetime(2026, 12, 31, 23, 59, 59, tzinfo=timezone(timedelta(hours=-8)))  # UTC is already 2027
        self.assertEqual(self.export(db, [movement], now=late).file_name, "movimenti_20261231_235959.xlsx")
        self.assertEqual(self.export(db, [], now=NOW, language="en-GB").file_name, "movements_20261126_003015.xlsx")
        before = datetime.now().astimezone().replace(microsecond=0)
        result = exports.export_movements_xlsx(db, ids=[movement], expected_revision=storage.read_revision(db),
                                               language="it-IT")  # the real local clock
        after = datetime.now().astimezone()
        stamp = datetime.strptime(result.file_name, "movimenti_%Y%m%d_%H%M%S.xlsx")
        self.assertTrue(before.replace(tzinfo=None) <= stamp <= after.replace(tzinfo=None), result.file_name)
        self.assertEqual(repr(result), f"MovementExport(file_name='{result.file_name}')")


class Selection(ExportTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.q, ids = self.new_profile([ProductInput(name="A", type="checking"), ProductInput(name="B", type="cash")])
        self.a, self.b = ids["A"], ids["B"]
        self.same_day = [self.save(self.q, self.a, "expense", n, "2026-11-10", f"S{n}") for n in range(1, 6)]
        self.pair = self.transfer(self.q, self.a, self.b, 50, "2026-11-11", "2026-11-12")
        self.other = self.save(self.q, self.b, "income", 9, "2026-11-09", "Altro")

    def test_order_is_date_then_id_descending_whatever_the_input_order(self) -> None:
        chosen = self.same_day + [self.pair.in_id, self.other]
        first = self.export(self.q, chosen)
        second = self.export(self.q, list(reversed(chosen)))
        third = self.export(self.q, tuple(sorted(chosen)))
        self.assertEqual(first.file_bytes, second.file_bytes)  # same snapshot, same clock: the same document
        self.assertEqual(first.file_bytes, third.file_bytes)
        expected = [row[0] for row in self.q.execute(
            "SELECT description FROM transactions WHERE id IN ({}) ORDER BY date DESC, id DESC".format(
                ", ".join("?" * len(chosen))), chosen)]
        self.assertEqual([row[6] for row in matrix(first.file_bytes)[1:]], expected)

    def test_a_part_of_the_movements_and_each_side_of_a_transfer_on_its_own(self) -> None:
        self.assertEqual([row[6] for row in matrix(self.export(self.q, [self.same_day[2]]).file_bytes)[1:]], ["S3"])
        out_only = matrix(self.export(self.q, [self.pair.out_id]).file_bytes)[1:]
        self.assertEqual([(row[3], row[7]) for row in out_only], [("A", Decimal("-0.50"))])
        both = matrix(self.export(self.q, [self.pair.out_id, self.pair.in_id]).file_bytes)[1:]
        self.assertEqual([(row[0], row[3], row[7]) for row in both], [(date(2026, 11, 12), "B", Decimal("0.50")),
                                                                     (date(2026, 11, 11), "A", Decimal("-0.50"))])

    def test_invalid_input_is_refused_before_any_statement(self) -> None:
        good, revision = self.same_day[0], storage.read_revision(self.q)
        upper = good.upper()
        cases = [
            ({"ids": good}, "ids"), ({"ids": {good}}, "ids"), ({"ids": {good: True}}, "ids"),
            ({"ids": iter([good])}, "ids"), ({"ids": None}, "ids"), ({"ids": "all"}, "ids"),
            ({"ids": [good, "x" * 32]}, "ids[1]"), ({"ids": [upper]}, "ids[0]"), ({"ids": [7]}, "ids[0]"),
            ({"ids": [good, self.other, good]}, "ids[2]"),
            ({"revision": True}, "expected_revision"), ({"revision": -1}, "expected_revision"),
            ({"revision": "3"}, "expected_revision"), ({"revision": 3.0}, "expected_revision"),
            ({"language": "IT"}, "language"), ({"language": "fr"}, "language"), ({"language": None}, "language"),
            ({"language": ""}, "language"), ({"language": " it"}, "language"), ({"language": "it"}, "language"),
            ({"language": "en"}, "language"), ({"language": "it-it"}, "language"), ({"language": "fr-FR"}, "language"),
            ({"language": "../it-IT"}, "language"), ({"language": "it-IT.json"}, "language"),
        ]
        for case, field in cases:
            with self.subTest(case=case):
                arguments = {"ids": [good], "revision": revision, "language": "it-IT"} | case
                error, statements = self.assertExportRefused(self.q, "data.invalid", field, **arguments)
                self.assertEqual(statements, [])
                self.assertNotIn(good, str(error))

    def test_the_sheet_row_limit_is_checked_before_reading(self) -> None:
        self.assertEqual(exports.DATA_ROWS_MAX, 1_048_575)
        self.assertEqual(exports.SHEET_ROWS_MAX, xlsxwriter.worksheet.Worksheet().xls_rowmax)
        chosen = self.same_day[:4]
        with mock.patch.object(exports, "DATA_ROWS_MAX", 4):  # a small local limit stands for Excel's own
            self.assertEqual(len(matrix(self.export(self.q, chosen).file_bytes)), 5)
        with mock.patch.object(exports, "DATA_ROWS_MAX", 3):
            _, statements = self.assertExportRefused(self.q, "export.limits", ids=chosen)
        self.assertEqual(statements, [])


class LargeSelections(ExportTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.r, ids = self.new_profile([ProductInput(name="A", type="checking")])
        settings.save_settings(self.r, storage.read_revision(self.r), categories=[CategoryInput(name="Varie")])
        (category,) = self.r.execute("SELECT id FROM categories").fetchone()
        self.ids = self.bulk(self.r, ids["A"], 1_201, category_id=category)

    def test_more_ids_than_one_select_holds_in_one_snapshot_and_one_global_order(self) -> None:
        statements: list[str] = []
        selection = list(reversed(self.ids))
        with mock.patch.object(exports, "_local_now", return_value=NOW):
            result = exports.export_movements_xlsx(RecordingAllStatements(self.r, statements), ids=selection,
                                                   expected_revision=storage.read_revision(self.r), language="it-IT")
        reads = [s for s in statements if "FROM transactions AS t" in s]
        self.assertEqual(len(reads), 3)  # 500 + 500 + 201: never one read per id
        self.assertEqual([s.count("?") for s in reads], [500, 500, 201])
        self.assertEqual((statements[0], statements[-1]), ("BEGIN", "ROLLBACK"))
        self.assertTrue(all(s.split()[0].upper() == "SELECT" for s in statements[1:-1]), statements)
        expected = self.r.execute("SELECT description, note, amount_minor FROM transactions"
                                  " ORDER BY date DESC, id DESC").fetchall()
        rows = matrix(result.file_bytes)[1:]
        self.assertEqual([(row[6], row[9], cents(row[7])) for row in rows], expected)
        self.assertEqual({row[5] for row in rows}, {"Varie"})

    def test_a_missing_id_in_the_last_block_gives_no_file(self) -> None:
        unknown = secrets.token_hex(16)
        _, statements = self.assertExportRefused(self.r, "data.invalid", "ids[1201]", ids=self.ids + [unknown])
        self.assertEqual(len([s for s in statements if "FROM transactions AS t" in s]), 3)
        self.assertEqual(statements[-1], "ROLLBACK")

    def test_the_driver_limit_on_parameters_is_far_above_one_block(self) -> None:
        options = [row[0] for row in self.r.execute("PRAGMA compile_options")]
        self.assertIn("MAX_VARIABLE_NUMBER=250000", options)
        too_many = 250_001
        with self.assertRaisesRegex(sqlcipher3.OperationalError, "too many SQL variables"):
            self.r.execute("SELECT 1 WHERE 1 IN ({})".format(", ".join("?" * too_many)), [1] * too_many)
        self.assertLess(exports.IDS_PER_SELECT, 999)  # also below the historical limit of old SQLite builds


class Texts(ExportTestCase):
    HOSTILE = ["=1+1", "+12345", "-12345", "@SUM(A1)", " =1+1", "\t=1+1", "=HYPERLINK(\"https://example.com\",\"x\")",
               "001234", "1e3", "https://example.com", "mailto:x@example.com", "😀 non BMP 𝄞", "q́ combinante"]

    def test_hostile_texts_stay_literal_text_in_every_text_column(self) -> None:
        db, _ = self.new_profile([])
        for text in self.HOSTILE:
            with self.subTest(text=text):
                name = text.strip()  # names and descriptions are stored without outer spaces
                settings.save_settings(db, storage.read_revision(db), categories=[CategoryInput(name=name)],
                                       product_layout=ProductLayout(groups=[GroupInput(name=name, products=[
                                           ProductInput(name=name, type="checking")])], ungrouped_products=[],
                                           ungrouped_position=0))
                (product,) = db.execute("SELECT id FROM products").fetchone()
                (category,) = db.execute("SELECT id FROM categories").fetchone()
                movement = self.save(db, product, "expense", 1, "2026-11-01", name, note=text, category_id=category)
                file_bytes = self.export(db, [movement]).file_bytes
                row = matrix(file_bytes)[1]
                self.assertEqual((row[1], row[3], row[5], row[6], row[9]), (name, name, name, name, text))
                texts = raw_texts(file_bytes)
                self.assertEqual([texts[f"{c}2"] for c in "BDFGJ"], [name, name, name, name, text])
                self.assertEqual(Decimal(raw_cells(file_bytes)["H2"]["v"]), Decimal("-0.01"))
                members = parts(file_bytes)
                self.assertNotIn(b"<f>", members["xl/worksheets/sheet1.xml"])
                self.assertNotIn(b"hyperlink", members["xl/worksheets/sheet1.xml"].lower())
                self.assertFalse([n for n in members if "rels" in n and n not in (
                    "_rels/.rels", "xl/_rels/workbook.xml.rels")])  # the sheet has no relationships at all
                for rels in ("_rels/.rels", "xl/_rels/workbook.xml.rels", "[Content_Types].xml"):
                    lowered = members[rels].lower()
                    for word in (b"external", b"hyperlink", b"vba", b"macro", b"ddeservice", b"oleobject"):
                        self.assertNotIn(word, lowered, (rels, word))
                ledger.confirm_delete_movements(db, storage.read_revision(db), ids=[movement],
                                                as_of_date="2026-11-26", today=date(2026, 11, 26))
                settings.save_settings(db, storage.read_revision(db), categories=[], product_layout=ProductLayout(
                    groups=[], ungrouped_products=[], ungrouped_position=0))

    def test_spaces_line_breaks_controls_and_escapes_are_kept(self) -> None:
        db, ids = self.new_profile([ProductInput(name="A", type="checking")])
        notes = ["  due spazi  ", "a\rb", "a\r\nb", "a\nb", "\tTab\t", "_x0041_", "_x005F_", "_x0041__x0042_",
                 "_xZZZZ_", "x\x00y", "\x01\x1f\x7f", "￾￿", "_x0041", "<r>non rich", "<b>&amp;</b>",
                 "ﬁ Ａ é", "😀" * 2000, "​‍  ", "€£$₣"]
        movements = [self.save(db, ids["A"], "income", 1, (date(2026, 1, 1) + timedelta(days=n)).isoformat(),
                               f"D{n:02d}", note=note) for n, note in enumerate(notes)]
        stored = dict(db.execute("SELECT description, note FROM transactions").fetchall())
        description = "Ä" * 500
        movements.append(self.save(db, ids["A"], "income", 1, "2025-01-01", description, note=" "))
        file_bytes = self.export(db, movements).file_bytes
        texts = raw_texts(file_bytes)
        number_of = {texts[f"G{n}"]: n for n in range(2, len(movements) + 2)}
        for key, note in stored.items():
            self.assertEqual(texts[f"J{number_of[key]}"], note, repr(note))  # decoded exactly as stored
        self.assertEqual((texts[f"G{number_of[description]}"], texts[f"J{number_of[description]}"]),
                         (description, " "))
        rows = {row[6]: row[9] for row in matrix(file_bytes)[1:]}
        for key in ("D00", "D03", "D04", "D16", "D18"):  # no escape involved: openpyxl reads them as stored too
            self.assertEqual(rows[key], stored[key])
        raw = parts(file_bytes)["xl/sharedStrings.xml"].decode()
        self.assertIn("a_x000D_b", raw)  # CR is escaped (XML would turn it into LF), as the standard prescribes
        self.assertIn("_x005F_x0041_", raw)  # a literal escape sequence gets its underscore escaped

    def test_texts_the_library_cannot_write_faithfully_refuse_the_whole_export(self) -> None:
        db, ids = self.new_profile([ProductInput(name="A", type="checking")])
        keep = self.save(db, ids["A"], "income", 1, "2026-11-01", "Normale")
        for text in ("<r><t>x</t></r>", "<r></r>", "_x0041_x0042_", "_x004a_x004B_", "_x0041\x01", "_x0041\x1f",
                     "_x0041￾", "_x0041￿"):
            with self.subTest(text=text):
                movement = self.save(db, ids["A"], "income", 1, "2026-11-02", "Testo", note=text)
                error, _ = self.assertExportRefused(db, "export.unrepresentable", ids=[keep, movement])
                self.assertNotIn(text, str(error))
                ledger.confirm_delete_movements(db, storage.read_revision(db), ids=[movement],
                                                as_of_date="2026-11-26", today=date(2026, 11, 26))
        settings.save_settings(db, storage.read_revision(db), categories=[CategoryInput(name="<r>x</r>")])
        (category,) = db.execute("SELECT id FROM categories").fetchone()
        named = self.save(db, ids["A"], "expense", 1, "2026-11-03", "Con categoria", category_id=category)
        self.assertExportRefused(db, "export.unrepresentable", ids=[named])  # names are checked too
        self.assertEqual(len(matrix(self.export(db, [keep]).file_bytes)), 2)  # the other movements still export

    def test_every_return_code_of_the_library_is_checked(self) -> None:
        db, ids = self.new_profile([ProductInput(name="A", type="checking")])
        movement = self.save(db, ids["A"], "expense", 10, "2026-11-01", deduction_minor=5, note="n")
        worksheet = xlsxwriter.worksheet.Worksheet
        cases = [("write_string", -2, "export.unrepresentable"), ("write_string", -1, "export.limits"),
                 ("write_number", -1, "export.limits"), ("write_datetime", -1, "export.limits"),
                 ("write_string", -3, "internal"), ("write_number", 1, "internal")]
        for method, code, expected in cases:
            with self.subTest(method=method, code=code), mock.patch.object(worksheet, method, return_value=code):
                error, _ = self.assertExportRefused(db, expected, ids=[movement])
                self.assertIn("nothing was exported", str(error))


class Snapshot(ExportTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.s, self.ids = self.layout_profile()
        self.rows = [self.save(self.s, self.ids["Conto"], "expense", n, "2026-11-0" + str(n), f"M{n}",
                               category_id=self.ids["Salute"]) for n in range(1, 6)]

    def test_one_read_transaction_with_only_selects(self) -> None:
        statements: list[str] = []
        with mock.patch.object(exports, "_local_now", return_value=NOW):
            exports.export_movements_xlsx(RecordingAllStatements(self.s, statements), ids=self.rows,
                                          expected_revision=storage.read_revision(self.s), language="it-IT")
        self.assertEqual((statements[0], statements[-1]), ("BEGIN", "ROLLBACK"))
        self.assertEqual(len(statements), 5)  # revision, currency, one block of rows: no read per movement or name
        for sql in statements[1:-1]:
            self.assertEqual(sql.split()[0].upper(), "SELECT")
            self.assertNotRegex(sql.upper(), r"\b(TEMP|INSERT|UPDATE|DELETE|CREATE|DROP|PRAGMA)\b")

    def test_a_transaction_of_the_caller_is_refused_and_left_alone(self) -> None:
        self.s.execute("BEGIN")
        self.s.execute("UPDATE transactions SET note = 'uncommitted' WHERE id = ?", (self.rows[0],))
        with self.assertRaises(StorageError) as caught:
            exports.export_movements_xlsx(self.s, ids=self.rows, expected_revision=storage.read_revision(self.s),
                                          language="it-IT")
        self.assertEqual(caught.exception.code, "internal")
        self.assertTrue(self.s.in_transaction)
        self.assertEqual(self.s.execute("SELECT note FROM transactions WHERE id = ?", (self.rows[0],)).fetchone(),
                         ("uncommitted",))
        self.s.execute("ROLLBACK")
        self.assertEqual(len(matrix(self.export(self.s, self.rows).file_bytes)), 6)

    def test_an_error_while_reading_returns_nothing_and_ends_only_the_own_transaction(self) -> None:
        for marker in ("FROM transactions AS t", "currency_code", "data_revision"):
            failing = FailingConnection(self.s, marker, sqlcipher3.OperationalError("disk I/O error"))
            with self.assertRaisesRegex(sqlcipher3.OperationalError, "disk I/O error"):
                exports.export_movements_xlsx(failing, ids=self.rows, expected_revision=storage.read_revision(self.s),
                                              language="it-IT")
            self.assertEqual(failing.statements[-1], "ROLLBACK")
            self.assertFalse(self.s.in_transaction)
        failing = FailingConnection(self.s, "BEGIN", sqlcipher3.OperationalError("database is locked"))
        with self.assertRaisesRegex(sqlcipher3.OperationalError, "database is locked"):
            exports.export_movements_xlsx(failing, ids=self.rows, expected_revision=storage.read_revision(self.s),
                                          language="it-IT")
        self.assertEqual(failing.statements, ["BEGIN"])
        self.assertFalse(self.s.in_transaction)
        self.assertEqual(len(matrix(self.export(self.s, self.rows).file_bytes)), 6)  # the connection still works

    def test_the_encrypted_file_is_unchanged_by_exports(self) -> None:
        path, profile_id = self.profile_path(self.s), self.profile_path(self.s).stem
        self.s.close()
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        self.s = profiles.open_profile(self.lock, profile_id, self.password)
        self.addCleanup(self.s.close)
        self.export(self.s, self.rows)
        self.export(self.s, [], language="en-GB")
        self.s.close()
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)
        self.s = profiles.open_profile(self.lock, profile_id, self.password)
        self.addCleanup(self.s.close)

    def test_missing_references_and_unknown_values_are_damage_never_a_quiet_row(self) -> None:
        damages = [
            ("UPDATE transactions SET product_id = ? WHERE description = 'M1'", "product"),
            ("UPDATE products SET group_id = ? WHERE name = 'Conto'", "group"),
            ("UPDATE transactions SET category_id = ? WHERE description = 'M1'", "category"),
            ("UPDATE products SET type = 'debit_card' WHERE name = 'Conto'", "type"),
            ("UPDATE transactions SET date = '2026-02-30' WHERE description = 'M1'", "date"),
        ]
        for sql, what in damages:
            with self.subTest(what=what):
                db, ids = self.layout_profile()
                movement = self.save(db, ids["Conto"], "expense", 1, "2026-11-01", "M1",
                                     category_id=ids["Salute"])
                self.damage(db, sql, (secrets.token_hex(16),) if "?" in sql else ())
                error, _ = self.assertExportRefused(db, "profile.damaged", ids=[movement])
                self.assertNotIn(movement, str(error))
        db, ids = self.layout_profile()
        movement = self.save(db, ids["Portafoglio"], "expense", 1, "2026-11-01", "Senza gruppo né categoria")
        self.assertEqual(matrix(self.export(db, [movement]).file_bytes)[1][1:6],
                         (None, "Portafoglio digitale", "Portafoglio", "Spesa", None))  # absent is not damage

    def test_a_concurrent_write_cannot_slip_between_two_blocks(self) -> None:
        other = profiles.open_profile(self.lock, self.profile_path(self.s).stem, self.password)
        self.addCleanup(other.close)
        other.execute("PRAGMA busy_timeout = 0")  # fail at once instead of waiting for the reader
        self.assertEqual(self.s.execute("PRAGMA journal_mode").fetchone(), ("delete",))
        attempts, original = [], exports._read_chunk

        def read_block_then_rename(db, ids):
            block = original(db, ids)
            try:
                settings.save_settings(other, storage.read_revision(other), categories=[
                    CategoryInput(id=self.ids["Salute"], name="Rinominata"), CategoryInput(id=self.ids["Stipendio"],
                                                                                          name="Stipendio")])
                attempts.append("committed")
            except Exception as error:  # the expected refusal of the concurrent commit
                attempts.append(type(error).__name__ + ": " + str(error))
            return block

        revision = storage.read_revision(self.s)
        with mock.patch.object(exports, "IDS_PER_SELECT", 2), mock.patch.object(exports, "_read_chunk",
                                                                                read_block_then_rename):
            result = self.export(self.s, self.rows, revision=revision)
        self.assertEqual(len(attempts), 3)  # three blocks of 2, 2 and 1 ids
        self.assertTrue(all("locked" in attempt for attempt in attempts), attempts)
        self.assertEqual({row[5] for row in matrix(result.file_bytes)[1:]}, {"Salute"})  # one state only
        settings.save_settings(other, storage.read_revision(other), categories=[
            CategoryInput(id=self.ids["Salute"], name="Rinominata"), CategoryInput(id=self.ids["Stipendio"],
                                                                                  name="Stipendio")])
        self.assertEqual(storage.read_revision(self.s), revision + 1)  # after the export the write goes on

    def test_the_snapshot_is_closed_before_the_workbook_is_built(self) -> None:
        other = profiles.open_profile(self.lock, self.profile_path(self.s).stem, self.password)
        self.addCleanup(other.close)
        other.execute("PRAGMA busy_timeout = 0")
        seen, original = [], exports._build_workbook

        def write_meanwhile_then_build(rows, currency_code, language, now):
            seen.append(self.s.in_transaction)
            self.save(other, self.ids["Conto"], "income", 77, "2026-11-30", "Concorrente")  # commits at once
            settings.save_settings(other, storage.read_revision(other), categories=[
                CategoryInput(id=self.ids["Salute"], name="Dopo"), CategoryInput(id=self.ids["Stipendio"],
                                                                                name="Stipendio")])
            return original(rows, currency_code, language, now)

        revision = storage.read_revision(self.s)
        with mock.patch.object(exports, "_local_now", return_value=NOW), mock.patch.object(
                exports, "_build_workbook", write_meanwhile_then_build):
            result = exports.export_movements_xlsx(self.s, ids=self.rows, expected_revision=revision, language="it-IT")
        self.assertEqual(seen, [False])  # no lock is held while the workbook is built
        rows = matrix(result.file_bytes)[1:]
        self.assertEqual(({row[5] for row in rows}, len(rows)), ({"Salute"}, 5))  # the snapshot that was read
        self.assertEqual(storage.read_revision(self.s), revision + 2)
        self.assertExportRefused(self.s, "data.conflict", ids=self.rows, revision=revision)
        self.assertEqual({row[5] for row in matrix(self.export(self.s, self.rows).file_bytes)[1:]}, {"Dopo"})


# Audit hook (PEP 578): Python reports every file it opens ("open", also for os.open and io.open) and every
# temporary file or folder that the tempfile module makes. XlsxWriter is pure Python, so all its file activity
# passes here. The hook cannot be removed; it records only while `_FILE_EVENTS["on"]` is True.
_FILE_EVENTS: dict = {"on": False, "seen": []}
_WATCHED = ("open", "tempfile.mkstemp", "tempfile.mkdtemp", "os.mkdir", "os.rename", "os.remove", "shutil.copyfile")


def _record_file_events(event: str, arguments: tuple) -> None:
    if _FILE_EVENTS["on"] and event in _WATCHED:
        # "open" also reports the mode: the only file an export may open is its catalogue, read-only.
        mode = arguments[1] if event == "open" and len(arguments) > 1 else ""
        _FILE_EVENTS["seen"].append((event, str(arguments[0]) if arguments else "", mode))


sys.addaudithook(_record_file_events)


class NoTemporaryFiles(ExportTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.t, ids = self.new_profile([ProductInput(name="A", type="checking")])
        self.rows = [self.save(self.t, ids["A"], "expense", n, "2026-11-01", f"Riservato {n}", note="segreto")
                     for n in range(1, 4)]
        self.export(self.t, self.rows)  # warm-up: every lazy import of the libraries is done before watching

    def watched(self, action) -> list[tuple[str, str]]:
        _FILE_EVENTS["seen"].clear()
        _FILE_EVENTS["on"] = True
        try:
            action()
        finally:
            _FILE_EVENTS["on"] = False
        return list(_FILE_EVENTS["seen"])

    @staticmethod
    def catalogue_read(code: str) -> list[tuple[str, str, str]]:
        """The one file event an export has: reading the static catalogue of its language (export texts). No
        financial content is ever written to a file."""
        return [("open", str(languages.LOCALES / (code + ".json")), "r")]  # io.open reports "r" for read_bytes

    def test_a_normal_export_opens_or_creates_no_file(self) -> None:
        events = self.watched(lambda: self.export(self.t, self.rows))
        self.assertEqual(events, self.catalogue_read("it-IT"))
        events = self.watched(lambda: self.export(self.t, [], language="en-GB"))
        self.assertEqual(events, self.catalogue_read("en-GB"))

    def test_failures_while_writing_or_closing_leave_no_file_and_no_bytes(self) -> None:
        def failing():
            def run():
                with self.assertRaises(StorageError) as caught:
                    exports.export_movements_xlsx(self.t, ids=self.rows,
                                                  expected_revision=storage.read_revision(self.t), language="it-IT")
                self.assertEqual(caught.exception.code, "internal")
                self.assertNotIn("Riservato", str(caught.exception))
                self.assertIsNone(caught.exception.__cause__)
                self.assertFalse(self.t.in_transaction)
            return run

        with mock.patch.object(xlsxwriter.worksheet.Worksheet, "write_string", side_effect=MemoryError()):
            self.assertEqual(self.watched(failing()), self.catalogue_read("it-IT"))
        with mock.patch.object(xlsxwriter.workbook.Workbook, "_store_workbook",
                               side_effect=zipfile.LargeZipFile("Riservato")):  # the ZIP step fails
            self.assertEqual(self.watched(failing()), self.catalogue_read("it-IT"))
        with mock.patch.object(xlsxwriter.workbook.Workbook, "_store_workbook", side_effect=OSError("Riservato")):
            self.assertEqual(self.watched(failing()), self.catalogue_read("it-IT"))
        with mock.patch.object(xlsxwriter.worksheet.Worksheet, "write_number", side_effect=TypeError("bug")):
            with self.assertRaises(TypeError):  # a programming error is not hidden as a controlled one
                exports.export_movements_xlsx(self.t, ids=self.rows, expected_revision=storage.read_revision(self.t),
                                              language="it-IT")
        self.assertFalse(self.t.in_transaction)

    def test_the_watch_does_see_the_temporary_files_of_the_library_file_mode(self) -> None:
        # Positive control: the same export with in_memory off, inside an isolated test folder only. The library
        # then writes every XML part to a temporary file: the watch must see it.
        with tempfile.TemporaryDirectory(prefix="pecunia-export-control-") as folder:
            options = dict(exports.WORKBOOK_OPTIONS, in_memory=False, tmpdir=folder)
            with mock.patch.object(exports, "WORKBOOK_OPTIONS", options):
                events = self.watched(lambda: self.export(self.t, self.rows))
        made = [path for event, path, _mode in events if event == "tempfile.mkstemp"]
        self.assertGreaterEqual(len(made), 5)
        self.assertTrue(all(Path(path).parent == Path(folder) for path in made), made)
        self.assertTrue(any(event == "open" and Path(path).parent == Path(folder) for event, path, _mode in events))


class Dependency(ExportTestCase):
    def test_the_pinned_xlsxwriter_from_the_project_environment(self) -> None:
        requirements = (Path(__file__).resolve().parents[1] / "scripts" / "requirements-runtime.txt").read_text()
        pins = dict(re.findall(r"^([A-Za-z0-9_]+)==([0-9.]+) --hash=sha256:[0-9a-f]{64}$", requirements, re.M))
        self.assertEqual(pins.get("xlsxwriter"), "3.3.4")
        self.assertEqual(xlsxwriter.__version__, pins["xlsxwriter"])
        self.assertTrue(Path(xlsxwriter.__file__).resolve().is_relative_to(Path(sys.prefix).resolve()))
        self.assertNotEqual(sys.prefix, sys.base_prefix)  # the project's virtual environment
        self.assertEqual(exports.WORKBOOK_OPTIONS, {"in_memory": True, "strings_to_formulas": False,
                                                    "strings_to_urls": False, "strings_to_numbers": False})
        # The import side is unchanged: the same openpyxl pin, with the hardened XML parser.
        import openpyxl.xml
        self.assertEqual((openpyxl.__version__, pins.get("openpyxl")), ("3.1.5", "3.1.5"))
        self.assertTrue(openpyxl.xml.DEFUSEDXML)
        self.assertFalse(openpyxl.xml.LXML)


if __name__ == "__main__":
    unittest.main()
