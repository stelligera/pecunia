"""Tests of the transfer and plan suggestions of the import preview.

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -W error::ResourceWarning -m unittest tests.test_import_suggestions -v

Suggestions are information only: nothing is selected, applied or written. The thresholds are search criteria for
suggestions, not limits of the manual operations: transfer counterpart within 3 calendar days with the exactly
opposite amount on another product; planned item on the same product with the same sign, within 10 days and 10 % of
the planned amount. Each threshold is checked against an independent oracle written here from the raw tables.
Fixtures: real encrypted profiles of `tests/test_transfers.py` (Checking, Wallet, Card); planned items, plan matches
and import batches are written with test-only SQL through `storage.write`.
"""

from __future__ import annotations

import hashlib
import io
import random
import secrets
import time
import unittest
from datetime import date, timedelta

import openpyxl
import sqlcipher3

from pecunia.import_preview import EXISTING, NEW, POSSIBLE, preview_import_duplicates
from pecunia.settings import CategoryInput, RuleInput
from pecunia import settings
from tests.test_delete_preview import RecordingConnection
from tests.test_import_preview import OLD_TIME, PreviewTestCase, model, statement


def transfers(row) -> list[tuple]:
    """(transaction_id, product_id, date, amount, days_apart) of a row; () when the row has none."""
    return [(s.transaction_id, s.product_id, s.date, s.amount_minor, s.days_apart)
            for s in getattr(row, "transfer_suggestions", ())]


def plans(row) -> list[tuple]:
    """(planned_id, date, amount, days_apart, amount_difference, has_differences); () when the row has none."""
    return [(s.planned_id, s.date, s.amount_minor, s.days_apart, s.amount_difference_minor, s.has_differences)
            for s in getattr(row, "plan_suggestions", ())]


def days(a: str, b: str) -> int:
    return (date.fromisoformat(a) - date.fromisoformat(b)).days


class SuggestionTestCase(PreviewTestCase):
    def plan(self, product_id: str, amount: int, *, day: str, matched_to: str | None = None) -> str:
        """Test-only SQL: an Income/Expense planned item (signed `amount`), optionally matched to a movement."""
        planned_id = secrets.token_hex(16)
        statements = [("INSERT INTO planned (id, product_id, date, kind, amount_minor, description, created_at,"
                       " updated_at) VALUES (?, ?, ?, ?, ?, 'Plan', ?, ?)",
                       (planned_id, product_id, day, "income" if amount > 0 else "expense", amount, OLD_TIME, OLD_TIME))]
        if matched_to is not None:
            statements.append(("INSERT INTO plan_matches (planned_id, transaction_id, product_id, matched_at)"
                               " VALUES (?, ?, ?, ?)", (planned_id, matched_to, product_id, OLD_TIME)))
        self.fixture(statements)
        return planned_id

    def planned_transfer(self, out_product: str, in_product: str, amount: int, *, day: str) -> tuple[str, str]:
        """Test-only SQL: the two legs of a planned transfer (-amount out, +amount in)."""
        transfer_id, out_id, in_id = (secrets.token_hex(16) for _ in range(3))
        sql = ("INSERT INTO planned (id, product_id, date, kind, amount_minor, transfer_id, transfer_leg,"
               " transfer_peer_leg, transfer_peer_amount_minor, description, created_at, updated_at)"
               " VALUES (?, ?, ?, 'transfer', ?, ?, ?, ?, ?, 'Planned move', ?, ?)")
        self.fixture([(sql, (out_id, out_product, day, -amount, transfer_id, "out", "in", amount, OLD_TIME, OLD_TIME)),
                      (sql, (in_id, in_product, day, amount, transfer_id, "in", "out", -amount, OLD_TIME, OLD_TIME))])
        return out_id, in_id

    # Independent oracles, from the raw tables

    def oracle_transfers(self, product_id: str, row_date: str, row_amount: int) -> list[tuple]:
        matched = {r[0] for r in self.db.execute("SELECT transaction_id FROM plan_matches")}
        found = []
        for movement_id, other, day, kind, amount, deduction in self.db.execute(
                "SELECT id, product_id, date, kind, amount_minor, deduction_minor FROM transactions"):
            distance = days(day, row_date)
            if (other != product_id and amount == -row_amount and abs(distance) <= 3 and kind in ("income", "expense")
                    and deduction is None and movement_id not in matched):
                found.append((movement_id, other, day, amount, distance))
        return sorted(found, key=lambda s: (abs(s[4]), s[0]))

    def oracle_plans(self, product_id: str, row_date: str, row_amount: int) -> list[tuple]:
        matched = {r[0] for r in self.db.execute("SELECT planned_id FROM plan_matches")}
        found = []
        for planned_id, other, day, amount in self.db.execute("SELECT id, product_id, date, amount_minor FROM planned"):
            distance = days(day, row_date)
            difference = abs(row_amount) - abs(amount)
            if (other == product_id and (amount > 0) == (row_amount > 0) and abs(distance) <= 10
                    and 10 * abs(difference) <= abs(amount) and planned_id not in matched):
                found.append((planned_id, day, amount, distance, difference, distance != 0 or difference != 0))
        return sorted(found, key=lambda s: (abs(s[3]), abs(s[4]), s[0]))

    @staticmethod
    def signed(row) -> int:
        return row.candidate.amount_minor if row.candidate.kind == "income" else -row.candidate.amount_minor


