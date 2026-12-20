"""Global sidebar preferences over the real admitted loopback API, with synthetic data only."""
from concurrent.futures import ThreadPoolExecutor
import json
from unittest.mock import patch

from pecunia import session, storage
from pecunia.storage import StorageError
from tests.test_http_profile_api import ProfileApiHttp


class SidebarPreferences(ProfileApiHttp):
    def preference(self, changes):
        return self.parsed("/api/public/preferences", changes)

    def test_legacy_and_invalid_sidebar_values_default_to_expanded_without_rewriting(self):
        path = self.lock.data_dir / "preferences.json"
        self.assertIs(self.manager.public_bootstrap()["preferences"]["sidebar_collapsed"], False)
        self.assertFalse(path.exists())
        legacy = {"format": "pecunia-preferences", "format_version": 1, "theme": "dark", "language": "en-GB"}
        for value in ("absent", None, 0, 1, "true", [], {}, False, True):
            with self.subTest(value=value):
                data = legacy if value == "absent" else {**legacy, "sidebar_collapsed": value}
                raw = json.dumps(data).encode()
                path.write_bytes(raw)
                before = path.stat().st_mtime_ns
                self.assertEqual(self.manager.public_bootstrap()["preferences"],
                                 {"theme": "dark", "language": "en-GB", "sidebar_collapsed": value is True})
                self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), (raw, before))

    def test_only_exact_boolean_sidebar_changes_are_accepted(self):
        path = self.lock.data_dir / "preferences.json"
        for value in (None, 0, 1, "true", "false", [], {}):
            with self.subTest(value=value):
                status, _, reply = self.preference({"sidebar_collapsed": value})
                self.assertEqual((status, reply["error"]["code"]), (400, "request.invalid"))
                with self.assertRaises(StorageError) as caught:
                    self.manager.save_public_preferences(sidebar_collapsed=value)
                self.assertEqual(caught.exception.code, "data.invalid")
        for body in ({}, {"unknown": True}, {"theme": None}, {"sidebar_collapsed": True, "unknown": False}):
            self.assertEqual(self.preference(body)[0], 400)
        self.assertFalse(path.exists())
        for value in (True, False):
            self.assertIs(self.preference({"sidebar_collapsed": value})[2]["preferences"]["sidebar_collapsed"], value)

    def test_sidebar_and_other_preference_patches_preserve_each_other_and_never_write_sqlite(self):
        self.create()
        before = {p.name: p.read_bytes() for p in self.lock.profiles_dir.iterdir()}
        activity = self.manager._last_activity
        self.manager.save_update_preference(True)
        self.manager.claim_automatic_update_check("2026-12-20")
        with patch.object(storage, "_connect", side_effect=AssertionError("no database")):
            for change in ({"sidebar_collapsed": True}, {"theme": "dark"}, {"language": "en-GB"}):
                self.assertEqual(self.preference(change)[0], 200)
        self.assertEqual(self.manager.public_bootstrap()["preferences"],
                         {"theme": "dark", "language": "en-GB", "sidebar_collapsed": True})
        self.manager.save_update_preference(False)
        stored = json.loads((self.lock.data_dir / "preferences.json").read_bytes())
        self.assertIs(stored["sidebar_collapsed"], True)
        self.assertEqual(stored["update_check_last_date"], "2026-12-20")
        self.assertIs(stored["update_check_automatic"], False)
        self.assertEqual({p.name: p.read_bytes() for p in self.lock.profiles_dir.iterdir()}, before)
        self.assertEqual(self.manager._last_activity, activity)

    def test_concurrent_disjoint_patches_are_merged_under_the_manager_lock(self):
        with ThreadPoolExecutor(max_workers=3) as executor:
            replies = list(executor.map(self.preference, (
                {"theme": "dark"}, {"language": "en-GB"}, {"sidebar_collapsed": True})))
        self.assertEqual([reply[0] for reply in replies], [200, 200, 200])
        self.assertEqual(self.manager.public_bootstrap()["preferences"],
                         {"theme": "dark", "language": "en-GB", "sidebar_collapsed": True})

    def test_failed_sidebar_replace_reports_failure_and_preserves_previous_preferences(self):
        self.preference({"theme": "dark", "language": "en-GB"})
        path = self.lock.data_dir / "preferences.json"
        before = path.read_bytes()
        with patch.object(session.os, "replace", side_effect=PermissionError("synthetic")):
            status, _, reply = self.preference({"sidebar_collapsed": True})
        self.assertEqual((status, reply["error"]["code"]), (400, "storage.io"))
        self.assertEqual(path.read_bytes(), before)
        self.assertIs(self.manager.public_bootstrap()["preferences"]["sidebar_collapsed"], False)
        self.assertFalse(any(".tmp-" in p.name for p in self.lock.data_dir.iterdir()))
