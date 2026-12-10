"""Auxiliary accounting reads: real snapshots of synthetic plain and encrypted profiles; previews write nothing."""
from __future__ import annotations

import dataclasses
import hashlib
import tempfile
import threading
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import sqlcipher3
from pecunia import ledger, plans, profiles, settings, storage
from pecunia.storage import StorageError
from tests.test_profile_protection import oracle_profile
from tests.test_session import snapshot

DAY = date(2026,11,25)
WAIT = 30


class AccountingReadTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.lock = profiles.acquire_instance_lock(Path(self.temp.name)/"private")
        self.addCleanup(self.lock.release)
        self.profile,self.ids = oracle_profile(SimpleNamespace(lock_object=self.lock))
        self.connection = profiles.open_profile(self.lock,self.profile.id,None)
        self.addCleanup(lambda:self.connection.close())

    def revision(self):
        return storage.read_revision(self.connection)

    def layout(self, **changes):
        original = settings.read_settings(self.connection).product_layout
        groups = [dataclasses.replace(group,products=[dataclasses.replace(p,**changes) if p.id==self.ids["A"] else p
                  for p in group.products]) for group in original.groups]
        return dataclasses.replace(original,groups=groups)

    def test_opening_preview_reuses_the_balance_rule_with_independent_numbers_plain_and_encrypted(self):
        for protected in (False,True):
            if protected:
                self.connection.close()
                profiles.protect_profile(self.lock,self.profile.id,"SyntheticPreview-81!")
                self.connection=profiles.open_profile(self.lock,self.profile.id,"SyntheticPreview-81!")
            before=snapshot(self.connection)
            database=self.lock.profiles_dir/(self.profile.id+".db")
            digest=hashlib.sha256(database.read_bytes()).hexdigest()
            cases=[(None,None,45000,-100000,0), ("2026-02-02",100,-34900,-179900,1),
                   ("2199-12-31",999,0,-145000,3)]
            for opening,amount,expected,delta,excluded in cases:
                with self.subTest(protected=protected,opening=opening):
                    proposed=self.layout(opening_date=opening,opening_balance_minor=amount)
                    statements=[];self.connection.set_trace_callback(statements.append)
                    preview=settings.preview_settings(self.connection,self.revision(),today=DAY,
                        product_layout=proposed)
                    self.connection.set_trace_callback(None)
                    change=next(c for c in preview.opening_changes if c.product_id==self.ids["A"])
                    self.assertEqual((change.previous_balance_minor,change.proposed_balance_minor,
                                      change.balance_delta_minor),(145000,expected,delta))
                    self.assertEqual(len(change.excluded_transaction_ids),excluded)
                    self.assertEqual(preview.global_balance_delta_minor,delta)
                    self.assertEqual((preview.income_total_delta_minor,preview.expense_total_delta_minor),(0,0))
                    self.assertTrue(preview.can_save)
                    sql=[s.strip().upper() for s in statements]
                    self.assertEqual((sql.count("BEGIN"),sql.count("ROLLBACK")),(1,1))
                    self.assertTrue(all(s.startswith("SELECT") or s in ("BEGIN","ROLLBACK") for s in sql))
                    self.assertEqual(snapshot(self.connection),before)
                    self.assertEqual(hashlib.sha256(database.read_bytes()).hexdigest(),digest)
            self.assertEqual(self.connection.execute("PRAGMA integrity_check").fetchall(),[("ok",)])
            self.assertEqual(self.connection.execute("PRAGMA foreign_key_check").fetchall(),[])
            if protected:self.assertEqual(self.connection.execute("PRAGMA cipher_integrity_check").fetchall(),[])

    def test_new_product_no_ids_and_product_use_and_category_effects_are_exact(self):
        current=settings.read_settings(self.connection)
        layout=dataclasses.replace(current.product_layout,ungrouped_products=[
            settings.ProductInput(name="New",type="cash",opening_date="2026-11-25",opening_balance_minor=37)])
        forecast=plans.save_plan(self.connection,self.revision(),product_id=self.ids["A"],kind="expense",
            amount_minor=-11,date="2026-11-26",description="Future",category_id=self.ids["Casa"]).id
        before=snapshot(self.connection)
        with patch.object(settings.secrets,"token_hex",side_effect=AssertionError("preview allocated an ID")):
            result=settings.preview_settings(self.connection,self.revision(),today=DAY,product_layout=layout,categories=[])
        self.assertFalse(result.can_save)
        self.assertIsNone(result.global_balance_delta_minor)
        self.assertEqual([(r.product_id,r.movement_count,r.forecast_count) for r in result.removed_products],[(self.ids["C"],4,2)])
        self.assertEqual(result.opening_changes[0].product_id,None)
        self.assertEqual(result.opening_changes[0].proposed_balance_minor,37)
        casa=next(c for c in result.removed_categories if c.category_id==self.ids["Casa"])
        self.assertEqual(len(casa.transaction_ids),1)
        self.assertEqual(casa.planned_ids,(forecast,))
        self.assertEqual(sum(len(c.removed_rule_ids) for c in result.removed_categories),1)
        self.assertEqual(snapshot(self.connection),before)

    def test_new_product_without_opening_has_no_fictitious_opening_change(self):
        current = settings.read_settings(self.connection)
        for mode, bps in [('none', 0), ('percentage', 3000)]:
            with self.subTest(mode=mode):
                layout = dataclasses.replace(current.product_layout,
                    ungrouped_products=[*current.product_layout.ungrouped_products,
                        settings.ProductInput(name="Synthetic new", type="cash", savings_mode=mode, savings_bps=bps)])
                before = snapshot(self.connection)
                result = settings.preview_settings(self.connection, self.revision(), today=DAY, product_layout=layout)
                self.assertEqual(result.opening_changes, ())
                self.assertEqual(result.global_balance_delta_minor, 0)
                self.assertEqual(snapshot(self.connection), before)

    def test_candidates_use_manual_compatibility_without_suggestion_threshold_or_writes(self):
        c=self.connection
        planned=plans.save_plan(c,self.revision(),product_id=self.ids["C"],kind="expense",amount_minor=-120,
                               date="1900-01-01",description="Far date").id
        expected={r[0] for r in c.execute("SELECT id FROM transactions WHERE import_batch_id IS NOT NULL")}
        before=snapshot(c)
        result=plans.read_candidates(c,planned_id=planned,today=DAY)
        self.assertEqual({r.id for r in result.candidates},expected)
        self.assertEqual(result.revision,self.revision())
        self.assertEqual(result.planned.status,"expired")
        self.assertEqual(snapshot(c),before)
        first=result.candidates[0]
        plans.match_plan(c,self.revision(),planned_id=planned,transaction_id=first.id,accept_differences=True)
        with self.assertRaises(StorageError) as error:plans.read_candidates(c,planned_id=planned,today=DAY)
        self.assertEqual(error.exception.code,"data.invalid")

    def test_new_readers_refuse_caller_transactions_and_roll_back_failures(self):
        c=self.connection
        actions=[lambda:settings.preview_settings(c,self.revision(),today=DAY,categories=[]),
                 lambda:ledger.list_import_batches(c),
                 lambda:plans.read_candidates(c,planned_id="0"*32,today=DAY)]
        before=snapshot(c)
        for action in actions:
            c.execute("BEGIN")
            try:
                with self.assertRaises(StorageError) as error:action()
                self.assertEqual(error.exception.code,"internal")
                self.assertTrue(c.in_transaction)
            finally:c.execute("ROLLBACK")
        with patch.object(settings,"_read_settings",side_effect=StorageError("data.invalid","Synthetic refusal")):
            with self.assertRaises(StorageError):settings.preview_settings(c,self.revision(),categories=[],today=DAY)
        self.assertFalse(c.in_transaction)
        self.assertEqual(snapshot(c),before)
        with self.assertRaises(StorageError) as error:
            settings.preview_settings(c,self.revision()-1,categories=[],today=DAY)
        self.assertEqual(error.exception.code,"data.conflict")

    def test_settings_preview_holds_native_snapshot_against_external_writer(self):
        ready,pinned,blocked,release=[threading.Event() for _ in range(4)]
        errors=[]
        original=settings._read_settings
        def writer():
            try:
                with closing(profiles.open_profile(self.lock,self.profile.id,None)) as c:
                    c.execute("PRAGMA busy_timeout=0");ready.set()
                    self.assertTrue(pinned.wait(WAIT))
                    c.execute("BEGIN IMMEDIATE")
                    c.execute("UPDATE products SET opening_balance_minor=opening_balance_minor+999 WHERE id=?",(self.ids["A"],))
                    with self.assertRaises(sqlcipher3.OperationalError) as error:c.execute("COMMIT")
                    self.assertIn("locked",str(error.exception).lower())
                    blocked.set();self.assertTrue(release.wait(WAIT));c.execute("COMMIT")
            except BaseException as error:errors.append(error)
        def held(c):
            pinned.set();self.assertTrue(blocked.wait(WAIT));return original(c)
        proposed=self.layout(opening_date=None,opening_balance_minor=None)
        thread=threading.Thread(target=writer);thread.start()
        try:
            self.assertTrue(ready.wait(WAIT))
            with patch.object(settings,"_read_settings",side_effect=held):
                result=settings.preview_settings(self.connection,self.revision(),product_layout=proposed,today=DAY)
            self.assertEqual(result.opening_changes[0].previous_balance_minor,145000)
        finally:
            release.set();thread.join(WAIT)
        self.assertFalse(thread.is_alive());self.assertEqual(errors,[])
        self.assertEqual(ledger.read_balances(self.connection,as_of_date=DAY.isoformat()).global_balance_minor,178581+999)

    def test_batch_list_retains_distinct_batches_and_excludes_empty_rows(self):
        c=self.connection;before=snapshot(c)
        result=ledger.list_import_batches(c)
        self.assertEqual(len(result.batches),1)
        self.assertEqual((result.batches[0].created_count,result.batches[0].remaining_count,result.batches[0].modified_count),(2,2,0))
        self.assertEqual(snapshot(c),before)
        c.execute("UPDATE import_batches SET file_name=?",("C:\\private.csv",))
        with self.assertRaises(StorageError) as error:ledger.list_import_batches(c)
        self.assertEqual(error.exception.code,"profile.damaged")
        self.assertFalse(c.in_transaction)