class TransferSuggestions(SuggestionTestCase):
    def test_the_binding_examples(self) -> None:
        # Import -25.00 on Checking, 2026-11-20. Counterparts +25.00 on Wallet at +3 (yes) and +4 (no) days.
        yes = self.manual(self.wallet, 2500, date="2026-11-23", description="Received")
        self.manual(self.wallet, 2500, date="2026-11-24", description="Too late")
        result = self.preview(statement("20/11/2026;To wallet;-25,00"))
        self.assertEqual(transfers(result.rows[0]), [(yes, self.wallet, "2026-11-23", 2500, 3)])
        self.assertEqual(result.rows[0].classification, NEW)
        self.assertTrue(result.rows[0].selected)  # the row keeps its default selection; the suggestion selects nothing

    def test_window_both_signs_and_exact_amounts(self) -> None:
        on_day = {offset: self.manual(self.card, -4000, date=(date(2026, 11, 20) + timedelta(offset)).isoformat(),
                                      description=f"Card {offset}") for offset in (-4, -3, 0, 3, 4)}
        self.manual(self.card, -4001, date="2026-11-20", description="One unit more")
        self.manual(self.card, -3999, date="2026-11-20", description="One unit less")
        result = self.preview(statement("20/11/2026;From card;40,00"))  # an income: counterparts are expenses
        self.assertEqual([s[0] for s in transfers(result.rows[0])], [on_day[0], *sorted([on_day[-3], on_day[3]])])
        self.assertEqual([s[4] for s in transfers(result.rows[0])], [0, *sorted([-3, 3], key=lambda o: on_day[o])])

    def test_ineligible_counterparts(self) -> None:
        self.manual(self.checking, 2500, date="2026-11-20", description="Same product")
        self.manual(self.wallet, -2500, date="2026-11-20", description="Same sign")
        self.manual(self.wallet, 2499, date="2026-11-20", description="Other amount")
        matched = self.manual(self.wallet, 2500, date="2026-11-20", description="Resolves a plan")
        self.match_to_a_plan(matched)
        self.transfer(from_product_id=self.card, to_product_id=self.wallet, amount_minor=2500, date="2026-11-20")
        result = self.preview(statement("20/11/2026;To wallet;-25,00"))
        self.assertEqual(transfers(result.rows[0]), [])
        # Deduction: only an expense can carry one, so it is checked with an income being imported.
        deducted = self.movement(self.card, "expense", 2500, date="2026-11-20", description="Deducted",
                                 deduction_minor=100)
        plain = self.manual(self.card, -2500, date="2026-11-21", description="Plain")
        result = self.preview(statement("20/11/2026;From card;25,00"))
        ids = [s[0] for s in transfers(result.rows[0])]
        self.assertIn(plain, ids)  # (the "Same sign" -25.00 on Wallet above is a valid counterpart of this income)
        self.assertNotIn(deducted, ids)
        self.assertEqual(transfers(result.rows[0]), self.oracle_transfers(self.checking, "2026-11-20", 2500))

    def test_several_counterparts_and_one_counterpart_for_several_rows(self) -> None:
        a = self.manual(self.wallet, 2500, date="2026-11-21", description="A")
        b = self.manual(self.card, 2500, date="2026-11-19", description="B")
        result = self.preview(statement("20/11/2026;Out 1;-25,00", "20/11/2026;Out 2;-25,00"))
        expected = sorted([(a, self.wallet, "2026-11-21", 2500, 1), (b, self.card, "2026-11-19", 2500, -1)],
                          key=lambda s: s[0])
        self.assertEqual([transfers(r) for r in result.rows], [expected, expected])  # no reservation, no choice

    def test_against_the_oracle(self) -> None:
        rng = random.Random(40)
        for _ in range(60):
            product = rng.choice([self.checking, self.wallet, self.card])
            amount = rng.choice([1000, 1500, 2500]) * rng.choice([1, -1])
            self.manual(product, amount, date=f"2026-11-{rng.randint(10, 28):02d}", description="Random")
        lines = [f"{rng.randint(12, 26):02d}/11/2026;Row {n};{rng.choice(['-', ''])}{rng.choice(['10', '15', '25'])},00"
                 for n in range(25)]
        result = self.preview(statement(*lines))
        checked = 0
        for row in result.rows:
            if row.classification in (POSSIBLE, NEW):
                self.assertEqual(transfers(row), self.oracle_transfers(self.checking, row.candidate.date, self.signed(row)))
                checked += len(transfers(row))
        self.assertGreater(checked, 10)  # the fixture really exercises the suggestions


