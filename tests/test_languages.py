"""the language registry shared by the engine and the GUI. Synthetic data only."""
import copy
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from pecunia import api, languages, profiles, session
from pecunia.storage import StorageError

ROOT = Path(__file__).resolve().parents[1]
SIX = {"default": "it-IT", "fallback": ["en-GB", "it-IT"], "languages": [
    {"code": "it-IT", "name": "Italiano", "xlsx_date_format": "dd/mm/yyyy"},
    {"code": "en-GB", "name": "English", "xlsx_date_format": "yyyy-mm-dd"},
    {"code": "es-ES", "name": "Español", "xlsx_date_format": "dd/mm/yyyy"},
    {"code": "de-DE", "name": "Deutsch", "xlsx_date_format": "dd.mm.yyyy"},
    {"code": "fr-FR", "name": "Français", "xlsx_date_format": "dd/mm/yyyy"},
    {"code": "fi-FI", "name": "Suomi", "xlsx_date_format": "dd.mm.yyyy"}]}


def changed(**fields):
    data = copy.deepcopy(SIX)
    data.update(fields)
    return data


def entry(code, name="Synthetic", date_format="dd/mm/yyyy"):
    return {"code": code, "name": name, "xlsx_date_format": date_format}


class Registry(unittest.TestCase):
    def test_the_distribution_is_consistent_with_its_registry(self):
        # Checked generically: adding a compatible language (two JSON files) needs no change here.
        self.assertEqual(languages.CODES, languages.REGISTRY.codes)
        self.assertIn(languages.DEFAULT, languages.CODES)
        self.assertTrue(set(languages.REGISTRY.fallback) <= set(languages.CODES))
        self.assertEqual(sorted(path.name for path in languages.LOCALES.iterdir()),
                         sorted(["languages.json", *(code + ".json" for code in languages.CODES)]),
                         "no unregistered, old (it.json) or synthetic catalogue")
        for code in languages.CODES:
            self.assertIsInstance(languages.read_catalog(code), dict)

    def test_tags_variants_and_any_order(self):
        registry = languages.parse(SIX)
        self.assertEqual(registry.codes, ("it-IT", "en-GB", "es-ES", "de-DE", "fr-FR", "fi-FI"))
        self.assertEqual(registry.language("fi-FI").xlsx_date_format, "dd.mm.yyyy")
        reordered = changed(languages=list(reversed(SIX["languages"])))
        self.assertEqual(languages.parse(reordered).codes[0], "fi-FI", "selector order kept")
        variants = changed(languages=[*SIX["languages"], entry("en-US", "English (US)", "mm/dd/yyyy"),
                                      entry("de-CH", "Deutsch (Schweiz)", "dd.mm.yyyy")])
        self.assertEqual(languages.parse(variants).codes[-2:], ("en-US", "de-CH"), "two variants of one language")

    def test_damaged_registries_are_refused(self):
        damaged = [None, [], {}, "it-IT", changed(extra=1), changed(languages=[]), changed(languages="it-IT"),
                   changed(languages=[*SIX["languages"], entry("it-IT", "Italiano (bis)")]),
                   changed(languages=[*SIX["languages"], entry("en-US", "English")]),  # names must differ
                   changed(languages=[{**entry("it-IT"), "flag": "x"}]), changed(languages=[{"code": "it-IT", "name": "X"}]),
                   changed(languages=[{"code": "it", "locale": "it-IT", "name": "Italiano"}]),
                   *(changed(languages=[entry(code)]) for code in (
                       "it", "IT-IT", "it-it", "it_IT", "i-IT", "it-ITA", "it-Latn-IT", "it-IT-u-nu-arab", "../it-IT",
                       "it-IT.json", "https://x/it-IT", "it-IT ", " it-IT", "", 42, None, "it-IT\n", "ıt-IT")),
                   changed(languages=[entry("it-IT", "")]), changed(languages=[entry("it-IT", " x")]),
                   changed(languages=[entry("it-IT", "<b>")]), changed(languages=[entry("it-IT", 42)]),
                   *(changed(languages=[entry("it-IT", "Italiano", fmt)]) for fmt in (
                       "dd/mm/yy", "d/m/yyyy", "dd/mm/yyyy hh:mm", "dd/mm-yyyy", "mm/mm/yyyy", "dd mmm yyyy", "", None)),
                   changed(default="it"), changed(default="pt-PT"), changed(default=None), changed(fallback=[]),
                   changed(fallback=["pt-PT"]), changed(fallback=["en"]), changed(fallback=["en-GB", "en-GB"]),
                   changed(fallback="en-GB"), changed(fallback=[["en-GB"]])]
        for data in damaged:
            with self.subTest(data=data), self.assertRaises(ValueError):
                languages.parse(data)

    def test_load_refuses_duplicate_keys_constants_encoding_and_size(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "languages.json"
            path.write_text(json.dumps(SIX), encoding="utf-8")
            self.assertEqual(len(languages.load(path).codes), 6)
            for raw in (b'{"default":"it-IT","default":"en-GB","fallback":["it-IT"],"languages":[]}',
                        b'{"default":NaN}', b'\xff\xfe', b" " * (languages.MANIFEST_LIMIT + 1)):
                path.write_bytes(raw)
                with self.subTest(raw=raw[:30]), self.assertRaises(ValueError):
                    languages.load(path)

    def test_catalogues_are_read_only_for_registered_tags(self):
        for code in ("it", "en", "fi-FI", "../it-IT", "it-IT.json", "languages"):
            with self.subTest(code=code), self.assertRaises(ValueError):
                languages.read_catalog(code)

    def test_static_locale_routes_are_exactly_the_registry_and_its_catalogues(self):
        routes = {path: target for path, target in api.STATIC_FILES.items() if path.startswith("/locales/")}
        self.assertEqual(routes, {f"/locales/{name}": (f"locales/{name}", "application/json; charset=utf-8")
                                  for name in ("languages.json", *(code + ".json" for code in languages.CODES))})
        for _, (name, _) in routes.items():
            self.assertTrue((api._WEB / name).is_file())


class Preferences(unittest.TestCase):
    """Only the language value is generalized; the file format, atomic save and read-only reader stay."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.lock = profiles.acquire_instance_lock(Path(temp.name) / "private")
        self.addCleanup(self.lock.release)
        self.manager = session.SessionManager(self.lock, stop_requested=threading.Event())
        self.addCleanup(self.manager.shutdown)
        self.path = self.lock.data_dir / "preferences.json"

    def preferences(self):
        return self.manager.public_bootstrap()["preferences"]

    def test_a_registered_third_language_is_saved_and_read_back(self):
        with patch.object(languages, "CODES", (*languages.CODES, "fi-FI")):
            self.assertEqual(self.manager.save_public_preferences("dark", "fi-FI"), {"theme": "dark", "language": "fi-FI", "sidebar_collapsed": False})
            self.assertEqual(self.path.read_bytes(),
                             b'{"format":"pecunia-preferences","format_version":1,"theme":"dark","language":"fi-FI"}')
            self.assertEqual(self.preferences(), {"theme": "dark", "language": "fi-FI", "sidebar_collapsed": False})
        # The same file after the language is unregistered: no valid choice, so System; never repaired or rewritten.
        before = self.path.read_bytes(), os.stat(self.path).st_mtime_ns
        self.assertEqual(self.preferences(), {"theme": "dark", "language": "system", "sidebar_collapsed": False})
        self.assertEqual((self.path.read_bytes(), os.stat(self.path).st_mtime_ns), before)

    def test_an_old_short_identifier_is_an_unregistered_language(self):
        # Pre-release preferences saved "it" or "en". They are not aliases: read as System (the theme is kept),
        # never migrated or rewritten; an explicit language must be chosen again once.
        for old in ("it", "en"):
            raw = ('{"format":"pecunia-preferences","format_version":1,"theme":"dark","language":"%s"}' % old).encode()
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_bytes(raw)
            before = os.stat(self.path).st_mtime_ns
            self.assertEqual(self.preferences(), {"theme": "dark", "language": "system", "sidebar_collapsed": False}, old)
            self.assertEqual((self.path.read_bytes(), os.stat(self.path).st_mtime_ns), (raw, before))

    def test_unregistered_or_malformed_languages_are_refused_without_writing(self):
        self.assertEqual(self.preferences(), {"theme": "system", "language": "system", "sidebar_collapsed": False})
        for language in ("it", "en", "fi-FI", "zz-ZZ", "EN-GB", "it-it", " it-IT", "", "it_IT", "../it-IT", None, 1,
                         ["it-IT"]):
            if language in languages.CODES:
                continue
            with self.subTest(language=language), self.assertRaises(StorageError) as caught:
                self.manager.save_public_preferences("light", language)
            self.assertEqual(caught.exception.code, "data.invalid")
        self.assertFalse(self.path.exists())
        self.assertEqual([path.name for path in self.lock.data_dir.iterdir() if ".tmp-" in path.name], [])

    def test_system_is_a_persisted_preference_not_a_registered_locale(self):
        self.assertNotIn("system", languages.CODES)
        result = self.manager.save_public_preferences("dark", "system")
        self.assertEqual(result, {"theme": "dark", "language": "system", "sidebar_collapsed": False})
        before = self.path.read_bytes(), self.path.stat().st_mtime_ns
        self.assertEqual(self.preferences(), result)
        self.assertEqual((self.path.read_bytes(), self.path.stat().st_mtime_ns), before)
        self.assertEqual(json.loads(before[0])["format_version"], 1)

    def test_system_save_failure_preserves_previous_preferences_and_removes_only_own_temporary(self):
        self.manager.save_public_preferences("dark", languages.DEFAULT)
        before = self.path.read_bytes()
        with patch.object(session.os, "replace", side_effect=OSError("Synthetic replace failure")):
            with self.assertRaises(StorageError) as caught:
                self.manager.save_public_preferences("light", "system")
        self.assertEqual(caught.exception.code, "storage.io")
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.preferences(), {"theme": "dark", "language": languages.DEFAULT, "sidebar_collapsed": False})
        self.assertFalse(any(".tmp-" in item.name for item in self.lock.data_dir.iterdir()))

    def test_without_a_saved_choice_the_language_is_system_whatever_the_registry_default(self):
        # The registry default only resolves "system" in the interface when no browser language is registered.
        for default in languages.CODES:
            with patch.object(languages, "DEFAULT", default):
                self.assertEqual(self.preferences(), {"theme": "system", "language": "system", "sidebar_collapsed": False})
        self.assertFalse(self.path.exists(), "reading the defaults never creates the file")


if __name__ == "__main__":
    unittest.main()
