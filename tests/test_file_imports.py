"""Real imports through one bounded in-memory workspace owned by the session."""

from __future__ import annotations

import copy
import dataclasses
import hashlib
import json
import unittest
from datetime import date
from unittest.mock import patch

import sqlcipher3

from pecunia import file_imports, import_commit, ledger, settings, storage
from pecunia.file_imports import ImportWorkspace, export_models, import_models, model_from_object, validate_models
from pecunia.import_commit import ImportRowChoice
from pecunia.import_preview import EXISTING, NEW, POSSIBLE
from pecunia.storage import StorageError
from tests.test_import_inspect import workbook_bytes
from tests.test_import_mapping import NEGATIVE_EXPENSES, SEPARATE_COLUMNS, csv_file
from tests.test_import_preview import PreviewTestCase, model, statement
from tests.test_session import snapshot


def selected(row: int, *, possible: bool = False) -> ImportRowChoice:
    return ImportRowChoice(source_row=row, category_id=None, confirm_possible=possible,
                           confirm_contended=False)


class WorkspaceTests(PreviewTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.workspace = ImportWorkspace()
        self.data = statement("21/11/2026;First synthetic row;-1,50", "22/11/2026;Second row;2,01")
        self.file_id = self.workspace.upload(self.data, "statement.csv")

    def refused(self, code: str, function, *args, **kwargs) -> StorageError:
        before = snapshot(self.db)
        with self.assertRaises(StorageError) as caught:
            function(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(snapshot(self.db), before)
        self.assertFalse(self.db.in_transaction)
        return caught.exception

    def make_preview(self, model_=None):
        return self.workspace.preview(self.db, self.file_id, model_ or model(), self.checking)

    def confirm(self, preview_id, *, rows=None, revision=None, currency=True):
        return self.workspace.commit(self.db, preview_id, self.revision if revision is None else revision,
                                     rows if rows is not None else [selected(2)], currency)

    def test_upload_inspection_and_invalid_replacement_keep_exact_bytes_and_authority(self) -> None:
        self.assertRegex(self.file_id, r"\A[0-9a-f]{64}\Z")
        inspected = self.workspace.inspect(self.file_id, delimiter=";")
        self.assertEqual(inspected.sha256, hashlib.sha256(self.data).hexdigest())
        preview_id, _ = self.make_preview()
        # A malformed row beyond the inspection sample must still reject the file.
        hostile = statement(*["21/11/2026;Valid;-1" for _ in range(11)], "x" * 1001)
        self.refused("import.limits", self.workspace.upload, hostile, "bad.csv")
        # A refused replacement leaves the current preview valid, but rereading
        # that current file deliberately revokes its previous consent.
        self.assertEqual(self.confirm(preview_id).created_count, 1)
        self.file_id = self.workspace.upload(self.data, "statement.csv")
        preview_id, _ = self.make_preview()
        self.assertEqual(self.workspace.inspect(self.file_id, ";").sha256, inspected.sha256)
        self.refused("data.conflict", self.confirm, preview_id)

    def test_reinspection_revokes_preview_on_success_and_failure_but_not_for_wrong_file(self):
        for arguments in ({"header_row": 1}, {"header_row": 19}, {"header_row": 0}, {"delimiter": "invalid"}):
            with self.subTest(arguments=arguments):
                identifier, _ = self.make_preview()
                before = snapshot(self.db)
                try:
                    self.workspace.inspect(self.file_id, **arguments)
                except StorageError:
                    pass  # The refusal itself must still revoke this file's old preview.
                self.assertEqual(snapshot(self.db), before)
                self.refused("data.conflict", self.confirm, identifier)
        identifier, _ = self.make_preview()
        self.refused("data.conflict", self.workspace.inspect, "0" * 64, header_row=19)
        self.assertEqual(self.confirm(identifier).created_count, 1)

    def test_native_ambiguous_delimiter_is_an_accepted_upload(self) -> None:
        file_id = self.workspace.upload(b"A;B,C\nD;E,F\n", "ambiguous.csv")
        inspected = self.workspace.inspect(file_id)
        self.assertIsNone(inspected.delimiter)
        self.assertEqual(inspected.tables, ())
        self.assertIn(";", inspected.delimiter_candidates)
        self.assertEqual(len(self.workspace.inspect(file_id, ";").tables), 1)

    def test_valid_replacement_invalidates_old_file_and_preview(self) -> None:
        preview_id, _ = self.make_preview()
        replacement = self.workspace.upload(statement("23/11/2026;Replacement;3"), "replacement.csv")
        self.assertNotEqual(replacement, self.file_id)
        self.refused("data.conflict", self.workspace.inspect, self.file_id)
        self.refused("data.conflict", self.confirm, preview_id)
        self.assertEqual(self.workspace.inspect(replacement, ";").file_name, "replacement.csv")

    def test_preview_owns_model_and_real_commit_consumes_everything(self) -> None:
        wanted = model()
        before = self.revision
        preview_id, preview = self.make_preview(wanted)
        self.assertRegex(preview_id, r"\A[0-9a-f]{64}\Z")
        self.assertEqual(preview.revision, before)
        wanted.columns["amount"] = "Changed after preview"
        wanted.description_headers[:] = ["Changed after preview"]
        result = self.confirm(preview_id, rows=[selected(3), selected(2)])
        self.assertEqual((result.created_count, result.revision), (2, before + 1))
        self.assertEqual(self.db.execute(
            "SELECT source_row,amount_minor FROM transactions WHERE import_batch_id=? ORDER BY source_row",
            (result.batch_id,)).fetchall(), [(2, -150), (3, 201)])
        self.assertEqual(self.db.execute("SELECT file_sha256,created_count FROM import_batches WHERE id=?",
                                        (result.batch_id,)).fetchone(), (hashlib.sha256(self.data).hexdigest(), 2))
        self.refused("data.conflict", self.confirm, preview_id)
        self.refused("data.conflict", self.workspace.inspect, self.file_id)

    def test_currency_and_row_choices_are_explicit_and_certain_refusals_can_be_corrected(self) -> None:
        preview_id, _ = self.make_preview()
        self.refused("import.confirmation_required", self.confirm, preview_id, currency=False)
        self.refused("data.invalid", self.confirm, preview_id, rows=[selected(2), selected(2)])
        self.assertEqual(self.confirm(preview_id).created_count, 1)

    def test_possible_duplicate_requires_its_own_native_consent(self) -> None:
        ledger.save_movement(self.db, self.revision, product_id=self.checking, kind="expense", amount_minor=150,
                             date="2026-11-21", description="First synthetic row")
        preview_id, preview = self.make_preview()
        self.assertEqual(preview.rows[0].classification, "possible")
        self.refused("import.confirmation_required", self.confirm, preview_id)
        self.assertEqual(self.confirm(preview_id, rows=[selected(2, possible=True)]).created_count, 1)

    def test_client_revision_mismatch_invalidates_preview_but_keeps_original_file(self) -> None:
        preview_id, _ = self.make_preview()
        revision = self.revision
        self.refused("data.invalid", self.confirm, preview_id, revision=True)
        self.refused("data.conflict", self.confirm, preview_id, revision=revision + 1)
        self.refused("data.conflict", self.confirm, preview_id, revision=revision)
        new_id, _ = self.make_preview()
        self.assertEqual(self.confirm(new_id).created_count, 1)

    def test_database_revision_change_rejects_native_commit_and_invalidates_preview(self) -> None:
        preview_id, preview = self.make_preview()
        ledger.save_movement(self.db, self.revision, product_id=self.wallet, kind="income", amount_minor=1,
                             date="2026-11-21", description="Concurrent synthetic change")
        self.refused("data.conflict", self.confirm, preview_id, revision=preview.revision)
        self.refused("data.conflict", self.confirm, preview_id, revision=preview.revision)
        self.assertEqual(self.workspace.inspect(self.file_id, ";").sha256, preview.application.sha256)

    def test_model_test_returns_first_five_distinct_interpreted_source_rows_without_authority(self) -> None:
        data = statement("invalid;Bad date;bad amount", "", *[
            f"21/11/2026;Synthetic row {index};{index}" for index in range(1, 8)])
        file_id = self.workspace.upload(data, "test.csv")
        before = snapshot(self.db)
        result = self.workspace.test(self.db, file_id, model())
        self.assertEqual({row.source_row for row in result.candidates}, {4, 5, 6, 7})
        self.assertEqual({issue.source_row for issue in result.row_issues}, {2})
        self.assertGreater(len(result.row_issues), 1)
        self.assertEqual(result.empty_row_count, 1)
        self.assertEqual(snapshot(self.db), before)
        self.refused("data.conflict", self.workspace.commit, self.db, file_id, self.revision, [selected(4)], True)

    def test_xlsx_native_dates_exact_amounts_sheet_and_source_rows_survive(self) -> None:
        data = workbook_bytes({"Other": [["unused"]], "Bank": [
            ["Title"], ["Data", "Descrizione", "Importo", "Divisa"],
            [date(2026, 11, 21), "Native synthetic amount", 1.23, "EUR"]]})
        file_id = self.workspace.upload(data, "bank.xlsx")
        wanted = model(currency_headers=["Divisa"])
        preview_id, preview = self.workspace.preview(self.db, file_id, wanted, self.checking, "Bank")
        self.assertEqual((preview.application.sheet_name, preview.rows[0].source_row,
                          preview.rows[0].candidate.amount_minor), ("Bank", 3, 123))
        self.refused("data.invalid", self.confirm, preview_id, rows=[selected(3)], currency=True)
        self.assertEqual(self.confirm(preview_id, rows=[selected(3)], currency=False).created_count, 1)

    def test_month_name_dates_flow_from_model_test_to_preview_and_commit(self) -> None:
        # A saved "auto" model keeps its stored definition; the same backend rules serve test, preview and commit.
        settings.save_settings(self.db, self.revision, import_models=[model(date_format="auto")])
        definition_before = self.db.execute("SELECT definition FROM import_models").fetchone()[0]
        saved = settings.read_settings(self.db).import_models[0]
        data = statement("12 dicembre 2026;Italian synthetic row;-1,50", "December 13th, 2026;English row;2,01",
                         "14 Dec. 2026;Abbreviated row;-3", "31 aprile 2026;Impossible day;-4",
                         "15/12/2026;Numeric row;-5")
        file_id = self.workspace.upload(data, "named.csv")
        # "auto" refuses the invalid month-name date as it refuses any malformed text: nothing is written.
        self.refused("data.invalid", self.workspace.test, self.db, file_id, saved)
        self.refused("data.invalid", self.workspace.preview, self.db, file_id, saved, self.checking)
        explicit = model(date_format="dmy")
        tested = self.workspace.test(self.db, file_id, explicit)
        preview_id, preview = self.workspace.preview(self.db, file_id, explicit, self.checking)
        expected = [(2, "2026-12-12", "expense", 150), (3, "2026-12-13", "income", 201),
                    (4, "2026-12-14", "expense", 300), (6, "2026-12-15", "expense", 500)]
        for result in (tested, preview.application):
            self.assertEqual([(c.source_row, c.date, c.kind, c.amount_minor) for c in result.candidates], expected)
            self.assertEqual([(i.source_row, i.field, i.problem) for i in result.row_issues],
                             [(5, "date", "date.invalid")])
        self.assertEqual([(row.source_row, row.classification) for row in preview.rows],
                         [(2, NEW), (3, NEW), (4, NEW), (6, NEW)])
        self.refused("data.invalid", self.confirm, preview_id, rows=[selected(5)])  # an invalid row is no candidate
        preview_id, preview = self.workspace.preview(self.db, file_id, explicit, self.checking)
        result = self.confirm(preview_id, rows=[selected(2), selected(3), selected(4), selected(6)],
                              revision=preview.revision)
        self.assertEqual(result.created_count, 4)
        self.assertEqual(self.db.execute(
            "SELECT source_row,date,amount_minor,product_id FROM transactions WHERE import_batch_id=?"
            " ORDER BY source_row", (result.batch_id,)).fetchall(),
            [(2, "2026-12-12", -150, self.checking), (3, "2026-12-13", 201, self.checking),
             (4, "2026-12-14", -300, self.checking), (6, "2026-12-15", -500, self.checking)])
        self.assertEqual(self.db.execute("SELECT file_name,file_sha256,created_count FROM import_batches WHERE id=?",
                                         (result.batch_id,)).fetchone(),
                         ("named.csv", hashlib.sha256(data).hexdigest(), 4))
        # The same file again: already imported. A numeric file with the same day: a possible duplicate, because the
        # day is the same ISO date whatever the language of the month.
        file_id = self.workspace.upload(data, "named.csv")
        _, again = self.workspace.preview(self.db, file_id, explicit, self.checking)
        self.assertEqual({row.classification for row in again.rows}, {EXISTING})
        numeric = self.workspace.upload(statement("12/12/2026;Italian synthetic row;-1,50"), "numeric.csv")
        _, numeric_preview = self.workspace.preview(self.db, numeric, explicit, self.checking)
        self.assertEqual([row.classification for row in numeric_preview.rows], [POSSIBLE])
        # An unresolved numeric ambiguity next to valid month-name dates still refuses "auto" without writing.
        ambiguous = self.workspace.upload(statement("12 dicembre 2026;A;-1", "01/11/2026;B;-1", "02/03/2026;C;-1"),
                                          "ambiguous.csv")
        self.refused("data.invalid", self.workspace.preview, self.db, ambiguous, saved, self.checking)
        valid_auto = self.workspace.upload(statement("12 dicembre 2026;A;-1", "December 1st, 2026;B;-1"), "auto.csv")
        self.assertEqual([c.date for c in self.workspace.test(self.db, valid_auto, saved).candidates],
                         ["2026-12-12", "2026-12-01"])
        self.assertEqual(self.db.execute("SELECT definition FROM import_models").fetchone()[0], definition_before)
        self.assertEqual(settings.read_settings(self.db).import_models, (saved,))

    def test_separate_negative_expenses_flow_through_the_current_import_without_being_saved(self) -> None:
        settings.save_settings(self.db, self.revision, import_models=[model()])
        definition_before = self.db.execute("SELECT definition FROM import_models").fetchone()[0]
        saved = settings.read_settings(self.db).import_models[0]
        data = csv_file("Data;Descrizione;Entrate;Uscite", "12 dicembre 2026;Salary;100,00;",
                        "13/12/2026;Shop;0;-50,00", "14/12/2026;Wrong sign;;50,00", "15/12/2026;Both;1,00;-1,00")
        separate = model(name="Current import", columns=SEPARATE_COLUMNS, amount_mode=NEGATIVE_EXPENSES,
                         decimal="comma")
        file_id = self.workspace.upload(data, "separate.csv")
        tested = self.workspace.test(self.db, file_id, separate)
        preview_id, preview = self.workspace.preview(self.db, file_id, separate, self.checking)
        for result in (tested, preview.application):
            self.assertEqual([(c.source_row, c.date, c.kind, c.amount_minor) for c in result.candidates],
                             [(2, "2026-12-12", "income", 10000), (3, "2026-12-13", "expense", 5000)])
            self.assertEqual([(i.source_row, i.field, i.problem) for i in result.row_issues],
                             [(4, "expense", "amount.expense_not_negative"),
                              (5, "amount", "amount.both_split_columns")])
        self.assertEqual([(row.source_row, row.classification) for row in preview.rows], [(2, NEW), (3, NEW)])
        self.refused("data.invalid", self.confirm, preview_id, rows=[selected(4)])  # a refused row is no candidate
        # Another mode for the same file is a new preview: the earlier one can no longer be committed.
        stale_id, _ = self.workspace.preview(self.db, file_id, separate, self.checking)
        _, split_preview = self.workspace.preview(self.db, file_id, dataclasses.replace(separate, amount_mode="split"),
                                                  self.checking)
        self.assertEqual([(i.source_row, i.field, i.problem) for i in split_preview.application.row_issues],
                         [(3, "expense", "amount.negative_in_split"), (5, "expense", "amount.negative_in_split")])
        self.refused("data.conflict", self.confirm, stale_id, rows=[selected(2), selected(3)])
        preview_id, preview = self.workspace.preview(self.db, file_id, separate, self.checking)
        self.refused("data.conflict", self.confirm, preview_id, rows=[selected(2)], revision=preview.revision - 1)
        self.refused("data.invalid", self.workspace.preview, self.db, file_id, separate, "f" * 32)
        preview_id, preview = self.workspace.preview(self.db, file_id, separate, self.checking)
        result = self.confirm(preview_id, rows=[selected(2), selected(3)], revision=preview.revision)
        self.assertEqual(result.created_count, 2)
        self.assertEqual(self.db.execute(
            "SELECT source_row,date,amount_minor,product_id FROM transactions WHERE import_batch_id=?"
            " ORDER BY source_row", (result.batch_id,)).fetchall(),
            [(2, "2026-12-12", 10000, self.checking), (3, "2026-12-13", -5000, self.checking)])
        self.assertEqual(self.db.execute("SELECT file_name,file_sha256,created_count FROM import_batches WHERE id=?",
                                         (result.batch_id,)).fetchone(),
                         ("separate.csv", hashlib.sha256(data).hexdigest(), 2))
        # The same file again is already imported; the same expense from a signed file is a possible duplicate.
        again = self.workspace.upload(data, "separate.csv")
        _, repeated = self.workspace.preview(self.db, again, separate, self.checking)
        self.assertEqual([(row.source_row, row.classification) for row in repeated.rows],
                         [(2, EXISTING), (3, EXISTING)])
        signed = self.workspace.upload(statement("13/12/2026;Shop;-50,00"), "signed.csv")
        _, signed_preview = self.workspace.preview(self.db, signed, model(), self.checking)
        self.assertEqual([row.classification for row in signed_preview.rows], [POSSIBLE])
        # Nothing of the current-import mode reached the stored models, and it cannot be saved.
        self.assertEqual(self.db.execute("SELECT definition FROM import_models").fetchone()[0], definition_before)
        self.assertEqual(settings.read_settings(self.db).import_models, (saved,))
        error = self.refused("data.invalid", settings.save_settings, self.db, self.revision,
                             import_models=[saved, dataclasses.replace(separate, name="Separate")])
        self.assertIn("'import_models[1].amount_mode'", str(error))

    def test_clear_invalidates_both_file_and_preview(self) -> None:
        preview_id, _ = self.make_preview()
        self.workspace.clear()
        self.workspace.clear()
        self.refused("data.conflict", self.workspace.inspect, self.file_id)
        self.refused("data.conflict", self.confirm, preview_id)

    def test_injected_native_write_failure_rolls_back_and_consumes_ambiguous_authority(self) -> None:
        preview_id, _ = self.make_preview()
        before = snapshot(self.db)
        self.db.execute("CREATE TEMP TRIGGER reject_import BEFORE INSERT ON main.transactions "
                        "WHEN NEW.source_row=3 BEGIN SELECT RAISE(ABORT,'synthetic failure'); END")
        with self.assertRaises(sqlcipher3.IntegrityError):
            self.confirm(preview_id, rows=[selected(2), selected(3)])
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(snapshot(self.db), before)
        self.assertEqual(self.db.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
        self.refused("data.conflict", self.workspace.inspect, self.file_id)
        self.refused("data.conflict", self.confirm, preview_id)

    def test_uncertain_error_after_native_commit_cannot_replay_the_import(self) -> None:
        preview_id, _ = self.make_preview()
        original = import_commit.commit_import_movements
        before = self.revision

        def committed_then_failed(*args, **kwargs):
            original(*args, **kwargs)
            raise StorageError("internal", "Synthetic result loss")

        with patch.object(import_commit, "commit_import_movements", side_effect=committed_then_failed):
            with self.assertRaises(StorageError) as caught:
                self.confirm(preview_id)
        self.assertEqual(caught.exception.code, "internal")
        self.assertEqual(self.revision, before + 1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM import_batches").fetchone(), (1,))
        self.refused("data.conflict", self.confirm, preview_id)
        self.refused("data.conflict", self.workspace.inspect, self.file_id)


class ModelExchangeTests(unittest.TestCase):
    def object(self, **changes):
        value = dataclasses.asdict(model())
        value.update(changes)
        return value

    def document(self, templates=None, **changes):
        template = self.object()
        del template["id"]
        value = {"format": file_imports.MODEL_FORMAT, "format_version": 1,
                 "templates": [template] if templates is None else templates}
        value.update(changes)
        return json.dumps(value, ensure_ascii=False).encode("utf-8")

    def assertInvalid(self, action, *args, **kwargs):
        with self.assertRaises(StorageError) as caught:
            action(*args, **kwargs)
        self.assertEqual(caught.exception.code, "data.invalid")
        return caught.exception

    def test_native_validation_normalizes_only_names_and_detaches_mutable_input(self) -> None:
        wanted = model(name="  Cafe\u0301  ", columns={"date": " Data", "amount": " Amount "},
                       description_headers=["Cafe\u0301 "], sheet_names=[" Sheet "], product_type="checking")
        checked, = validate_models([wanted])
        self.assertEqual(checked.name, "Caf\u00e9")
        self.assertEqual(checked.columns, wanted.columns)
        self.assertEqual(checked.description_headers, ["Cafe\u0301 "])
        wanted.columns.clear()
        self.assertEqual(checked.columns["date"], " Data")
        self.assertInvalid(validate_models, [])
        self.assertInvalid(validate_models, [model(name="Same"), model(name=" same ")])
        self.assertEqual(len(validate_models([model(name=f"Model {index}") for index in range(200)])), 200)
        self.assertInvalid(validate_models, [model(name=f"Model {index}") for index in range(201)])

    def test_portable_round_trip_has_envelope_version_and_no_profile_id_or_model_version(self) -> None:
        wanted = model(id="a" * 32, name="\u03a9 synthetic", product_type="wallet",
                       description_headers=["Description \U0001f600"])
        raw = export_models([wanted])
        envelope = json.loads(raw)
        self.assertEqual(set(envelope), {"format", "format_version", "templates"})
        self.assertEqual(envelope["format_version"], 1)
        self.assertNotIn("id", envelope["templates"][0])
        self.assertNotIn("format_version", envelope["templates"][0])
        self.assertEqual(import_models(raw), (dataclasses.replace(wanted, id=None),))
        self.assertEqual(export_models(import_models(raw)), raw)
        self.assertTrue(raw.endswith(b"\n"))

    def test_object_decoder_has_closed_fields_and_exact_native_types(self) -> None:
        self.assertEqual(model_from_object(self.object()), model())
        bad = [None, [], {**self.object(), "extra": 1}, self.object(header_row=True),
               self.object(description_headers="Description"), self.object(columns={"date": True}),
               self.object(name=12), self.object(product_type=[]), self.object(delimiter="|"),
               self.object(currency_headers=["\ud800"]), self.object(description_headers=[])]
        missing = self.object()
        del missing["date_format"]
        bad.append(missing)
        for value in bad:
            with self.subTest(value=repr(value)):
                self.assertInvalid(model_from_object, value)

    def test_strict_json_envelope_refuses_duplicates_nonfinite_bad_utf8_and_versions(self) -> None:
        duplicate_nested = self.document().replace(b'"date": "Data"', b'"date":"Data","date":"Other"')
        bad = [b"", b"\xff", b"\xef\xbb\xbf" + self.document(), b"[]", b"null", b"{",
               b'{"format":"pecunia-import-templates","format":"other","format_version":1,"templates":[]}',
               duplicate_nested, self.document(format_version=True), self.document(format_version=2),
               self.document(extra=1), self.document(templates=[]), self.document(templates={}),
               self.document(templates=[self.object(name=f"Model {index}") for index in range(201)]),
               self.document().replace(b'"header_row": null', b'"header_row": NaN'),
               self.document().replace(b'"header_row": null', b'"header_row": Infinity')]
        for raw in bad:
            with self.subTest(raw=raw[:100]):
                self.assertInvalid(import_models, raw)

    def test_portable_models_refuse_profile_ids_versions_unknown_keys_and_duplicate_names(self) -> None:
        portable = json.loads(self.document())["templates"][0]
        for field, value in (("id", "a" * 32), ("format_version", 1), ("unknown", 0)):
            with self.subTest(field=field):
                self.assertInvalid(import_models, self.document(templates=[{**portable, field: value}]))
        self.assertInvalid(import_models, self.document(templates=[portable, {**portable, "name": " bank "}]))

    def test_the_current_import_amount_mode_is_never_saved_validated_for_saving_or_exchanged(self) -> None:
        # Pecunia 1.0.0 refuses a stored or portable model with an amount mode it does not know, so this mode exists
        # only for the import in progress. The stored grammar stays the one 1.0.0 reads.
        self.assertEqual(settings.AMOUNT_MODES, ("signed", "split"))
        separate = self.object(columns=SEPARATE_COLUMNS, amount_mode=NEGATIVE_EXPENSES)
        current = model_from_object(separate, current_import=True)
        self.assertEqual((current.amount_mode, current.columns), (NEGATIVE_EXPENSES, SEPARATE_COLUMNS))
        refusals = [self.assertInvalid(model_from_object, separate),
                    self.assertInvalid(validate_models, [current]),
                    self.assertInvalid(export_models, [model(), current])]
        portable = {key: value for key, value in separate.items() if key != "id"}
        refusals.append(self.assertInvalid(import_models, self.document(templates=[portable])))
        for error in refusals:
            self.assertIn("amount_mode'", str(error))
            self.assertIn("current import", str(error))
        # Any other unknown mode keeps the plain refusal, also for the current import.
        for value in ("both", "SPLIT_NEGATIVE_EXPENSE", "split_negative_expenses"):
            with self.subTest(amount_mode=value):
                error = self.assertInvalid(model_from_object, self.object(amount_mode=value), current_import=True)
                self.assertNotIn("current import", str(error))
        # The legacy modes are unchanged on both paths.
        for mode, columns in (("signed", {"date": "Data", "amount": "Importo"}), ("split", SEPARATE_COLUMNS)):
            value = self.object(columns=columns, amount_mode=mode)
            self.assertEqual(model_from_object(value), model_from_object(value, current_import=True))

    def test_size_limit_is_applied_before_json_decoding(self) -> None:
        self.assertEqual(file_imports.MAX_MODEL_BYTES, 64 * 1024 * 1024)
        raw = self.document()
        with patch.object(file_imports, "MAX_MODEL_BYTES", len(raw) - 1):
            with patch.object(file_imports.json, "loads", side_effect=AssertionError("JSON must not be parsed")):
                self.assertInvalid(import_models, raw)


if __name__ == "__main__":
    unittest.main()
