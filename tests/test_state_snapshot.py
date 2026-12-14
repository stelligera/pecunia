"""The application state snapshot (`pecunia.state`), read in one transaction; synthetic profiles only."""

from __future__ import annotations

import dataclasses
import hashlib
import threading
import traceback
import unittest
from contextlib import closing
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import tempfile

import sqlcipher3

from pecunia import backup, ledger, plans, profiles, reports, session, settings, state, storage
from pecunia.storage import StorageError
from tests.test_profile_protection import oracle_profile
from tests.test_session import Clock, ObservedLock, snapshot
from tests.test_avatar import png

WAIT = 30
REFERENCE = datetime(2026, 11, 25, 12, tzinfo=timezone(timedelta(hours=1)))
PASSWORD = "SyntheticSnapshot-78!"


class StateSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.lock = profiles.acquire_instance_lock(Path(self.temp.name) / "private")
        self.addCleanup(self.lock.release)
        self.profile, self.ids = oracle_profile(SimpleNamespace(lock_object=self.lock))
        self.empty = profiles.create_profile(self.lock, "Empty USD", None, "USD")
        self.clock = Clock()
        self.manager = session.SessionManager(self.lock, clock=self.clock)
        self.addCleanup(self.cleanup_manager)
        self.wall = patch.object(state, "_now", return_value=REFERENCE).start()
        self.addCleanup(patch.stopall)
        self.token = self.manager.open(self.profile.id, None).session_id

    def cleanup_manager(self):
        self.manager.shutdown()
        for connection in (self.manager._connection, self.manager._quarantined):
            if connection is not None and not connection.closed:
                sqlcipher3.Connection.close(connection)  # fixture release, not a recovery claim

    def read(self, **arguments):
        return self.manager.read_state(self.token, year=arguments.pop("year", 2026), **arguments)

    def refused(self, code, action, *args, **kwargs):
        with self.assertRaises(StorageError) as caught:
            action(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)
        return caught.exception

    def execute(self, operation):
        return self.manager.execute(self.token, operation, user_activity=False)

    def start(self, operation):
        values, errors = [], []
        def run():
            try:
                values.append(operation())
            except BaseException as error:
                errors.append(error)
        thread = threading.Thread(target=run)
        thread.start()
        return thread, values, errors

    def join(self, job):
        job[0].join(WAIT)
        self.assertFalse(job[0].is_alive(), "Snapshot worker did not terminate")
        return job[1], job[2]

    def compare_public_readers(self, result):
        def observe(c):
            self.assertEqual(result.global_deduction_minor, sum(row[0] or 0 for row in c.execute(
                "SELECT deduction_minor FROM transactions WHERE kind='expense' AND date BETWEEN ? AND ?",
                (result.balances.period_start, result.balances.period_end))))
            expected = {
                "settings": settings.read_settings(c),
                "balances": ledger.read_balances(c, as_of_date=result.as_of_date,
                    period_start=result.balances.period_start, period_end=result.balances.period_end),
                "movements": ledger.list_movements(c),
                "plans": plans.list_plans(c, as_of_date=result.as_of_date),
                "annual_report": reports.read_annual_report(c, year=result.year, as_of_date=result.as_of_date,
                    include_planned=result.include_planned, group_id=result.group_id,
                    product_id=result.product_id, product_type=result.product_type),
                "category_report": reports.read_category_report(c, year=result.year, month=result.month,
                    as_of_date=result.as_of_date, include_planned=result.include_planned,
                    group_id=result.group_id, product_id=result.product_id, product_type=result.product_type),
                "last_imports": ledger.read_last_imports(c),
                "backup_settings": backup.read_backup_settings(c),
            }
            expected["savings_reports"] = tuple(reports.read_savings_report(c, product_id=r.product_id,
                year=result.year, as_of_date=result.as_of_date, include_planned=result.include_planned)
                for r in result.savings_reports)
            expected["projected_balances"] = None if result.projected_balances is None else ledger.read_projected_balances(
                c, as_of_date=result.as_of_date, horizon_date=result.projected_balances.horizon_date)
            for name, value in expected.items():
                self.assertEqual(getattr(result, name), value, name)
            self.assertEqual(result.backup_due, backup.is_auto_backup_due(expected["backup_settings"],
                                                                        now=result.reference_time.astimezone(UTC)))
        self.execute(observe)

    def test_global_deductions_follow_calendar_period_independently_of_report_scope(self):
        expected = self.execute(lambda db: sum(row[0] or 0 for row in db.execute(
            "SELECT deduction_minor FROM transactions WHERE kind='expense' AND date BETWEEN ? AND ?",
            ("2026-01-01", "2026-12-31"))))
        result = self.read()
        self.assertEqual(result.global_deduction_minor, expected)
        for product_id in (self.ids["A"], self.ids["B"], self.ids["C"]):
            self.assertEqual(self.read(product_id=product_id).global_deduction_minor, expected)
        for group in result.settings.product_layout.groups:
            self.assertEqual(self.read(group_id=group.id).global_deduction_minor, expected)
        self.assertEqual(self.read(include_planned=True).global_deduction_minor, expected)
        self.manager.close(self.token)
        self.token = self.manager.open(self.empty.id, None).session_id
        self.assertEqual(self.read().global_deduction_minor, 0)

    def test_global_deduction_calendar_precision_and_snapshot_failures(self):
        def seed(db):
            layout = settings._read_settings(db).product_layout
            products = {p.name: settings.ProductInput(**{field.name: getattr(p, field.name)
                for field in dataclasses.fields(settings.ProductInput)})
                for group in layout.groups for p in group.products}
            products.update({p.name: settings.ProductInput(**{field.name: getattr(p, field.name)
                for field in dataclasses.fields(settings.ProductInput)}) for p in layout.ungrouped_products})
            settings.save_settings(db, storage.read_revision(db), product_layout=settings.ProductLayout(
                groups=[settings.GroupInput(name="First", products=[products["A"]]),
                        settings.GroupInput(name="Second", products=[products["B"]]),
                        settings.GroupInput(name="Empty", products=[])],
                ungrouped_products=[products["C"]], ungrouped_position=3))
            for product, day, amount in [("A", "2026-01-01", 5000), ("B", "2026-01-31", 4500),
                                         ("C", "2026-01-20", 500), ("C", "2028-02-29", 7)]:
                ledger.save_movement(db, storage.read_revision(db), product_id=self.ids[product],
                    kind="expense", amount_minor=amount, deduction_minor=amount, date=day,
                    description="Synthetic fiscal boundary")
        self.execute(seed)
        for arguments in [{}, {"product_id": self.ids["A"]}, {"product_id": self.ids["B"]},
                          {"product_type": "wallet"}, {"group_id": "ungrouped"}]:
            result = self.read(month=1, **arguments)
            self.assertEqual(result.global_deduction_minor, 10000)
            self.compare_public_readers(result)
        for group in self.read().settings.product_layout.groups:
            self.assertEqual(self.read(month=1, group_id=group.id).global_deduction_minor, 10000)
        self.assertEqual(self.read(month=1, product_id=self.ids["A"]).annual_report.months[0].actual.deduction_minor, 5000)
        self.assertEqual(self.read(year=2028, month=2).global_deduction_minor, 7)
        self.assertEqual(self.read(year=2028, month=1).global_deduction_minor, 0)
        before = self.read()
        broken = SimpleNamespace(execute=Mock(side_effect=sqlcipher3.OperationalError("integer overflow")))
        self.refused("amount.aggregate_limit", reports._read_global_deduction, broken,
                     ("2026-01-01", "2026-01-31"))
        for amount in (ledger.JSON_SAFE_INTEGER_MAX, ledger.JSON_SAFE_INTEGER_MAX + 1):
            with patch.object(ledger, "_fetch_sums", return_value=[(amount,)]):
                if amount == ledger.JSON_SAFE_INTEGER_MAX:
                    self.assertEqual(self.execute(lambda db: reports._read_global_deduction(db,
                        ("2026-01-01", "2026-01-31"))), amount)
                else:
                    self.refused("amount.aggregate_limit", self.execute,
                        lambda db: reports._read_global_deduction(db, ("2026-01-01", "2026-01-31")))
        with patch.object(reports, "_read_global_deduction", side_effect=StorageError("amount.aggregate_limit", "Synthetic")):
            self.refused("amount.aggregate_limit", self.read)
        self.assertEqual(self.read(), before)

    def test_empty_plain_and_protected_profiles_match_every_public_reader(self):
        for protected in (False, True):
            if protected:
                self.manager.close(self.token)
                profiles.protect_profile(self.lock, self.profile.id, PASSWORD)
                self.token = self.manager.open(self.profile.id, PASSWORD).session_id
            result = self.read(include_planned=True, horizon_date="2026-12-31")
            self.assertEqual((result.profile.id, result.profile.protected), (self.profile.id, protected))
            self.compare_public_readers(result)
        self.token = self.manager.open(self.empty.id, None).session_id
        result = self.read()
        self.assertEqual((result.currency_code, result.balances.global_balance_minor), ("USD", 0))
        self.assertEqual((result.movements.movements, result.plans.items, result.savings_reports), ((), (), ()))
        self.assertFalse(result.backup_due)
        self.compare_public_readers(result)
        self.assertNotIsInstance(self.manager.state(), state.ApplicationState)

    def test_hand_written_balances_links_imports_and_report_category_oracles(self):
        result = self.read()
        amounts = {p.product_id:p.balance_minor for p in result.balances.product_balances}
        self.assertEqual(amounts, {self.ids["A"]:145000, self.ids["B"]:35000, self.ids["C"]:-1419})
        self.assertEqual(result.balances.global_balance_minor, 178581)
        self.assertEqual((result.annual_report.year_actual.income_minor,
                          result.annual_report.year_actual.expense_minor,
                          result.annual_report.year_actual.deduction_minor), (80000, 21420, 3000))
        self.assertEqual(result.category_report.actual.income_total_minor, 80000)
        self.assertEqual(result.category_report.actual.expense_total_minor, 21420)
        rows = result.movements.movements
        self.assertEqual(len(rows), 9)
        self.assertEqual([(r.date,r.id) for r in rows], sorted([(r.date,r.id) for r in rows], reverse=True))
        by_id = {r.id:r for r in rows}
        for row in rows:
            if row.kind == "transfer":
                self.assertEqual(by_id[row.transfer_peer_id].transfer_peer_id, row.id)
                self.assertEqual(row.amount_minor, -by_id[row.transfer_peer_id].amount_minor)
        self.assertEqual(sum(r.matched_planned_id is not None for r in rows), 1)
        latest = self.execute(lambda c:c.execute("SELECT max(created_at) FROM import_batches").fetchone()[0])
        self.assertEqual({r.product_id:r.last_import_at for r in result.last_imports.products},
                         {self.ids["A"]:None, self.ids["B"]:None, self.ids["C"]:latest})
        self.assertIsInstance(result.savings_reports[0].year_actual.savings_rate, Decimal)

    def test_scope_and_month_never_filter_general_lists_or_synthesize_goal_aggregates(self):
        complete = self.read()
        scopes = [dict(product_id=self.ids["B"]),dict(product_type="prepaid_card"),dict(product_type="cash"),
                  dict(group_id=self.execute(lambda c:c.execute("SELECT id FROM product_groups").fetchone()[0]))]
        for scope in scopes:
            with self.subTest(scope=tuple(scope)):
                result = self.read(month=11, **scope)
                self.assertEqual(result.movements, complete.movements)
                self.assertEqual(result.plans, complete.plans)
                self.assertEqual(result.savings_reports, complete.savings_reports)
                self.assertEqual(result.balances.expense_total_minor, 1420)
                self.compare_public_readers(result)
        self.assertEqual(self.read(product_type="cash").annual_report.year_actual.income_minor, 0)
        self.assertEqual(self.read(product_type="cash").category_report.actual.expense_total_minor, 0)

    def test_future_actuals_openings_and_separately_matched_planned_transfer(self):
        def seed(c):
            revision = storage.read_revision(c)
            transfer = plans.save_planned_transfer(c, revision, from_product_id=self.ids["A"],
                to_product_id=self.ids["B"], amount_minor=300, out_date="2026-11-26", in_date="2026-11-26",
                out_description="Planned out", in_description="Planned in")
            out = next(r for r in ledger.list_movements(c).movements if r.transfer_leg == "out")
            plans.match_plan(c, storage.read_revision(c), planned_id=transfer.out_planned_id,
                             transaction_id=out.id, accept_differences=True)
            plans.save_plan(c, storage.read_revision(c), product_id=self.ids["C"], kind="expense",
                amount_minor=-40, date="2026-11-01", description="Expired")
            ledger.save_movement(c, storage.read_revision(c), product_id=self.ids["A"], kind="income",
                amount_minor=100, date="2026-12-03", description="Real future")
            return transfer
        transfer = self.execute(seed)
        result = self.read(include_planned=True, horizon_date="2026-12-31")
        statuses = {p.id:p.status for p in result.plans.items}
        self.assertEqual((statuses[transfer.out_planned_id],statuses[transfer.in_planned_id]), ("matched","pending"))
        self.assertIn("expired", statuses.values())
        self.assertEqual(result.annual_report.year_actual.income_minor, 80100)
        self.assertEqual({p.product_id:p.balance_minor for p in result.balances.product_balances}[self.ids["A"]],145000)
        projected = {p.product_id:p for p in result.projected_balances.product_balances}
        self.assertEqual(projected[self.ids["A"]].projected_balance_minor,145100)
        self.assertEqual(projected[self.ids["B"]].projected_balance_minor,35300)
        self.compare_public_readers(result)

    def test_strict_inputs_and_missing_scope_leave_healthy_session_usable(self):
        invalid = [dict(year=True),dict(year="2026"),dict(year=1899),dict(year=2200),dict(month=True),
            dict(month=0),dict(month=13),dict(month="1"),dict(include_planned=1),dict(product_type="Cash"),
            dict(group_id=self.ids["A"],product_id=self.ids["B"]),dict(product_id="bad"),
            dict(product_id="0"*32),dict(group_id="0"*32),dict(horizon_date="2026-12-01"),
            dict(include_planned=True,horizon_date="2026-11-24"),
            dict(include_planned=True,horizon_date="2026-02-30")]
        before = self.execute(snapshot)
        activity = self.manager._last_activity
        for arguments in invalid:
            with self.subTest(arguments=tuple(arguments)):
                self.refused("data.invalid", self.read, **arguments)
                self.assertEqual(self.manager._last_activity, activity)
                self.assertEqual(self.execute(snapshot), before)
                self.assertFalse(self.manager._connection.in_transaction)
        self.assertEqual(self.read(year=1900).year,1900)
        self.assertIsNone(self.read(year=2199,include_planned=True).projected_balances)

    def test_required_stale_expired_and_terminal_rejections_never_query_state(self):
        with patch.object(state, "_compose") as compose:
            self.refused("session.required", self.manager.read_state, None, year=2026)
            self.refused("session.stale", self.manager.read_state, "0"*64, year=2026)
            compose.assert_not_called()
        self.manager.close(self.token)
        profiles.protect_profile(self.lock,self.profile.id,PASSWORD)
        self.token = self.manager.open(self.profile.id,PASSWORD).session_id
        self.clock.value += 900
        with patch.object(state, "_compose") as compose:
            self.refused("session.expired",self.read)
            compose.assert_not_called()
        self.manager.shutdown()
        self.refused("session.unavailable",self.read)

    def test_lost_instance_authority_prevents_data_read(self):
        with patch.object(profiles,"_require_lock",side_effect=StorageError("instance.stopping","Synthetic stop")), \
             patch.object(state,"_compose") as compose:
            self.refused("instance.stopping",self.read)
            compose.assert_not_called()
        self.assertIsNone(self.manager._token)

    def test_one_begin_rollback_no_writes_connections_activity_or_file_changes(self):
        for protected in (False, True):
            if protected:
                self.manager.close(self.token)
                profiles.protect_profile(self.lock,self.profile.id,PASSWORD)
                self.token=self.manager.open(self.profile.id,PASSWORD).session_id
            profiles.set_profile_avatar(self.lock,self.profile.id,png())
            before = self.execute(snapshot)
            directory = self.lock.data_dir
            # Windows holds a byte-range lock on instance.lock; inspect its identity, not its locked byte.
            lock_info = (directory / "instance.lock").stat()
            lock_identity = (lock_info.st_dev, lock_info.st_ino, lock_info.st_size, lock_info.st_mtime_ns)
            files = {p.relative_to(directory):hashlib.sha256(p.read_bytes()).hexdigest()
                     for p in directory.rglob("*") if p.is_file() and p != directory / "instance.lock"}
            connection = self.manager._connection
            changes,activity = connection.total_changes,self.manager._last_activity
            statements=[]
            connection.set_trace_callback(statements.append)
            with patch.object(storage,"open_database",side_effect=AssertionError("new connection")), \
                 patch.object(backup,"run_auto_backup",side_effect=AssertionError("backup execution")):
                result = self.read(include_planned=True,horizon_date="2026-12-31")
            connection.set_trace_callback(None)
            sql = [s.strip().upper() for s in statements]
            self.assertEqual(sql.count("BEGIN"),1)
            self.assertEqual(sql.count("ROLLBACK"),1)
            self.assertTrue(all(s.startswith("SELECT") or s in ("BEGIN","ROLLBACK") for s in sql))
            self.assertTrue(result.profile.has_avatar)
            self.assertIs(self.manager._connection,connection)
            self.assertEqual((connection.total_changes,self.manager._last_activity),(changes,activity))
            self.assertEqual(self.execute(snapshot),before)
            self.assertEqual(files,{p.relative_to(directory):hashlib.sha256(p.read_bytes()).hexdigest()
                                   for p in directory.rglob("*") if p.is_file() and p != directory / "instance.lock"})
            after_lock = (directory / "instance.lock").stat()
            self.assertEqual(lock_identity, (after_lock.st_dev, after_lock.st_ino, after_lock.st_size, after_lock.st_mtime_ns))
            self.execute(lambda c:self.assertEqual(c.execute("PRAGMA integrity_check").fetchall(),[("ok",)]))
            self.execute(lambda c:self.assertEqual(c.execute("PRAGMA foreign_key_check").fetchall(),[]))
            if protected:
                self.execute(lambda c:self.assertEqual(c.execute("PRAGMA cipher_integrity_check").fetchall(),[]))

    def test_native_external_writer_cannot_publish_backup_change_without_revision_during_snapshot(self):
        ready,pinned,blocked,allow_commit = [threading.Event() for _ in range(4)]
        initial = self.read()
        original = settings._read_settings
        def writer():
            with closing(profiles.open_profile(self.lock,self.profile.id,None)) as c:
                c.execute("PRAGMA busy_timeout=0")
                self.assertEqual(c.execute("PRAGMA journal_mode").fetchone()[0],"delete")
                ready.set()
                self.assertTrue(pinned.wait(WAIT))
                c.execute("BEGIN IMMEDIATE")
                c.execute("UPDATE backup_settings SET auto_enabled=0")
                with self.assertRaises(sqlcipher3.OperationalError) as caught:
                    c.execute("COMMIT")
                self.assertIn("locked",str(caught.exception).lower())
                blocked.set()
                self.assertTrue(allow_commit.wait(WAIT))
                c.execute("COMMIT")
        def hold(c):
            pinned.set()
            self.assertTrue(blocked.wait(WAIT),"External writer did not reach native COMMIT refusal")
            return original(c)
        job=self.start(writer)
        try:
            self.assertTrue(ready.wait(WAIT))
            with patch.object(settings,"_read_settings",side_effect=hold):
                during=self.read()
            # Filesystem availability is not a value in the pinned SQLite snapshot.
            # Preserve the complete historical SQL-state oracle, independently of it.
            self.assertEqual(during.journal_status,"present")
            self.assertEqual(dataclasses.replace(during,journal_status=initial.journal_status),initial)
        finally:
            allow_commit.set()
            _,errors=self.join(job)
        self.assertEqual(errors,[])
        after=self.read()
        self.assertEqual(after.revision,initial.revision)
        self.assertFalse(after.backup_settings.auto_enabled)
        self.assertTrue(initial.backup_settings.auto_enabled)

    def test_manager_writer_waits_for_complete_snapshot_then_next_read_sees_commit(self):
        entered,release,written=[threading.Event() for _ in range(3)]
        self.manager._engine_lock=observed=ObservedLock()
        original=settings._read_settings
        initial=self.read()
        def hold(c):
            entered.set()
            self.assertTrue(release.wait(WAIT))
            return original(c)
        def write(c):
            written.set()
            return ledger.save_movement(c,initial.revision,product_id=self.ids["A"],kind="income",
                                        amount_minor=37,date="2026-11-25",description="Queued write")
        with patch.object(settings,"_read_settings",side_effect=hold):
            first=self.start(self.read)
            self.assertTrue(entered.wait(WAIT))
            observed.attempted.clear()
            second=self.start(lambda:self.execute(write))
            try:
                self.assertTrue(observed.attempted.wait(WAIT))
                self.assertFalse(written.is_set())
            finally:
                release.set()
                values,errors=self.join(first)
                _,write_errors=self.join(second)
        self.assertEqual(errors+write_errors,[])
        self.assertEqual(values,[initial])
        after=self.read()
        self.assertEqual(after.revision,initial.revision+1)
        self.assertEqual(after.balances.global_balance_minor,initial.balances.global_balance_minor+37)

    def test_queued_request_rechecks_token_after_real_profile_switch(self):
        entered,release=threading.Event(),threading.Event()
        self.manager._engine_lock=observed=ObservedLock()
        original=profiles.open_profile
        def hold(*args,**kwargs):
            entered.set()
            self.assertTrue(release.wait(WAIT))
            return original(*args,**kwargs)
        with patch.object(profiles,"open_profile",side_effect=hold),patch.object(state,"_compose") as compose:
            first=self.start(lambda:self.manager.open(self.empty.id,None))
            self.assertTrue(entered.wait(WAIT))
            observed.attempted.clear()
            second=self.start(self.read)
            try:
                self.assertTrue(observed.attempted.wait(WAIT))
            finally:
                release.set()
                opened,errors=self.join(first)
                values,refusals=self.join(second)
            self.assertEqual(errors,[])
            self.assertEqual(values,[])
            self.assertEqual([e.code for e in refusals],["session.stale"])
            compose.assert_not_called()
        self.token=opened[0].session_id
        self.assertEqual(self.read().currency_code,"USD")

    def test_queued_timeout_and_long_read_do_not_renew_activity(self):
        self.manager.close(self.token)
        profiles.protect_profile(self.lock,self.profile.id,PASSWORD)
        self.token=self.manager.open(self.profile.id,PASSWORD).session_id
        self.manager._engine_lock=observed=ObservedLock()
        with observed:
            observed.attempted.clear()
            job=self.start(self.read)
            self.assertTrue(observed.attempted.wait(WAIT))
            self.clock.value+=900
        values,errors=self.join(job)
        self.assertEqual(values,[])
        self.assertEqual([e.code for e in errors],["session.expired"])
        self.token=self.manager.open(self.profile.id,PASSWORD).session_id
        admitted=self.manager._last_activity
        original=settings._read_settings
        def cross_deadline(c):
            self.clock.value+=900
            return original(c)
        with patch.object(settings,"_read_settings",side_effect=cross_deadline):
            self.assertEqual(self.read().profile.id,self.profile.id)
        self.assertEqual(self.manager._last_activity,admitted)
        self.refused("session.expired",self.read)

    def test_one_local_midnight_reference_and_utc_backup_due(self):
        local=datetime(2026,11,26,0,30,tzinfo=timezone(timedelta(hours=2)))
        with patch.object(state,"_now",side_effect=[local,local+timedelta(days=1)]) as now:
            result=self.read(include_planned=True)
        self.assertEqual(now.call_count,1)
        self.assertEqual(result.as_of_date,"2026-11-26")
        self.assertEqual(result.reference_time.astimezone(UTC).date().isoformat(),"2026-11-25")
        self.assertEqual({r.as_of_date for r in (result.balances,result.plans,result.annual_report,
                                               result.category_report,*result.savings_reports)}, {result.as_of_date})
        def configure(c,last):
            backup.save_backup_settings(c,auto_enabled=True,frequency="daily",copies=3,folder=None)
            c.execute("UPDATE backup_settings SET last_success_at=?",(last,))
        for last,due in [(None,True),("2026-11-25T10:00:00Z",False),("2026-11-23T10:00:00Z",True)]:
            self.execute(lambda c:configure(c,last))
            self.assertIs(self.read().backup_due,due)
        self.execute(lambda c:backup.save_backup_settings(c,auto_enabled=False,frequency="daily",copies=3,folder=None))
        self.assertIs(self.read().backup_due,False)

    def test_select_errors_keep_primary_no_partial_result_and_healthy_session(self):
        before=self.execute(snapshot)
        for module,name in [(settings,"_read_settings"),(reports,"_read_category_report"),(reports,"_read_global_deduction")]:
            primary=StorageError("amount.aggregate_limit","PRIVATE primary detail")
            with patch.object(module,name,side_effect=primary):
                caught=self.refused("amount.aggregate_limit",self.read)
            self.assertIs(caught,primary)
            self.assertNotIn("PRIVATE",str(caught))
            self.assertFalse(self.manager._connection.in_transaction)
            self.assertEqual(self.execute(snapshot),before)
            self.assertEqual(self.read().revision,self.execute(storage.read_revision))

    def test_begin_refusal_never_rolls_back_unowned_transaction(self):
        c=self.manager._connection
        statements=[]
        c.set_trace_callback(statements.append)
        c.set_authorizer(lambda action,arg1,arg2,db,source: sqlcipher3.SQLITE_DENY
                         if action==sqlcipher3.SQLITE_TRANSACTION and arg1=="BEGIN" else sqlcipher3.SQLITE_OK)
        self.refused("internal",self.read)
        c.set_authorizer(None)
        c.set_trace_callback(None)
        self.assertFalse(any(s.strip().upper()=="ROLLBACK" for s in statements))
        self.assertEqual(self.read().revision,self.execute(storage.read_revision))
        # Internal composition also refuses caller WIP without changing it. Public
        # reader contracts are exercised unchanged by their complete historic modules.
        c.execute("BEGIN")
        try:
            self.refused("internal",state._read_state,c,self.lock,self.profile.id,False,
                reference_time=REFERENCE,year=2026,month=None,include_planned=False,
                group_id=None,product_id=None,product_type=None,horizon_date=None)
            self.assertTrue(c.in_transaction)
        finally:
            c.execute("ROLLBACK")

    def test_error_rollback_native_denial_close_outcomes_preserve_primary_and_ownership(self):
        for close_fails in (False,True):
            with self.subTest(close_fails=close_fails):
                if self.manager._terminal:
                    self.manager.shutdown()
                    self.manager=session.SessionManager(self.lock,clock=self.clock)
                self.token=self.manager.open(self.profile.id,None).session_id
                c=self.manager._connection
                c.set_authorizer(lambda action,arg1,arg2,db,source: sqlcipher3.SQLITE_DENY
                    if action==sqlcipher3.SQLITE_TRANSACTION and arg1=="ROLLBACK" else sqlcipher3.SQLITE_OK)
                primary=StorageError("data.invalid","PRIVATE original")
                original=session._SessionConnection.close
                closed=[]
                def closing(connection):
                    closed.append(connection)
                    if close_fails:
                        connection.close_attempted=True
                        connection.unreliable=True
                        raise sqlcipher3.OperationalError("PRIVATE secondary")
                    return original(connection)
                with patch.object(settings,"_read_settings",side_effect=primary), \
                     patch.object(session._SessionConnection,"close",closing):
                    caught=self.refused("data.invalid",self.read)
                self.assertIs(caught,primary)
                self.assertEqual(closed,[c])
                expected="ROLLBACK failed; closing the connection also failed." if close_fails else \
                         "ROLLBACK failed; the connection was closed."
                self.assertIn(expected,caught.__notes__)
                self.assertIsNone(self.manager._token)
                self.assertEqual(c.closed,not close_fails)
                if close_fails:
                    self.assertIs(self.manager._quarantined,c)
                    self.refused("session.unavailable",self.read)
                    c.set_authorizer(None)
                    self.manager.shutdown()

    def test_failed_final_rollback_never_delivers_state_or_retries_rollback(self):
        c=self.manager._connection
        rollbacks=[]
        def deny(action,arg1,arg2,db,source):
            if action==sqlcipher3.SQLITE_TRANSACTION and arg1=="ROLLBACK":
                rollbacks.append(True)
                return sqlcipher3.SQLITE_DENY
            return sqlcipher3.SQLITE_OK
        c.set_authorizer(deny)
        self.refused("internal",self.read)
        self.assertEqual(rollbacks,[True])
        self.assertTrue(c.closed)
        self.assertIsNone(self.manager._token)

    def test_inconsistent_materialized_component_is_refused_without_revocation(self):
        original = settings._read_settings
        for changes in (dict(revision=999999), dict(currency_code="CHF")):
            with patch.object(settings, "_read_settings", side_effect=lambda c:dataclasses.replace(original(c), **changes)):
                self.refused("internal", self.read)
            self.assertFalse(self.manager._connection.in_transaction)
            self.assertEqual(self.read().currency_code, "EUR")

    def test_lost_authority_at_final_boundary_discards_completed_snapshot(self):
        original = profiles._require_lock
        compose = state._compose
        materialized = []
        def completed(*args, **kwargs):
            result = compose(*args, **kwargs)
            materialized.append(True)
            return result
        calls = []
        connection = self.manager._connection
        def authority(lock, **arguments):
            calls.append(True)
            if materialized:
                raise StorageError("instance.stopping", "Synthetic final-boundary refusal")
            return original(lock, **arguments)
        with patch.object(profiles, "_require_lock", side_effect=authority), patch.object(state, "_compose", side_effect=completed):
            self.refused("instance.stopping", self.read)
        self.assertEqual(len(calls), 3)  # admission, journal availability, final boundary
        self.assertIsNone(self.manager._token)
        self.assertTrue(connection.closed)

    def test_interrupt_rolls_back_and_retains_owned_usable_handle(self):
        c=self.manager._connection
        with patch.object(settings,"_read_settings",side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):self.read()
        self.assertIs(self.manager._connection,c)
        self.assertFalse(c.in_transaction)
        self.assertEqual(self.read().revision,self.execute(storage.read_revision))

    def test_result_materialization_privacy_and_no_secret_exception_graph(self):
        result=self.read()
        def visit(value):
            if dataclasses.is_dataclass(value):
                for field in dataclasses.fields(value):visit(getattr(value,field.name))
            elif isinstance(value,dict):
                for key,item in value.items():visit(key);visit(item)
            elif isinstance(value,(tuple,list)):
                for item in value:visit(item)
            else:
                self.assertTrue(value is None or type(value) in (str,int,bool,datetime,Decimal),type(value))
        visit(result)
        self.assertNotIn(self.token,repr(result))
        self.assertNotIn(str(self.lock.data_dir),repr(result))
        secret="PRIVATE78 password path financial contents"
        error=RuntimeError(secret)
        error.add_note(secret)
        try:
            raise ValueError(secret)
        except ValueError as cause:
            error.__cause__=cause
        with patch.object(reports,"_read_category_report",side_effect=error):
            caught=self.refused("internal",self.read)
        self.assertNotIn(secret,str(caught)+repr(caught)+repr(caught.args)+
                         ''.join(traceback.format_exception(caught))+repr(caught.__notes__))
        self.assertIsNone(caught.__cause__)
        self.assertIsNone(caught.__context__)


if __name__ == "__main__":
    unittest.main()