class PlanSuggestions(SuggestionTestCase):
    def test_ten_percent_with_integer_arithmetic(self) -> None:
        planned = self.plan(self.checking, -10000, day="2026-11-20")
        data = statement("20/11/2026;A;-110,00", "20/11/2026;B;-110,01", "20/11/2026;C;-90,00", "20/11/2026;D;-89,99",
                         "20/11/2026;E;-100,00")
        result = self.preview(data)
        self.assertEqual([plans(r) for r in result.rows], [
            [(planned, "2026-11-20", -10000, 0, 1000, True)], [],
            [(planned, "2026-11-20", -10000, 0, -1000, True)], [],
            [(planned, "2026-11-20", -10000, 0, 0, False)]])  # equal date and amount: no difference to accept

    def test_ten_days_window_and_one_day_difference(self) -> None:
        planned = {offset: self.plan(self.checking, 5000, day=(date(2026, 11, 20) + timedelta(offset)).isoformat())
                   for offset in (-11, -10, -1, 10, 11)}
        result = self.preview(statement("20/11/2026;Salary;50,00"))
        got = plans(result.rows[0])
        self.assertEqual([s[0] for s in got], [planned[-1], *sorted([planned[-10], planned[10]])])
        self.assertTrue(all(s[5] for s in got))  # a date difference alone needs accept_differences later

    def test_ineligible_plans_and_eligible_expired_or_transfer_legs(self) -> None:
        self.plan(self.wallet, -3000, day="2026-11-20")  # another product
        self.plan(self.checking, 3000, day="2026-11-20")  # opposite sign
        resolved_by = self.manual(self.checking, -3000, date="2026-11-01", description="Earlier payment")
        self.plan(self.checking, -3000, day="2026-11-20", matched_to=resolved_by)  # already matched
        expired = self.plan(self.checking, -3000, day="2020-01-01")  # outside the window: excluded by date only
        out_leg, in_leg = self.planned_transfer(self.checking, self.wallet, 3000, day="2026-11-18")
        result = self.preview(statement("20/11/2026;Rent;-30,00", "05/01/2020;Old;-30,00"))
        self.assertEqual(plans(result.rows[0]), [(out_leg, "2026-11-18", -3000, -2, 0, True)])
        self.assertEqual(plans(result.rows[1]), [(expired, "2020-01-01", -3000, -4, 0, True)])  # expired, not matched
        self.assertNotIn(in_leg, [s[0] for r in result.rows for s in plans(r)])  # the leg on Wallet

    def test_several_plans_and_one_plan_for_several_rows(self) -> None:
        near = self.plan(self.checking, -2000, day="2026-11-21")
        far_same = self.plan(self.checking, -2000, day="2026-11-25")
        far_other = self.plan(self.checking, -2100, day="2026-11-25")
        result = self.preview(statement("20/11/2026;Bill 1;-20,00", "20/11/2026;Bill 2;-20,00"))
        expected = [(near, "2026-11-21", -2000, 1, 0, True), (far_same, "2026-11-25", -2000, 5, 0, True),
                    (far_other, "2026-11-25", -2100, 5, -100, True)]
        self.assertEqual([plans(r) for r in result.rows], [expected, expected])

    def test_against_the_oracle(self) -> None:
        rng = random.Random(41)
        for _ in range(60):
            product = rng.choice([self.checking, self.checking, self.wallet])
            amount = rng.choice([9000, 10000, 10500, 11000, 12000]) * rng.choice([1, -1])
            self.plan(product, amount, day=f"2026-11-{rng.randint(1, 28):02d}")
        lines = [f"{rng.randint(5, 25):02d}/11/2026;Row {n};{rng.choice(['-', ''])}{rng.choice(['100', '99', '110'])},00"
                 for n in range(25)]
        result = self.preview(statement(*lines))
        checked = 0
        for row in result.rows:
            self.assertEqual(plans(row), self.oracle_plans(self.checking, row.candidate.date, self.signed(row)))
            checked += len(plans(row))
        self.assertGreater(checked, 10)


