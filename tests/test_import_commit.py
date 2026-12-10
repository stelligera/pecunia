"""Tests of the atomic import confirmation of ordinary movements (`pecunia.import_commit.commit_import_movements`).

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -W error::ResourceWarning -m unittest tests.test_import_commit -v

Real encrypted profiles (fixtures of `tests/test_transfers.py`: Checking, Wallet, Card, categories Food and Salary,
one manual expense "Groceries"); synthetic CSV/XLSX files built in memory. Every refusal must leave all tables,
the revision and the encrypted file unchanged and no transaction open. Failures are injected with TEMP triggers on
the test connection (they disappear with it) and one real crash is produced in a child process.
"""

from __future__ import annotations

import dataclasses
import hashlib
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import sqlcipher3

from pecunia import profiles, settings, storage
from pecunia.import_commit import ImportCommitResult, ImportRowChoice, commit_import_movements
from pecunia.import_preview import EXISTING, NEW, POSSIBLE, import_key, preview_import_duplicates
from pecunia.settings import CategoryInput, ProductInput, ProductLayout, RuleInput
from pecunia.storage import StorageError
from tests.test_delete_preview import RecordingConnection
from tests.test_import_inspect import workbook_bytes
from tests.test_import_preview import PreviewTestCase, model, statement
from tests.test_import_mapping import csv_file
from tests.test_storage_recovery import JOURNAL_MAGIC, finish
from tests.test_transfers import RollbackFails
from tests.test_storage import install_deferred_fk_failure

