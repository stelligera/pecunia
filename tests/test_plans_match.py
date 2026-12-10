"""Tests of the manual plan match (`pecunia.plans.match_plan`).

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -W error::ResourceWarning -m unittest tests.test_plans_match -v

The operation writes one `plan_matches` row in one `storage.write` and changes no movement or planned item. Its
rules are the same check the import confirmation uses (`plans._check_plan_match`); this module also proves
that both paths answer alike. Fixtures: real encrypted profiles of `tests/test_transfers.py` (Checking, Wallet,
Card; the manual expense "Groceries" on Checking); planned items are written with test-only SQL.
"""

from __future__ import annotations

import re
import secrets
import unittest

import sqlcipher3

from pecunia import plans
from pecunia.storage import StorageError
from tests.test_import_commit import RecordingAllStatements, choice
from tests.test_import_commit_plans import PlanTestCase, matched
from tests.test_import_preview import statement
from tests.test_storage import install_deferred_fk_failure

TIMESTAMP = re.compile(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\Z")


class MatchTestCase(PlanTestCase):
    def match(self, planned_id: str, transaction_id: str, *, accept: bool = False, connection=None) -> int:
        """Run match_plan; on success exactly one plan match is added, the revision grows by 1 and no other table
        changes."""
        before = self.snapshot()
        revision = self.revision
        result = plans.match_plan(connection or self.db, revision, planned_id=planned_id,
                                  transaction_id=transaction_id, accept_differences=accept)
        self.assertEqual((result, self.revision), (revision + 1, revision + 1))
        self.assertFalse(self.db.in_transaction)
        after = self.snapshot()
        names = ("meta", "product_groups", "products", "categories", "rules", "import_models", "transactions",
                 "planned", "plan_matches", "import_batches")
        changed = [name for name, old, new in zip(names, before, after) if old != new]
        self.assertEqual(changed, ["meta", "plan_matches"])  # the revision and the new match, nothing else
        return result

    def assertMatchRefused(self, code: str, planned_id, transaction_id, field: str | None = None, *, accept=False,
                           expected_revision=None) -> StorageError:
        before, revision = self.snapshot(), self.revision
        with self.assertRaises(StorageError) as caught:
            plans.match_plan(self.db, revision if expected_revision is None else expected_revision,
                             planned_id=planned_id, transaction_id=transaction_id, accept_differences=accept)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        if field is not None:
            self.assertIn(f"'{field}'", str(caught.exception))
        self.assertEqual((self.snapshot(), self.revision), (before, revision), "a refused match changed data")
        self.assertFalse(self.db.in_transaction)
        return caught.exception


class SuccessfulMatches(MatchTestCase):
    def test_equal_date_and_amount(self) -> None:
        movement = self.manual(self.checking, -150, date="2026-11-21", description="Caffè", category_id=self.food)
        planned = self.plan(self.checking, -150, day="2026-11-21")
        before_movement, before_plans = self.row(movement), self.planned_rows()
        self.match(planned, movement)
        (planned_id, transaction_id, product_id, matched_at), = self.matches()
        self.assertEqual((planned_id, transaction_id, product_id), (planned, movement, self.checking))
        self.assertRegex(matched_at, TIMESTAMP)
        self.reopen()
        self.assertEqual((self.row(movement), self.planned_rows()), (before_movement, before_plans))
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(len(self.matches()), 1)

    def test_differences_need_the_consent_and_are_never_adapted(self) -> None:
        cases = {"date": self.plan(self.checking, -150, day="2026-11-22"),
                 "amount": self.plan(self.checking, -149, day="2026-11-21"),
                 # Far beyond the window of the import suggestions too
                 "both": self.plan(self.checking, -10000, day="2026-08-01")}
        for label, planned in cases.items():
            with self.subTest(differs=label):
                movement = self.manual(self.checking, -150, date="2026-11-21", description=f"Caffè {label}")
                self.assertMatchRefused("plan.match_differences", planned, movement)
                self.match(planned, movement, accept=True)
                self.assertEqual((self.row(movement)["date"], self.row(movement)["amount_minor"]), ("2026-11-21", -150))
        self.assertEqual(len(self.matches()), 3)

    def test_a_harmless_consent_with_equal_values(self) -> None:
        movement = self.manual(self.wallet, 900, date="2026-11-21", description="Rimborso")
        self.match(self.plan(self.wallet, 900, day="2026-11-21"), movement, accept=True)

    def test_expired_items_planned_transfer_legs_and_transfer_sides(self) -> None:
        expired = self.plan(self.checking, -2000, day="2020-01-15")
        bill = self.manual(self.checking, -2000, date="2026-11-21", description="Bolletta")
        self.match(expired, bill, accept=True)
        out_leg, in_leg = self.planned_transfer(self.checking, self.wallet, 3000, day="2026-11-18")
        sent = self.manual(self.checking, -3000, date="2026-11-19", description="Inviato")
        received = self.manual(self.wallet, 3000, date="2026-11-25", description="Ricevuto")
        self.match(out_leg, sent, accept=True)
        self.match(in_leg, received, accept=True)  # each leg on its own product, on another day
        side = self.transfer(from_product_id=self.checking, to_product_id=self.card, amount_minor=4000,
                             date="2026-11-21").out_id  # an effective transfer side: product and sign are enough
        self.match(self.plan(self.checking, -4000, day="2026-11-21"), side)
        self.assertEqual(self.row(side)["kind"], "transfer")
        self.assertEqual(len(self.matches()), 4)

    def test_an_imported_movement_keeps_its_provenance(self) -> None:
        rich_data = statement("21/11/2026;Affitto;-800,00")
        result = self.commit(rich_data, [choice(2, self.food)])
        movement = self.batch_movements(result.batch_id)[0]
        before = self.row(movement["id"])
        self.match(self.plan(self.checking, -80000, day="2026-11-21"), movement["id"])
        self.assertEqual(self.row(movement["id"]), before)  # batch, source row, import key, bank category, change_count


class RefusedMatches(MatchTestCase):
    def test_malformed_and_unknown_input(self) -> None:
        movement = self.manual(self.checking, -150, date="2026-11-21", description="Caffè")
        planned = self.plan(self.checking, -150, day="2026-11-21")
        for value in (True, "", "ABC", planned.upper(), 7, None):
            with self.subTest(planned_id=value):
                self.assertMatchRefused("data.invalid", value, movement, "planned_id")
            with self.subTest(transaction_id=value):
                self.assertMatchRefused("data.invalid", planned, value, "transaction_id")
        self.assertMatchRefused("data.invalid", secrets.token_hex(16), movement, "planned_id")
        self.assertMatchRefused("data.invalid", planned, secrets.token_hex(16), "transaction_id")
        for value in (1, None, "yes"):
            with self.subTest(accept_differences=value):
                self.assertMatchRefused("data.invalid", planned, movement, "accept_differences", accept=value)
        for value in (True, -1, "1"):
            with self.subTest(expected_revision=value):
                self.assertMatchRefused("data.invalid", planned, movement, expected_revision=value)
        self.assertMatchRefused("data.conflict", planned, movement, expected_revision=self.revision - 1)
        self.assertEqual(self.matches(), [])

    def test_no_second_match_and_no_implicit_replacement(self) -> None:
        movement = self.manual(self.checking, -150, date="2026-11-21", description="Caffè")
        other = self.manual(self.checking, -150, date="2026-11-21", description="Altro caffè")
        planned = self.plan(self.checking, -150, day="2026-11-21")
        spare = self.plan(self.checking, -150, day="2026-11-21")
        self.match(planned, movement)
        existing = self.matches()
        error = self.assertMatchRefused("data.invalid", planned, other, "planned_id")
        self.assertIn("is already matched", str(error))
        error = self.assertMatchRefused("data.invalid", spare, movement, "transaction_id")
        self.assertIn("is already matched", str(error))
        self.assertEqual(self.matches(), existing)

    def test_other_product_or_opposite_sign(self) -> None:
        movement = self.manual(self.checking, -150, date="2026-11-21", description="Caffè")
        for planned, problem in ((self.plan(self.wallet, -150, day="2026-11-21"), "another product"),
                                 (self.plan(self.checking, 150, day="2026-11-21"), "opposite sign")):
            with self.subTest(problem=problem):
                error = self.assertMatchRefused("data.invalid", planned, movement, "planned_id", accept=True)
                self.assertIn(problem, str(error))

    def test_precedence_and_exact_messages(self) -> None:
        # Movement first (exists, not matched), then the planned item in the order of the import (exists, not
        # matched, product, sign, differences). The messages repeat no amount, date or text.
        movement = self.manual(self.checking, -150, date="2026-11-21", description="Caffè segreto")
        busy_movement = self.manual(self.checking, -150, date="2026-11-21", description="Già abbinato")
        busy_plan = self.plan(self.wallet, 150, day="2026-11-21")  # matched, other product and sign
        self.plan(self.checking, -150, day="2026-11-21", matched_to=busy_movement)
        self.fixture([("INSERT INTO plan_matches (planned_id, transaction_id, product_id, matched_at) VALUES (?, ?, ?,"
                       " '2026-11-21T09:00:00Z')", (busy_plan, self.manual(self.wallet, 150, date="2026-11-21",
                                                                            description="Altro"), self.wallet))])
        other_product_and_sign = self.plan(self.wallet, 150, day="2026-11-21")
        opposite_and_different = self.plan(self.checking, 999, day="2026-12-31")
        different = self.plan(self.checking, -999, day="2026-12-31")
        unknown = secrets.token_hex(16)
        cases = [
            (unknown, secrets.token_hex(16), "transaction_id", "data.invalid",
             "Invalid field 'transaction_id': no movement has this identifier."),
            (busy_plan, busy_movement, "transaction_id", "data.invalid",
             "Invalid field 'transaction_id': is already matched to a planned item."),
            (unknown, movement, "planned_id", "data.invalid", "Invalid field 'planned_id': no planned item has this"
             " identifier."),
            (busy_plan, movement, "planned_id", "data.invalid", "Invalid field 'planned_id': is already matched to a"
             " movement."),
            (other_product_and_sign, movement, "planned_id", "data.invalid",
             "Invalid field 'planned_id': is planned on another product."),
            (opposite_and_different, movement, "planned_id", "data.invalid",
             "Invalid field 'planned_id': has the opposite sign of the movement."),
            (different, movement, None, "plan.match_differences",
             "The movement differs from its planned item in date or amount; it needs accept_differences. Nothing was"
             " written."),
        ]
        for planned, transaction, field, code, message in cases:
            with self.subTest(message=message):
                self.assertEqual(str(self.assertMatchRefused(code, planned, transaction, field)), message)

    def test_the_import_path_answers_with_the_same_rules(self) -> None:
        # Equivalence with the import confirmation: the same check, only the subject of the differences message changes.
        different = self.plan(self.checking, -999, day="2026-12-31")
        error = self.assertCommitRefused("plan.match_differences", statement("21/11/2026;Caffè;-1,50"),
                                         [matched(2, different)])
        self.assertEqual(str(error), "Row 2 differs from its planned item in date or amount; it needs"
                                     " accept_differences. Nothing was written.")
        elsewhere = self.plan(self.wallet, -150, day="2026-11-21")
        error = self.assertCommitRefused("data.invalid", statement("21/11/2026;Caffè;-1,50"), [matched(2, elsewhere)],
                                         "rows[0].match_planned_id")
        self.assertEqual(str(error), "Invalid field 'rows[0].match_planned_id': is planned on another product.")


class AtomicMatch(MatchTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.movement = self.manual(self.checking, -150, date="2026-11-21", description="Caffè")
        self.planned = self.plan(self.checking, -150, day="2026-11-21")

    def assertFailsAndKeepsEverything(self, error_type, message: str, trigger: str) -> None:
        before, revision = self.snapshot(), self.revision
        with self.assertRaises(error_type) as caught:
            plans.match_plan(self.db, revision, planned_id=self.planned, transaction_id=self.movement,
                             accept_differences=False)
        self.assertIn(message, str(caught.exception))
        self.assertEqual((self.snapshot(), self.revision), (before, revision))
        self.assertFalse(self.db.in_transaction)
        self.db.execute(f"DROP TRIGGER temp.{trigger}")
        self.reopen()
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.match(self.planned, self.movement)  # a new attempt succeeds

    def test_one_transaction_and_one_insert(self) -> None:
        statements: list[str] = []
        self.match(self.planned, self.movement, connection=RecordingAllStatements(self.db, statements))
        self.assertEqual([s for s in statements if s.upper().startswith(("BEGIN", "SAVEPOINT"))], ["BEGIN IMMEDIATE"])
        writes = [" ".join(s.split()[:3]) for s in statements if s.split()[0].upper() in ("INSERT", "UPDATE", "DELETE")]
        self.assertEqual(writes, ["INSERT INTO plan_matches", "UPDATE meta SET"])
        self.assertEqual(statements[-1], "COMMIT")

    def test_failure_before_the_insert(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_match BEFORE INSERT ON main.plan_matches"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure", "fail_match")

    def test_failure_at_the_revision_step(self) -> None:
        self.db.execute("CREATE TEMP TRIGGER fail_revision BEFORE UPDATE OF data_revision ON main.meta"
                        " BEGIN SELECT RAISE(ABORT, 'injected failure'); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.Error, "injected failure", "fail_revision")

    def test_the_native_unique_constraint_backs_the_checks(self) -> None:
        # A match of the same movement appears between the checks and the INSERT: UNIQUE(transaction_id) refuses ours.
        spare = self.plan(self.checking, -150, day="2026-11-21")
        self.db.execute(f"CREATE TEMP TRIGGER sneak BEFORE INSERT ON main.plan_matches WHEN NEW.planned_id <> '{spare}'"
                        f" BEGIN INSERT INTO plan_matches (planned_id, transaction_id, product_id, matched_at)"
                        f" VALUES ('{spare}', NEW.transaction_id, NEW.product_id, NEW.matched_at); END")
        self.assertFailsAndKeepsEverything(sqlcipher3.IntegrityError, "UNIQUE constraint failed", "sneak")

    def test_deferred_foreign_key_failing_at_commit(self) -> None:
        # Inject after I1 to keep the deferred-COMMIT rollback proof.
        install_deferred_fk_failure(self.db, "orphan")
        self.assertFailsAndKeepsEverything(sqlcipher3.IntegrityError, "FOREIGN KEY constraint failed", "orphan")


if __name__ == "__main__":
    unittest.main()