class IntegrationWithThePreview(SuggestionTestCase):
    def test_no_suggestion_on_existing_or_invalid_rows_and_preview_fields_unchanged(self) -> None:
        settings.save_settings(self.db, self.revision, categories=[
            CategoryInput(id=self.food, name="Food"), CategoryInput(id=self.salary, name="Salary")])
        settings.save_settings(self.db, self.revision, rules=[RuleInput(pattern="caff", category_id=self.food)])
        rule_id = self.db.execute("SELECT id FROM rules").fetchone()[0]
        data = statement("21/11/2026;Caffè;-1,50", "21/11/2026;Caffè;-1,50", "21/11/2026;Caffè;-1,50",
                         "31/02/2026;Errata;-1,50")
        first = self.imported(self.batch(data), self.checking, -150, date="2026-11-21", row=2, description="Caffè")
        twin = self.manual(self.checking, -150, date="2026-11-21", description="caffè")
        counterpart = self.manual(self.wallet, 150, date="2026-11-22", description="Back")
        planned = self.plan(self.checking, -150, day="2026-11-21")
        result = self.preview(data)
        self.assertEqual(self.classes(result), [(2, EXISTING, first), (3, POSSIBLE, twin), (4, NEW, None)])
        self.assertEqual([(r.selected, r.selectable, r.needs_confirmation, r.matching_contended,
                           r.suggested_category_id, r.matched_rule_id) for r in result.rows],
                         [(False, False, False, False, None, None), (False, True, True, False, self.food, rule_id),
                          (True, True, False, False, self.food, rule_id)])
        back = (counterpart, self.wallet, "2026-11-22", 150, 1)
        self.assertEqual([transfers(r) for r in result.rows], [[], [back], [back]])
        self.assertEqual([plans(r) for r in result.rows], [[], [(planned, "2026-11-21", -150, 0, 0, False)],
                                                           [(planned, "2026-11-21", -150, 0, 0, False)]])
        self.assertEqual((result.existing_count, result.possible_count, result.new_count, result.invalid_row_count),
                         (1, 1, 1, 1))
        self.assertEqual(self.row(counterpart)["kind"], "income")  # nothing linked or matched
        self.assertEqual(self.db.execute("SELECT count(*) FROM plan_matches").fetchone()[0], 0)

    def test_contended_rows_keep_their_flags(self) -> None:
        m = self.imported(self.batch(statement("old")), self.checking, -1000, date="2026-11-21", row=2,
                          description="Pranzo")
        self.edit(m, description="Cena")
        counterpart = self.manual(self.card, 1000, date="2026-11-21", description="Card")
        result = self.preview(statement("21/11/2026;Pranzo;-10,00", "21/11/2026;Cena;-10,00"))
        self.assertEqual(self.classes(result), [(2, POSSIBLE, m), (3, NEW, None)])
        self.assertEqual([(r.selected, r.needs_confirmation, r.matching_contended) for r in result.rows],
                         [(False, True, False), (False, True, True)])
        self.assertEqual([len(transfers(r)) for r in result.rows], [1, 1])
        self.assertEqual(transfers(result.rows[1])[0][0], counterpart)

    def test_xlsx_rows_get_suggestions_too(self) -> None:
        book = openpyxl.Workbook()
        book.active.title = "Conto"
        book.active.append(["Data", "Descrizione", "Importo"])
        book.active.append(["20/11/2026", "Bonifico", -75])
        buffer = io.BytesIO()
        book.save(buffer)
        counterpart = self.manual(self.wallet, 7500, date="2026-11-20", description="In")
        planned = self.plan(self.checking, -7000, day="2026-11-25")
        result = self.preview(buffer.getvalue(), file_name="b.xlsx")
        self.assertEqual(transfers(result.rows[0]), [(counterpart, self.wallet, "2026-11-20", 7500, 0)])
        self.assertEqual(plans(result.rows[0]), [(planned, "2026-11-25", -7000, 5, 500, True)])