NEW_DIR = Path(__file__).resolve().parents[1]
TIMESTAMP = re.compile(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\Z")


def choice(source_row, category_id=None, *, possible=False, contended=False) -> ImportRowChoice:
    return ImportRowChoice(source_row=source_row, category_id=category_id, confirm_possible=possible,
                           confirm_contended=contended)


class CommitTestCase(PreviewTestCase):
    def commit(self, data: bytes, choices, *, preview=None, file_name: str = "statement.csv", model_=None,
               product_id: str | None = None, sheet_name: str | None = None,
               confirm_missing_currency: bool = True, connection=None) -> ImportCommitResult:
        """Preview (unless given) and commit; on success the revision grew by exactly 1."""
        model_ = model_ or model()
        product_id = product_id or self.checking
        if preview is None:
            preview = preview_import_duplicates(self.db, data, file_name=file_name, model=model_,
                                                product_id=product_id, sheet_name=sheet_name)
        before = self.revision
        result = commit_import_movements(connection or self.db, preview, data, file_name=file_name, model=model_,
                                         product_id=product_id, sheet_name=preview.application.sheet_name
                                         if sheet_name is None else sheet_name, rows=choices,
                                         confirm_missing_currency=confirm_missing_currency)
        self.assertEqual((result.revision, self.revision), (before + 1, before + 1))
        self.assertFalse(self.db.in_transaction)
        return result

    def assertCommitRefused(self, code: str, data: bytes, choices, field: str | None = None, **arguments
                            ) -> StorageError:
        before, revision = self.snapshot(), self.revision
        with self.assertRaises(StorageError) as caught:
            self.commit(data, choices, **arguments)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        if field is not None:
            self.assertIn(f"'{field}'", str(caught.exception))
        self.assertEqual((self.snapshot(), self.revision), (before, revision), "a refused commit changed data")
        self.assertFalse(self.db.in_transaction, "a refused commit left a transaction open")
        return caught.exception

    def batch_row(self, batch_id: str) -> dict:
        cursor = self.db.execute("SELECT * FROM import_batches WHERE id = ?", (batch_id,))
        return dict(zip([c[0] for c in cursor.description], cursor.fetchone()))

    def batch_movements(self, batch_id: str) -> list[dict]:
        cursor = self.db.execute("SELECT * FROM transactions WHERE import_batch_id = ? ORDER BY source_row", (batch_id,))
        names = [c[0] for c in cursor.description]
        return [dict(zip(names, values)) for values in cursor.fetchall()]

    def counts(self) -> tuple[int, int]:
        return (self.db.execute("SELECT count(*) FROM import_batches").fetchone()[0],
                self.db.execute("SELECT count(*) FROM transactions").fetchone()[0])


class ContractAndInputs(CommitTestCase):
    def test_unknown_options_and_missing_consents_are_refused_by_the_signature(self) -> None:
        data = statement("21/11/2026;Caffè;-1,50")
        preview = self.preview(data)
        # `link_transaction_id`, `match_planned_id` and `accept_differences` are also part of the row choice
        # (tests/test_import_commit_links.py, tests/test_import_commit_plans.py); they are still not arguments of
        # the commit itself, and any other field of the row choice is refused.
        with self.assertRaises(TypeError):
            ImportRowChoice(source_row=2, category_id=None, confirm_possible=False, confirm_contended=False,
                            confirm_everything=True)
        for extra in ({"link_transaction_id": secrets.token_hex(16)}, {"match_planned_id": secrets.token_hex(16)},
                      {"accept_differences": True}):
            with self.subTest(extra=extra):
                with self.assertRaises(TypeError):
                    commit_import_movements(self.db, preview, data, file_name="statement.csv", model=model(),
                                            product_id=self.checking, sheet_name=None, rows=[choice(2)],
                                            confirm_missing_currency=True, **extra)
        with self.assertRaises(TypeError):
            ImportRowChoice(source_row=2, category_id=None)  # no default may stand for a consent
        self.assertEqual(self.counts(), (0, 1))

    def test_malformed_requests(self) -> None:
        data = statement("21/11/2026;Caffè;-1,50", "22/11/2026;Pane;-2,00")
        cases = [
            ([], "rows"), ("2", "rows"), ([{"source_row": 2}], "rows[0]"),
            ([choice(True)], "rows[0].source_row"), ([choice(0)], "rows[0].source_row"),
            ([choice("2")], "rows[0].source_row"), ([choice(2, True)], "rows[0].category_id"),
            ([choice(2, "ABC")], "rows[0].category_id"),
            ([ImportRowChoice(source_row=2, category_id=None, confirm_possible=1, confirm_contended=False)],
             "rows[0].confirm_possible"),
            ([ImportRowChoice(source_row=2, category_id=None, confirm_possible=False, confirm_contended=None)],
             "rows[0].confirm_contended"),
            ([choice(2), choice(3), choice(2)], "rows[2].source_row"), ([choice(99)], "rows[0].source_row"),
            ([choice(2, secrets.token_hex(16))], "rows[0].category_id"),
        ]
        for choices, field in cases:
            with self.subTest(field=field, choices=choices):
                self.assertCommitRefused("data.invalid", data, choices, field)
        self.assertCommitRefused("data.invalid", data, [choice(2)], "confirm_missing_currency",
                                 confirm_missing_currency=1)
        with self.assertRaises(StorageError) as caught:
            commit_import_movements(self.db, "preview", data, file_name="statement.csv", model=model(),
                                    product_id=self.checking, sheet_name=None, rows=[choice(2)],
                                    confirm_missing_currency=True)
        self.assertIn("'preview'", str(caught.exception))
        self.assertEqual(self.counts(), (0, 1))


class CategoryCreation(CommitTestCase):
    def classified(self, lines, auto=True):
        data = csv_file("Data;Descrizione;Importo;Categoria", *lines)
        mapping = model(columns={"date": "Data", "amount": "Importo", "category": "Categoria"})
        return data, mapping, self.preview(data, model=mapping, auto_create_categories=auto)

    def creation(self, preview, source, **changes):
        row = next(row for row in preview.rows if row.source_row == source)
        return dataclasses.replace(choice(source), create_category_group=row.category_group, **changes)

    def test_native_group_identity_rules_invalid_names_and_only_needed_categories(self):
        self.fixture([("INSERT INTO rules (id, position, pattern, category_id) VALUES (?, 0, 'coffee', ?)",
                       (secrets.token_hex(16), self.food))])
        data, mapping, preview = self.classified([
            "21/11/2026;coffee;-1,00;Unused rule group",
            "21/11/2026;First;-2,00; École ", "22/11/2026;Second;-3,00;e\u0301COLE",
            "21/11/2026;Existing;-4,00; fOoD ", "21/11/2026;Invalid;-5,00;" + "x"*81,
            "21/11/2026;Unselected;-6,00;Not needed", "31/02/2026;Invalid row;-7,00;Invalid row group",
            "21/11/2026;Empty;-8,00;"])
        rows = {r.source_row:r for r in preview.rows}
        self.assertEqual(rows[2].suggested_category_id, self.food)
        self.assertIsNone(rows[2].suggested_creation_group)
        self.assertEqual(rows[3].category_group, rows[4].category_group)
        self.assertEqual(rows[5].suggested_category_id, self.food)
        self.assertTrue(next(g for g in preview.category_groups if g.reference==rows[6].category_group).invalid_name)
        self.assertIsNone(rows[9].category_group)
        self.assertFalse(any('Invalid row group' in g.variants for g in preview.category_groups))
        revision=self.revision
        result=self.commit(data,[choice(2),self.creation(preview,3),self.creation(preview,4),choice(5),choice(6,self.salary)],preview=preview,model_=mapping)
        names=dict(self.db.execute('SELECT name, id FROM categories'))
        self.assertEqual(set(names),{'Food','Salary','École'})
        self.assertEqual(self.db.execute('SELECT name_key FROM categories WHERE name=?',('École',)).fetchone()[0],'école')
        actual=self.db.execute('SELECT source_row, category_id, bank_category, amount_minor FROM transactions WHERE import_batch_id=? ORDER BY source_row',(result.batch_id,)).fetchall()
        self.assertEqual([r[0] for r in actual],[2,3,4,5,6])
        self.assertEqual([r[1] for r in actual],[None,names['École'],names['École'],None,self.salary])
        self.assertEqual([r[2] for r in actual],[rows[i].candidate.bank_category for i in [2,3,4,5,6]])
        self.assertEqual(sum(r[3] for r in actual),-1500)
        self.assertEqual(self.revision,revision+1)
        self.assertEqual(self.db.execute('PRAGMA integrity_check').fetchall(),[('ok',)])
        self.assertEqual(self.db.execute('PRAGMA foreign_key_check').fetchall(),[])

    def test_creation_authority_is_bound_to_option_group_and_row(self):
        for auto in (False,True):
            data,mapping,preview=self.classified(['21/11/2026;One;-1,00;New','22/11/2026;Two;-2,00;Other'],auto)
            before=self.snapshot()
            cases=[dataclasses.replace(choice(2),create_category_group='invented'),
                   dataclasses.replace(choice(2),create_category_group=preview.rows[1].category_group),
                   dataclasses.replace(choice(2,self.food),create_category_group=preview.rows[0].category_group),
                   dataclasses.replace(choice(2),create_category_group=True)]
            if not auto:cases.append(self.creation(preview,2))
            for selected in cases:
                with self.subTest(auto=auto,choice=selected),self.assertRaises(StorageError):
                    self.commit(data,[selected],preview=preview,model_=mapping)
                self.assertEqual(self.snapshot(),before)
        for value in (1,'true',None):
            with self.assertRaises(StorageError):self.classified(['21/11/2026;X;-1;New'],value)

    def test_possible_contended_and_existing_rows_do_not_bypass_consents_or_create_residue(self):
        data,mapping,_=self.classified(['21/11/2026;one;-1,00;New','21/11/2026;other;-1,00;New','21/11/2026;existing;-3,00;Already imported'])
        old=statement('21/11/2026;one;-1,00')
        identifier=self.imported(self.batch(old),self.checking,-100,date='2026-11-21',row=2,description='one')
        self.edit(identifier,description='other')
        self.imported(self.batch(data),self.checking,-300,date='2026-11-21',row=4,description='existing')
        preview=self.preview(data,model=mapping,auto_create_categories=True)
        self.assertEqual([r.classification for r in preview.rows],[POSSIBLE,NEW,EXISTING])
        self.assertTrue(preview.rows[1].matching_contended)
        self.assertEqual(len(preview.category_groups),1);self.assertEqual(preview.category_groups[0].count,2)
        before=self.snapshot()
        for selected in ([self.creation(preview,2)], [self.creation(preview,2,confirm_possible=True),self.creation(preview,3)]):
            with self.assertRaises(StorageError) as caught:self.commit(data,selected,preview=preview,model_=mapping)
            self.assertEqual(caught.exception.code,'import.confirmation_required');self.assertEqual(self.snapshot(),before)
        result=self.commit(data,[self.creation(preview,2,confirm_possible=True),self.creation(preview,3,confirm_contended=True)],preview=preview,model_=mapping)
        self.assertEqual(result.created_count,2)
        self.assertEqual(self.db.execute("SELECT name FROM categories WHERE name NOT IN ('Food','Salary')").fetchall(),[('New',)])

    def test_errors_after_category_insert_and_deferred_commit_roll_back_everything(self):
        data,mapping,preview=self.classified(['21/11/2026;One;-1,00;New'])
        before=self.snapshot()
        self.db.execute("CREATE TEMP TRIGGER fail_category_import BEFORE INSERT ON import_batches BEGIN SELECT RAISE(ABORT, 'synthetic after categories'); END")
        with self.assertRaises(sqlcipher3.IntegrityError):
            self.commit(data,[self.creation(preview,2)],preview=preview,model_=mapping)
        self.assertEqual(self.snapshot(),before)
        self.db.execute('DROP TRIGGER temp.fail_category_import')
        install_deferred_fk_failure(self.db, "category_deferred_failure")
        with self.assertRaises(sqlcipher3.IntegrityError):
            self.commit(data,[self.creation(preview,2)],preview=preview,model_=mapping)
        self.assertEqual(self.snapshot(),before)
        self.assertFalse(self.db.in_transaction)

    def test_category_revision_conflict_never_adopts_another_new_category(self):
        data,mapping,preview=self.classified(['21/11/2026;One;-1,00;New'])
        settings.save_settings(self.db,self.revision,categories=[CategoryInput(id=self.food,name='Food'),CategoryInput(id=self.salary,name='Salary'),CategoryInput(name='New')])
        before=self.snapshot()
        with self.assertRaises(StorageError) as caught:self.commit(data,[self.creation(preview,2)],preview=preview,model_=mapping)
        self.assertEqual(caught.exception.code,'data.conflict');self.assertEqual(self.snapshot(),before)

    def test_created_category_is_remembered_on_transfer_and_preserved_on_plan_match(self):
        from tests.test_import_commit_plans import PlanTestCase
        other=self.manual(self.wallet,100,date='2026-11-21',description='Synthetic counterpart')
        planned=PlanTestCase.plan(self,self.checking,-200,day='2026-11-22')
        data,mapping,preview=self.classified(['21/11/2026;Transfer;-1,00;New','22/11/2026;Planned;-2,00;New'])
        first=dataclasses.replace(self.creation(preview,2),link_transaction_id=other)
        second=dataclasses.replace(self.creation(preview,3),match_planned_id=planned)
        result=self.commit(data,[first,second],preview=preview,model_=mapping)
        category=self.db.execute("SELECT id FROM categories WHERE name='New'").fetchone()[0]
        records=self.batch_movements(result.batch_id)
        self.assertEqual((records[0]['kind'],records[0]['category_id'],records[0]['category_before_transfer_id']),('transfer',None,category))
        self.assertEqual(records[1]['category_id'],category)
        self.assertEqual(self.db.execute('SELECT transaction_id FROM plan_matches WHERE planned_id=?',(planned,)).fetchone()[0],records[1]['id'])
        pair=self.db.execute('SELECT transfer_leg, amount_minor FROM transactions WHERE transfer_id=? ORDER BY transfer_leg',(records[0]['transfer_id'],)).fetchall()
        self.assertEqual(pair,[('in',100),('out',-100)])
        self.assertEqual(self.db.execute('PRAGMA foreign_key_check').fetchall(),[])

    def test_name_boundaries_variants_and_representative_linear_groups(self):
        lines=['21/11/2026;Row '+str(i)+';-0,01;Group '+str(i%100) for i in range(1000)]
        lines+=['21/11/2026;Limit;-0,01;'+'x'*80,'21/11/2026;Too long;-0,01;'+'x'*81,
                '21/11/2026;Different invalid;-0,01;'+'X'*81]
        data,mapping,preview=self.classified(lines)
        self.assertEqual(len(preview.category_groups),103)
        self.assertEqual([g.count for g in preview.category_groups[:100]],[10]*100)
        self.assertIsNotNone(preview.category_groups[-3].creation_name)
        self.assertTrue(all(g.invalid_name for g in preview.category_groups[-2:]))
        self.assertNotEqual(preview.category_groups[-1].reference,preview.category_groups[-2].reference)
        self.assertEqual(len({r.category_group for r in preview.rows}),103)


class OrdinaryImport(CommitTestCase):
    def test_csv_rows_become_movements_with_their_bank_origin(self) -> None:
        rich = model(columns={"date": "Data", "amount": "Importo", "note": "Note", "category": "Categoria"})
        data = csv_file("Banca Esempio - estratto conto", "", "Data;Descrizione;Importo;Note;Categoria",
                        "21/11/2026;Caffè;-1,50;;Bar", "22/11/2026;Stipendio;1500,00;novembre;Lavoro", "",
                        "31/02/2026;Errata;-1,00;;", "23/11/2026;Pane;-2,00;  nota  ;")
        preview = self.preview(data, model=rich)
        self.assertEqual(([r.source_row for r in preview.rows], [i.source_row for i in preview.application.row_issues]),
                         ([4, 5, 8], [7]))
        revision = self.revision
        result = self.commit(data, [choice(8), choice(5, self.salary)], preview=preview, model_=rich)
        self.assertEqual((result.created_count, result.revision), (2, revision + 1))
        batch = self.batch_row(result.batch_id)
        self.assertEqual((batch["file_name"], batch["file_sha256"], batch["sheet_name"], batch["created_count"]),
                         ("statement.csv", hashlib.sha256(data).hexdigest(), None, 2))
        self.assertRegex(batch["created_at"], TIMESTAMP)
        movements = self.batch_movements(result.batch_id)
        keys = {r.source_row: r.import_key for r in preview.rows}
        self.assertEqual([(m["source_row"], m["date"], m["kind"], m["amount_minor"], m["description"], m["note"],
                           m["bank_category"], m["category_id"], m["import_key"], m["product_id"]) for m in movements],
                         [(5, "2026-11-22", "income", 150000, "Stipendio", "novembre", "Lavoro", self.salary, keys[5],
                           self.checking),
                          (8, "2026-11-23", "expense", -200, "Pane", "  nota  ", None, None, keys[8], self.checking)])
        # The duplicate key of import_preview
        self.assertEqual(keys[8], import_key(self.checking, "2026-11-23", -200, "Pane"))
        for m in movements:
            self.assertEqual((m["change_count"], m["transfer_id"], m["transfer_leg"], m["transfer_peer_leg"],
                              m["transfer_peer_amount_minor"], m["category_before_transfer_id"], m["deduction_minor"]),
                             (0, None, None, None, None, None, None))
            self.assertEqual((m["created_at"], m["updated_at"]), (batch["created_at"], batch["created_at"]))
        before = self.snapshot()
        self.reopen()  # schema and invariants checked again by the profile API
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(self.db.execute("PRAGMA quick_check").fetchall(), [("ok",)])
        self.assertEqual(self.db.execute("PRAGMA user_version").fetchone()[0], 1)
        again = self.preview(data, model=rich)  # the imported rows are now the same rows of the same file
        self.assertEqual([(r.source_row, r.classification) for r in again.rows],
                         [(4, NEW), (5, EXISTING), (8, EXISTING)])
        self.assertEqual({r.transaction_id for r in again.rows if r.classification == EXISTING},
                         {m["id"] for m in movements})

    def test_xlsx_with_an_explicit_sheet_and_amounts_at_the_limits(self) -> None:
        header = ["Data", "Descrizione", "Importo"]
        book = workbook_bytes({"Conto": [header, ["21/11/2026", "Altro", "-5,00"]],
                               "Carta": [["Estratto carta"], header, ["21/11/2026", "Minimo", "0,01"],
                                         ["21/11/2026", "Meno minimo", "-0,01"],
                                         ["22/11/2026", "Massimo", "100000000000,00"],
                                         ["22/11/2026", "Meno massimo", "-100000000000,00"]]})
        result = self.commit(book, [choice(3), choice(4), choice(5), choice(6)], file_name="b.xlsx", sheet_name="Carta")
        self.assertEqual(self.batch_row(result.batch_id)["sheet_name"], "Carta")
        self.assertEqual([(m["source_row"], m["amount_minor"], m["kind"]) for m in self.batch_movements(result.batch_id)],
                         [(3, 1, "income"), (4, -1, "expense"), (5, 10**13, "income"), (6, -10**13, "expense")])

    def test_split_mode_zero_rule(self) -> None:
        split = model(columns={"date": "Data", "income": "Entrate", "expense": "Uscite"}, amount_mode="split")
        data = csv_file("Data;Descrizione;Entrate;Uscite", "21/11/2026;Zeri;0;0", "21/11/2026;Spesa;0;3,00")
        error = self.assertCommitRefused("data.invalid", data, [choice(2)], "rows[0].source_row", model_=split)
        self.assertIn("has errors in the file", str(error))  # 0/0: no amount, a row error of the mapping
        result = self.commit(data, [choice(3)], model_=split)
        self.assertEqual([(m["kind"], m["amount_minor"]) for m in self.batch_movements(result.batch_id)],
                         [("expense", -300)])

    def test_category_only_from_the_explicit_choice(self) -> None:
        settings.save_settings(self.db, self.revision, rules=[RuleInput(pattern="caff", category_id=self.food)])
        data = statement("21/11/2026;Caffè;-1,50", "21/11/2026;Caffè grande;-2,50")
        preview = self.preview(data)
        self.assertEqual([r.suggested_category_id for r in preview.rows], [self.food, self.food])
        result = self.commit(data, [choice(2), choice(3, self.food)], preview=preview)
        self.assertEqual([m["category_id"] for m in self.batch_movements(result.batch_id)], [None, self.food])

    def test_product_type_is_checked_inside_the_transaction(self) -> None:
        data = statement("21/11/2026;Caffè;-1,50")
        preview = self.preview(data)  # universal model
        self.assertCommitRefused("data.invalid", data, [choice(2)], "model.product_type", preview=preview,
                                 model_=model(product_type="wallet"))
        result = self.commit(data, [choice(2)], preview=preview, model_=model(product_type="checking"))
        self.assertEqual(result.created_count, 1)

    def test_nothing_to_write_writes_nothing(self) -> None:
        data = statement("21/11/2026;Caffè;-1,50")
        self.commit(data, [choice(2)])
        self.assertCommitRefused("data.invalid", data, [choice(2)], "rows[0].source_row")  # existing only
        self.assertCommitRefused("data.invalid", data, [], "rows")
        self.assertEqual(self.counts(), (1, 2))


class DuplicatesAndConsents(CommitTestCase):
    def test_an_existing_row_refuses_the_whole_request(self) -> None:
        data = statement("21/11/2026;Caffè;-1,50", "22/11/2026;Pane;-2,00")
        self.commit(data, [choice(2)])
        preview = self.preview(data, file_name="renamed.csv")
        self.assertEqual([r.classification for r in preview.rows], [EXISTING, NEW])
        self.assertCommitRefused("data.invalid", data, [choice(3), choice(2)], "rows[1].source_row",
                                 preview=preview, file_name="renamed.csv")
        self.assertEqual(self.commit(data, [choice(3)], preview=preview, file_name="renamed.csv").created_count, 1)

    def test_overlapping_statement_possible_needs_its_own_consent(self) -> None:
        self.commit(statement("10/02/2026;Affitto;-800,00", "21/11/2026;Stipendio;1500,00"), [choice(2), choice(3)],
                    file_name="jan-nov.csv")
        later = statement("21/11/2026;Stipendio;1500,00", "21/11/2026;Bonus;200,00")
        preview = self.preview(later, file_name="feb-nov.csv")
        self.assertEqual([r.classification for r in preview.rows], [POSSIBLE, NEW])
        self.assertCommitRefused("import.confirmation_required", later, [choice(2), choice(3)], preview=preview,
                                 file_name="feb-nov.csv")
        result = self.commit(later, [choice(2, possible=True), choice(3)], preview=preview, file_name="feb-nov.csv")
        self.assertEqual(result.created_count, 2)  # an authentic movement is never deduplicated without the user

    def test_two_coffees_one_possible_and_one_plain_new(self) -> None:
        self.manual(self.checking, -150, date="2026-11-21", description="Caffè")
        data = statement("21/11/2026;Caffè;-1,50", "21/11/2026;Caffè;-1,50")
        preview = self.preview(data)
        self.assertEqual([(r.classification, r.matching_contended) for r in preview.rows],
                         [(POSSIBLE, False), (NEW, False)])
        self.assertCommitRefused("data.invalid", data, [choice(3, possible=True)], "rows[0].confirm_possible",
                                 preview=preview)
        self.assertEqual(self.commit(data, [choice(3)], preview=preview).created_count, 1)

    def test_contended_rows_need_only_their_own_consent_in_both_orders(self) -> None:
        for day, order in (("21", ("Pranzo", "Cena")), ("25", ("Cena", "Pranzo"))):  # separate days: no overlap
            with self.subTest(order=order):
                m = self.imported(self.batch(statement(secrets.token_hex(4))), self.checking, -1000,
                                  date=f"2026-11-{day}", row=2, description="Pranzo")
                self.edit(m, description="Cena")
                data = statement(*[f"{day}/11/2026;{text};-10,00" for text in order])
                preview = self.preview(data)
                self.assertEqual([(r.classification, r.matching_contended) for r in preview.rows],
                                 [(POSSIBLE, False), (NEW, True)])
                for choices, code, field in (
                        ([choice(3)], "import.confirmation_required", None),
                        ([choice(3, possible=True)], "data.invalid", "rows[0].confirm_possible"),
                        ([choice(2, possible=True, contended=True)], "data.invalid", "rows[0].confirm_contended"),
                        ([choice(2, contended=True), choice(3)], "import.confirmation_required", None)):
                    self.assertCommitRefused(code, data, choices, field, preview=preview)
                result = self.commit(data, [choice(3, contended=True)], preview=preview)
                self.assertEqual([m["source_row"] for m in self.batch_movements(result.batch_id)], [3])

    def test_a_consent_for_a_plain_new_row_is_refused(self) -> None:
        data = statement("21/11/2026;Caffè;-1,50")
        self.assertCommitRefused("data.invalid", data, [choice(2, contended=True)], "rows[0].confirm_contended")
        self.assertCommitRefused("data.invalid", data, [choice(2, possible=True)], "rows[0].confirm_possible")


class PreviewBinding(CommitTestCase):
    def test_stale_revision_and_other_file_product_or_sheet_conflict(self) -> None:
        data = statement("21/11/2026;Caffè;-1,50")
        preview = self.preview(data)
        self.assertCommitRefused("data.conflict", statement("21/11/2026;Caffè;-1,51"), [choice(2)], preview=preview)
        statements: list[str] = []  # other bytes are refused before any statement, not only inside the transaction
        with self.assertRaises(StorageError):
            commit_import_movements(RecordingAllStatements(self.db, statements), preview, data + b"x",
                                    file_name="statement.csv", model=model(), product_id=self.checking,
                                    sheet_name=None, rows=[choice(2)], confirm_missing_currency=True)
        self.assertEqual(statements, [])
        self.assertCommitRefused("data.conflict", data, [choice(2)], preview=preview, file_name="other.csv")
        self.assertCommitRefused("data.conflict", data, [choice(2)], preview=preview, product_id=self.wallet)
        self.assertCommitRefused("data.conflict", data, [choice(2)], preview=preview, sheet_name="Sheet1")
        self.manual(self.wallet, -100, date="2026-11-21", description="Elsewhere")  # any write after the preview
        self.assertCommitRefused("data.conflict", data, [choice(2)], preview=preview)

    def test_another_reading_of_the_same_bytes_conflicts(self) -> None:
        data = csv_file("Data;Descrizione;Altro;Importo", "21/11/2026;Caffè;Bar centrale;-1,50")
        preview = self.preview(data)
        self.assertCommitRefused("data.conflict", data, [choice(2)], preview=preview,
                                 model_=model(description_headers=["Altro"]))

    def test_an_altered_preview_object_is_not_trusted(self) -> None:
        self.manual(self.checking, -150, date="2026-11-21", description="Caffè")
        data = statement("21/11/2026;Caffè;-1,50")
        preview = self.preview(data)
        self.assertEqual(preview.rows[0].classification, POSSIBLE)
        as_new = dataclasses.replace(preview, rows=(dataclasses.replace(
            preview.rows[0], classification=NEW, transaction_id=None, matched_by=None, selected=True,
            needs_confirmation=False),))
        self.assertCommitRefused("data.conflict", data, [choice(2)], preview=as_new)  # consent skipped: refused
        candidate = dataclasses.replace(preview.application.candidates[0], amount_minor=15)
        cheaper = dataclasses.replace(preview, application=dataclasses.replace(preview.application,
                                                                                candidates=(candidate,)))
        self.assertCommitRefused("data.conflict", data, [choice(2, possible=True)], preview=cheaper)


class CurrencyConsent(CommitTestCase):
    def test_missing_currency_column_needs_the_flag_and_the_flag_needs_a_missing_column(self) -> None:
        data = statement("21/11/2026;Tè;-1,50")  # not the "Caffè" imported below, which would make it possible
        self.assertCommitRefused("import.confirmation_required", data, [choice(2)], confirm_missing_currency=False)
        with_currency = model(currency_headers=["Divisa"])
        priced = csv_file("Data;Descrizione;Importo;Divisa", "21/11/2026;Caffè;-1,50;EUR", "21/11/2026;Pane;-2,00;")
        self.assertCommitRefused("data.invalid", priced, [choice(2)], "confirm_missing_currency", model_=with_currency)
        self.assertCommitRefused("data.invalid", priced, [choice(3)], "rows[0].source_row", model_=with_currency,
                                 confirm_missing_currency=False)  # empty currency: a row error, no flag helps
        self.commit(priced, [choice(2)], model_=with_currency, confirm_missing_currency=False)
        self.commit(data, [choice(2)])
        with self.assertRaises(StorageError) as caught:  # another currency: no preview, hence no commit
            self.preview(csv_file("Data;Descrizione;Importo;Divisa", "21/11/2026;X;-1,00;USD"), model=with_currency)
        self.assertEqual(caught.exception.code, "import.currency_mismatch")


class RecordingAllStatements(RecordingConnection):
    def executemany(self, sql: str, rows):
        self._statements.append(sql.strip())
        return self._connection.executemany(sql, rows)


class Atomicity(CommitTestCase):
    def setUp(self) -> None:
        super().setUp()
        settings.save_settings(self.db, self.revision, categories=[
            CategoryInput(id=self.food, name="Food"), CategoryInput(id=self.salary, name="Salary"),
            CategoryInput(name="Bar")])
        self.bar = self.id_of("categories", "Bar")
        self.data = statement("21/11/2026;Caffè;-1,50", "22/11/2026;Pane;-2,00", "23/11/2026;Latte;-1,00")
        self.choices = [choice(2, self.bar), choice(3), choice(4)]

    def assertFailsAndKeepsEverything(self, error_type, message: str, connection=None) -> BaseException:
        before, revision = self.snapshot(), self.revision
        with self.assertRaises(error_type) as caught:
            self.commit(self.data, self.choices, connection=connection)
        self.assertIn(message, str(caught.exception))
        if connection is None:
            self.assertEqual((self.snapshot(), self.revision), (before, revision))
            self.assertFalse(self.db.in_transaction)
        return caught.exception

    def assertNothingLeftAndRetryWorks(self, trigger: str) -> None:
        self.db.execute(f"DROP TRIGGER temp.{trigger}")
        before = self.snapshot()
        self.reopen()
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.counts(), (0, 1))  # no batch and no imported movement
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(self.commit(self.data, self.choices).created_count, 3)

    def test_one_write_transaction_and_only_its_statements(self) -> None:
        statements: list[str] = []
        self.commit(self.data, self.choices, connection=RecordingAllStatements(self.db, statements))
        verbs = [sql.split()[0].upper() for sql in statements]
        self.assertEqual([s for s in statements if s.upper().startswith(("BEGIN", "SAVEPOINT"))], ["BEGIN IMMEDIATE"])
        self.assertEqual((verbs[0], verbs[-1]), ("BEGIN", "COMMIT"))
        self.assertEqual(verbs.count("INSERT"), 2)  # the batch, then all movements in one executemany
        self.assertEqual(verbs.count("UPDATE"), 1)  # only the revision step of storage.write
        self.assertNotIn("DELETE", verbs)
        self.assertNotIn("ROLLBACK", verbs)

    def test_failure_before_the_batch(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_batch BEFORE INSERT ON main.import_batches"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure")
        self.assertNothingLeftAndRetryWorks("fail_batch")

    def test_failure_after_the_batch_at_the_first_movement(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_first BEFORE INSERT ON main.transactions"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure")
        self.assertNothingLeftAndRetryWorks("fail_first")

    def test_failure_between_the_first_and_the_second_movement(self) -> None:
        # The trigger fires only once the batch row AND the first movement exist inside the transaction.
        self.db.execute("CREATE TEMP TRIGGER fail_second BEFORE INSERT ON main.transactions"
                        " WHEN EXISTS (SELECT 1 FROM main.import_batches WHERE id = NEW.import_batch_id)"
                        " AND EXISTS (SELECT 1 FROM main.transactions WHERE import_batch_id = NEW.import_batch_id)"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure")
        self.assertNothingLeftAndRetryWorks("fail_second")

    def test_failure_at_the_revision_step(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_revision BEFORE UPDATE OF data_revision ON main.meta"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure")
        self.assertNothingLeftAndRetryWorks("fail_revision")

    def test_foreign_key_failure_after_the_checks(self) -> None:
        # The chosen category disappears after the checks and before the movements: their FK fails.
        self.db.execute(f"CREATE TEMP TRIGGER drop_category AFTER INSERT ON main.import_batches"
                        f" BEGIN DELETE FROM main.categories WHERE id = '{self.bar}'; END")
        self.assertFailsAndKeepsEverything(sqlcipher3.IntegrityError, "FOREIGN KEY constraint failed")
        self.assertNothingLeftAndRetryWorks("drop_category")

    def test_deferred_foreign_key_failing_at_commit(self) -> None:
        # Inject after I1 to retain the deferred-COMMIT failure and all rollback checks.
        install_deferred_fk_failure(self.db, 'orphan')
        error = self.assertFailsAndKeepsEverything(sqlcipher3.IntegrityError, "FOREIGN KEY constraint failed")
        self.assertNotIsInstance(error, StorageError)
        self.assertNothingLeftAndRetryWorks("orphan")

    def test_a_failed_rollback_closes_the_connection_and_leaves_nothing(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_second BEFORE INSERT ON main.transactions"
                        " WHEN EXISTS (SELECT 1 FROM main.transactions WHERE import_batch_id = NEW.import_batch_id)"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        before = self.snapshot()
        broken = RollbackFails(self.db)
        error = self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure", connection=broken)
        self.assertIn("ROLLBACK failed; the connection was closed.", error.__notes__)
        self.assertTrue(broken.rollback_attempted)
        with self.assertRaises(sqlcipher3.ProgrammingError):
            self.db.execute("SELECT 1")
        self.db = self.open()  # closing the open transaction rolled it back; the TEMP trigger went with it
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.counts(), (0, 1))

    def test_the_encrypted_file_is_unchanged_after_a_failure(self) -> None:
        path = self.data_dir / "profiles" / f"{self.profile.id}.db"
        self.db.close()
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        self.db = self.open()
        self.db.execute("CREATE TEMP TRIGGER fail_revision BEFORE UPDATE OF data_revision ON main.meta"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure")
        self.db.close()
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)
        self.db = self.open()


# A real crash: a child process dies inside the commit transaction, after the INSERTs and before COMMIT.

CRASH_ROWS = 3000  # with a tiny page cache, enough rows to make SQLite write pages to the file before COMMIT


def crash_statement() -> bytes:
    return statement(*[f"{1 + n % 28:02d}/11/2026;Riga {n};-{1 + n % 90},00" for n in range(CRASH_ROWS)])


def child_main(role: str, data_dir: str, profile_id: str) -> None:
    password = sys.stdin.readline().rstrip("\n")
    lock = profiles.acquire_instance_lock(Path(data_dir))
    connection = profiles.open_profile(lock, profile_id, password)
    product_id = connection.execute("SELECT id FROM products WHERE name = 'Checking'").fetchone()[0]
    data = crash_statement()
    preview = preview_import_duplicates(connection, data, file_name="big.csv", model=model(), product_id=product_id)
    rows = [choice(r.source_row) for r in preview.rows]
    if role == "import-link-crash":  # link: row 2 (-1.00) also linked to the only movement of Wallet (+1.00)
        other_id = connection.execute("SELECT t.id FROM transactions AS t JOIN products AS p ON p.id = t.product_id"
                                      " WHERE p.name = 'Wallet'").fetchone()[0]
        rows[0] = ImportRowChoice(source_row=2, category_id=None, confirm_possible=False, confirm_contended=False,
                                  link_transaction_id=other_id)
    if role == "import-plan-crash":  # plan match: row 2 (-1.00, 2026-11-01) also matched to the only planned item
        planned_id = connection.execute("SELECT id FROM planned").fetchone()[0]
        rows[0] = ImportRowChoice(source_row=2, category_id=None, confirm_possible=False, confirm_contended=False,
                                  match_planned_id=planned_id)
    connection.execute("PRAGMA cache_size = 8")

    def crash(_connection):  # called by storage.write after the operation, before the revision step and COMMIT
        print("CRASHING", flush=True)
        os._exit(0)  # no COMMIT, no ROLLBACK, no close: like a power cut for this process

    with mock.patch.object(storage, "_find_invariant_violation", crash):
        commit_import_movements(connection, preview, data, file_name="big.csv", model=model(), product_id=product_id,
                                sheet_name=None, rows=rows, confirm_missing_currency=True)
    print("NOT CRASHED", flush=True)


class RealCrash(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="pecunia-import-crash-test-"))
        self.addCleanup(shutil.rmtree, self.root)
        self.data_dir = self.root / "data"
        self.password = secrets.token_urlsafe(12) + "'ü"
        with profiles.acquire_instance_lock(self.data_dir) as lock:
            self.profile = profiles.create_profile(lock, "Alba", self.password, "EUR")
            connection = profiles.open_profile(lock, self.profile.id, self.password)
            try:
                settings.save_settings(connection, storage.read_revision(connection), product_layout=ProductLayout(
                    groups=[], ungrouped_position=0, ungrouped_products=[ProductInput(name="Checking", type="checking")]))
            finally:
                connection.close()
        self.database = self.data_dir / "profiles" / f"{self.profile.id}.db"
        self.journal = Path(f"{self.database}-journal")

    def test_a_crash_inside_the_commit_leaves_no_batch_and_no_movement(self) -> None:
        child = subprocess.Popen([sys.executable, "-B", "-E", "-s", "-m", "tests.test_import_commit", "child",
                                  "import-crash", str(self.data_dir), self.profile.id],
                                 cwd=NEW_DIR, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        child.stdin.write(self.password + "\n")
        child.stdin.flush()
        self.assertEqual(child.stdout.readline().strip(), "CRASHING")
        finish(child)
        self.assertTrue(self.journal.exists(), "a real crash inside the transaction leaves a journal")
        self.assertEqual(self.journal.read_bytes()[:8], JOURNAL_MAGIC)
        with profiles.acquire_instance_lock(self.data_dir) as lock:
            # SQLite recovers the hot journal while opening
            connection = profiles.open_profile(lock, self.profile.id, self.password)
            try:
                self.assertEqual(storage.read_revision(connection), 1)
                self.assertEqual(connection.execute("SELECT count(*) FROM import_batches").fetchone()[0], 0)
                self.assertEqual(connection.execute("SELECT count(*) FROM transactions").fetchone()[0], 0)
                self.assertEqual(connection.execute("PRAGMA quick_check").fetchall(), [("ok",)])
                self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
                product_id = connection.execute("SELECT id FROM products").fetchone()[0]
                data = crash_statement()
                preview = preview_import_duplicates(connection, data, file_name="big.csv", model=model(),
                                                    product_id=product_id)
                result = commit_import_movements(connection, preview, data, file_name="big.csv", model=model(),
                                                 product_id=product_id, sheet_name=None,
                                                 rows=[choice(r.source_row) for r in preview.rows],
                                                 confirm_missing_currency=True)
                self.assertEqual((result.created_count, result.revision), (CRASH_ROWS, 2))
            finally:
                connection.close()
        self.assertFalse(self.journal.exists())


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "child":
        child_main(*sys.argv[2:])
    else:
        unittest.main()
