"""Check the root repository and schema version with one synthetic encrypted database."""

from contextlib import closing
import json
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def check_schema_version() -> None:
    from pecunia import storage

    if storage.SCHEMA_VERSION != 1:
        raise RuntimeError("SCHEMA_VERSION must remain 1.")
    with tempfile.TemporaryDirectory(prefix="pecunia-repository-check-") as directory:
        owner = storage.TemporaryConnections()
        path = Path(directory) / "synthetic.db"
        password = secrets.token_hex(16)
        storage.create_database(path, password, "EUR", owner=owner)
        with closing(storage.open_database(path, password, owner=owner)) as connection:
            if connection.execute("PRAGMA user_version").fetchone() != (1,):
                raise RuntimeError("PRAGMA user_version must remain 1.")
        owner.finish()


def crlf_violations(eol_listing: str) -> list[str]:
    """Paths whose Git attribute is eol=lf but whose working file contains CRLF (`git ls-files --eol` lines).

    Each line is "i/<index> w/<working> attr/<attributes><TAB><path>". Files without the eol=lf attribute
    (legacy, historical, license texts, byte-sensitive fixtures) are not judged here.
    """
    violations = []
    for line in eol_listing.splitlines():
        info, _, path = line.partition("\t")
        fields = info.split()
        if "eol=lf" in info and len(fields) >= 2 and fields[1] in ("w/crlf", "w/mixed"):
            violations.append(path)
    return violations


def unique_object(path: str, pairs: list[tuple[str, object]]) -> dict[str, object]:
    keys = [key for key, _value in pairs]
    if len(set(keys)) != len(keys):
        raise RuntimeError(f"Duplicate JSON key in {path}.")
    return dict(pairs)


def check_languages() -> list[str]:
    """The language registry is valid; web/locales holds exactly it and one catalogue per registered code (no
    unregistered or synthetic catalogue is distributed); every registered tag has catalogue export texts
    (exports.xlsx.*) the engine accepts. Returns the catalogue paths, for the duplicate-key check. Key parity,
    placeholders and real Intl support of every registered locale: tests/test_frontend.cjs (also run by check)."""
    from pecunia import exports, languages

    registry = languages.load()
    expected = {"languages.json", *(code + ".json" for code in registry.codes)}
    present = {path.name for path in (ROOT / "web" / "locales").iterdir()}
    if present != expected:
        raise RuntimeError("web/locales must hold exactly the registry and the registered catalogues: "
                           + ", ".join(sorted(present ^ expected)))
    for code in registry.codes:
        problems = exports.export_text_problems(code)
        if problems:
            raise RuntimeError(f"Export texts of {code} are incomplete: {', '.join(problems)}.")
    return ["web/locales/" + name for name in sorted(expected)]


def main() -> None:
    paths = subprocess.check_output(
        ["git", "--no-optional-locks", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT,
    ).decode("utf-8").split("\0")
    forbidden = re.compile(
        r"(^data/|\.(?:sqlite3?|db)(?:-[^/]+)?$|\.(?:csv|xlsx|zip|log|pecunia)$|"
        r"(^|/)(?:\.env(?:\.|$)|instance\.(?:json|lock)$))", re.I,
    )
    if any(forbidden.search(path) for path in paths):
        raise RuntimeError("Operational data are tracked or are missing an ignore rule.")
    check_schema_version()
    for path in (*check_languages(), "package.json", "package-lock.json"):
        # json.loads keeps the last of two equal keys; a duplicate would hide a translation.
        json.loads((ROOT / path).read_text(encoding="utf-8"), object_pairs_hook=lambda pairs: unique_object(path, pairs))
    subprocess.run(["git", "--no-optional-locks", "diff", "--check"], cwd=ROOT, check=True)
    listing = subprocess.check_output(["git", "--no-optional-locks", "ls-files", "--eol"], cwd=ROOT).decode("utf-8")
    violations = crlf_violations(listing)
    if violations:
        raise RuntimeError("CRLF in LF files (see .gitattributes): " + ", ".join(violations[:10]))
    print("Data exclusions, encrypted schema version, language registry, JSON, whitespace and LF line endings: OK")


if __name__ == "__main__":
    main()