class ReadOnlyAndScale(SuggestionTestCase):
    def test_one_snapshot_constant_queries_and_unchanged_file(self) -> None:
        self.manual(self.wallet, 150, date="2026-11-21", description="In")
        self.plan(self.checking, -150, day="2026-11-21")
        counts = []
        for rows in (1, 40):
            statements: list[str] = []
            preview_import_duplicates(RecordingConnection(self.db, statements),
                                      statement(*["21/11/2026;Caffè;-1,50"] * rows), file_name="s.csv", model=model(),
                                      product_id=self.checking)
            verbs = [sql.split()[0].upper() for sql in statements]
            self.assertEqual((verbs[0], verbs[-1], set(verbs[1:-1])), ("BEGIN", "ROLLBACK", {"SELECT"}))
            self.assertEqual(verbs.count("BEGIN"), 1)
            counts.append(len(statements))
        self.assertEqual(counts[0], counts[1])
        path = self.data_dir / "profiles" / f"{self.profile.id}.db"
        self.db.close()
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        self.db = self.open()
        self.preview(statement("21/11/2026;Caffè;-1,50"))
        self.db.close()
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)
        self.db = self.open()

    def test_an_error_while_reading_suggestions_ends_the_snapshot(self) -> None:
        class FailingConnection(RecordingConnection):
            def execute(self, sql, *parameters):
                if "FROM planned" in sql:
                    raise sqlcipher3.OperationalError("induced failure")
                return super().execute(sql, *parameters)

        before = self.snapshot()
        statements: list[str] = []
        with self.assertRaises(sqlcipher3.OperationalError):
            preview_import_duplicates(FailingConnection(self.db, statements), statement("21/11/2026;Caffè;-1,50"),
                                      file_name="s.csv", model=model(), product_id=self.checking)
        self.assertEqual(statements[-1], "ROLLBACK")
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(self.snapshot(), before)

    def test_thousands_of_rows_movements_and_plans(self) -> None:
        rng = random.Random(42)
        movements = []
        for _ in range(2000):
            amount = rng.choice([1000, 2000, 3000]) * rng.choice([1, -1])
            movements.append(("INSERT INTO transactions (id, product_id, date, kind, amount_minor, description,"
                              " created_at, updated_at) VALUES (?, ?, ?, ?, ?, 'Other', ?, ?)",
                              (secrets.token_hex(16), rng.choice([self.wallet, self.card]),
                               f"2026-11-{rng.randint(1, 28):02d}", "income" if amount > 0 else "expense", amount,
                               OLD_TIME, OLD_TIME)))
        self.fixture(movements)
        self.fixture([("INSERT INTO planned (id, product_id, date, kind, amount_minor, description, created_at,"
                       " updated_at) VALUES (?, ?, ?, 'expense', ?, 'Plan', ?, ?)",
                       (secrets.token_hex(16), self.checking, f"2026-11-{rng.randint(1, 28):02d}",
                        -rng.choice([1000, 2000, 3000]), OLD_TIME, OLD_TIME)) for _ in range(1000)])
        rows = [f"{rng.randint(1, 28):02d}/11/2026;Row {n};-{rng.choice(['10', '20', '30'])},00" for n in range(3000)]
        statements: list[str] = []
        started = time.perf_counter()
        result = preview_import_duplicates(RecordingConnection(self.db, statements), statement(*rows),
                                           file_name="s.csv", model=model(), product_id=self.checking)
        elapsed = time.perf_counter() - started
        totals = (sum(len(r.transfer_suggestions) for r in result.rows), sum(len(r.plan_suggestions) for r in result.rows))
        sample = result.rows[::300]
        for row in sample:  # spot-check against the oracles
            self.assertEqual(transfers(row), self.oracle_transfers(self.checking, row.candidate.date, self.signed(row)))
            self.assertEqual(plans(row), self.oracle_plans(self.checking, row.candidate.date, self.signed(row)))
        print(f"\n[info] 3000 rows, 2000 movements, 1000 plans: {elapsed:.2f} s, {len(statements)} statements,"
              f" {totals[0]} transfer and {totals[1]} plan suggestions", end=" ")


if __name__ == "__main__":
    unittest.main()
