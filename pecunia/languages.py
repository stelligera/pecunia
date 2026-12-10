"""The registered interface languages and their catalogues: one manifest, read by the engine and by the GUI.

`web/locales/languages.json` is the only list of languages. It is a static, immutable resource of the
distribution, read once when this module is imported (a change needs a restart). The GUI fetches it before its
catalogues; the engine reads it here for preference values (`session`), the catalogue files served (`api`) and
the export languages and texts (`exports`). Nothing scans a folder: an unregistered catalogue is never served.

    {"default": "it-IT",                  the language used when no valid preference is saved
     "fallback": ["en-GB", "it-IT"],      tried in this order after the shown language when one of its texts is
                                          missing or incomplete; also the order used to pick a variant for a
                                          browser language (see web/i18n.js)
     "languages": [{"code": "en-GB", "name": "English", "xlsx_date_format": "yyyy-mm-dd"}, ...]}
                                          selector order; `name` in the language itself and distinct for every
                                          entry; `xlsx_date_format` is the numeric Excel date format of the export

`code` is the language identifier everywhere (preferences, `lang`, file name `web/locales/<code>.json`, export).
It is a BCP 47 language-region tag in canonical case (it-IT, en-GB, de-CH). Two variants of one language are two
entries. Python checks the structure only; whether the browser's Intl really supports a tag with the number and
date conventions Pecunia parses is checked by `languageRegistry` in web/i18n.js, run by `scripts/dev.ps1 check`
(tests/test_frontend.cjs) and at every GUI start. Python has no Intl and never formats with these locales.

Adding a compatible language: one entry here and `web/locales/<code>.json` with every key (export texts
included); then `scripts/dev.ps1 check` and a restart. No source file changes.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

LOCALES = Path(__file__).resolve().parent.parent / "web" / "locales"
MANIFEST = LOCALES / "languages.json"
MANIFEST_LIMIT = 65_536  # bytes; the real file is a few hundred
CATALOG_LIMIT = 1_048_576  # bytes; a real catalogue is about 75 KB

# Language-region only, canonical case: 2-3 lowercase letters, a hyphen, 2 uppercase letters. Scripts, variants
# and numeric regions are refused until a registered language needs them and has been tested with them.
_TAG = re.compile(r"[a-z]{2,3}-[A-Z]{2}")
_NAME_FORBIDDEN = re.compile(r"[\x00-\x1f\x7f<>{}]")  # the GUI refuses the same characters in a text
# Numeric day, month and four-digit year, each once, with one separator: dd/mm/yyyy, yyyy-mm-dd, dd.mm.yyyy.
XLSX_DATE_FORMAT = re.compile(r"(?=.*dd)(?=.*mm)(?=.*yyyy)(dd|mm|yyyy)([./-])(dd|mm|yyyy)\2(dd|mm|yyyy)")


@dataclass(frozen=True)
class Language:
    code: str  # BCP 47 tag, e.g. "it-IT"
    name: str
    xlsx_date_format: str


@dataclass(frozen=True)
class Registry:
    languages: tuple[Language, ...]
    default: str
    fallback: tuple[str, ...]

    @property
    def codes(self) -> tuple[str, ...]:
        return tuple(language.code for language in self.languages)

    def language(self, code: str) -> Language:
        return next(language for language in self.languages if language.code == code)


def read_json(path: Path, limit: int) -> object:
    """Strict JSON of a local resource: size limit, UTF-8, no duplicate key, no NaN/Infinity. ValueError (or
    OSError when the file cannot be read); never a guessed value."""
    raw = path.read_bytes()
    if len(raw) > limit:
        raise ValueError(f"{path.name} is too large.")

    def unique(pairs):
        keys = [key for key, _value in pairs]
        if len(set(keys)) != len(keys):
            raise ValueError(f"{path.name} has a duplicate key.")
        return dict(pairs)

    def no_constant(_value):
        raise ValueError(f"{path.name} has a non-JSON number.")

    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=no_constant)
    except UnicodeDecodeError:
        raise ValueError(f"{path.name} is not UTF-8.") from None


def load(path: Path = MANIFEST) -> Registry:
    """Read and validate a manifest. A damaged manifest is a defect of the distribution: ValueError, never a
    guessed language list."""
    return parse(read_json(path, MANIFEST_LIMIT))


def parse(data: object) -> Registry:
    """Validate the manifest structure: exact fields, canonical unique tags, distinct names, default, fallback."""
    if not isinstance(data, dict) or set(data) != {"default", "fallback", "languages"}:
        raise ValueError("languages.json must have exactly default, fallback and languages.")
    entries = data["languages"]
    if not isinstance(entries, list) or not entries:
        raise ValueError("languages.json must register at least one language.")
    languages = []
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {"code", "name", "xlsx_date_format"}:
            raise ValueError("Each language must have exactly code, name and xlsx_date_format.")
        code, name, date_format = entry["code"], entry["name"], entry["xlsx_date_format"]
        if not isinstance(code, str) or not _TAG.fullmatch(code):
            raise ValueError("A language code must be a language-region tag such as it-IT.")
        if not isinstance(name, str) or not name or name != name.strip() or _NAME_FORBIDDEN.search(name):
            raise ValueError(f"The name of {code} must be a plain text.")
        if not isinstance(date_format, str) or not XLSX_DATE_FORMAT.fullmatch(date_format):
            raise ValueError(f"The xlsx_date_format of {code} must be a numeric day, month and year format.")
        languages.append(Language(code, name, date_format))
    codes = [language.code for language in languages]
    if len(set(codes)) != len(codes):
        raise ValueError("A language code is registered twice.")
    # Two variants of one language (en-GB, en-US) must be told apart in the selector.
    if len({language.name for language in languages}) != len(languages):
        raise ValueError("Two languages have the same name.")
    default, fallback = data["default"], data["fallback"]
    if not isinstance(default, str) or default not in codes:
        raise ValueError("The default language must be registered.")
    if (not isinstance(fallback, list) or not fallback
            or not all(isinstance(code, str) and code in codes for code in fallback)
            or len(set(fallback)) != len(fallback)):
        raise ValueError("The fallback must list distinct registered languages.")
    return Registry(tuple(languages), default, tuple(fallback))


def read_catalog(code: str) -> dict:
    """The catalogue of a REGISTERED language, read strictly (see read_json). The path is built only from a
    registered tag, never from a request value. ValueError/OSError when it is missing or damaged."""
    if code not in CODES:
        raise ValueError("Unregistered language.")
    catalog = read_json(LOCALES / (code + ".json"), CATALOG_LIMIT)
    if not isinstance(catalog, dict):
        raise ValueError(f"{code}.json must be an object.")
    return catalog


REGISTRY = load()
CODES = REGISTRY.codes
DEFAULT = REGISTRY.default
