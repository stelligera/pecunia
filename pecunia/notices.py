"""Licence texts shown by the About dialog, read offline from a fixed list of files.

The list names each document explicitly; nothing is found by searching folders and no path comes from a request.
Pecunia's own licence and the notices of the fonts and icons live in the source tree (and in `_internal` of a
packaged build, at the same relative places). The notices of the Python runtime and of the runtime packages are read
from where they are installed: `LICENSE.txt` of the interpreter and each package's own metadata folder, found with
`importlib.metadata`. A document that is not present in this copy is reported as missing, never invented.
"""

from __future__ import annotations

import os
import stat
import sys
from importlib import metadata
from pathlib import Path

DOCUMENT_LIMIT = 256 * 1024
_ROOT = Path(__file__).resolve().parent.parent

# (identifier, title, source). A source is ("file", relative path from the application root), ("python", None) for
# the interpreter's licence or ("package", (distribution name, file inside its metadata folder)).
DOCUMENTS = (
    ("pecunia", "Pecunia — GNU General Public License v3.0 or later", ("file", "LICENSE")),
    ("python", "Python", ("python", None)),
    ("sqlcipher3", "sqlcipher3", ("package", ("sqlcipher3", "licenses/LICENSE"))),
    ("sqlcipher", "SQLCipher", ("package", ("sqlcipher3", "licenses/SQLCIPHER-LICENSE.md"))),
    ("sqlite", "SQLite", ("package", ("sqlcipher3", "licenses/SQLITE-PUBLIC-DOMAIN.txt"))),
    ("openssl", "OpenSSL", ("package", ("sqlcipher3", "licenses/OPENSSL-LICENSE.txt"))),
    ("sqlcipher3-build", "sqlcipher3 build for Pecunia", ("package", ("sqlcipher3", "licenses/PECUNIA-BUILD.txt"))),
    ("openpyxl", "openpyxl", ("package", ("openpyxl", "LICENCE.rst"))),
    ("et-xmlfile", "et_xmlfile", ("package", ("et_xmlfile", "LICENCE.rst"))),
    ("et-xmlfile-python", "et_xmlfile - Python licence", ("package", ("et_xmlfile", "LICENCE.python"))),
    ("et-xmlfile-authors", "et_xmlfile - authors", ("package", ("et_xmlfile", "AUTHORS.txt"))),
    ("defusedxml", "defusedxml", ("package", ("defusedxml", "LICENSE"))),
    ("xlsxwriter", "XlsxWriter", ("package", ("xlsxwriter", "licenses/LICENSE.txt"))),
    ("fonts-and-icons", "Fonts and icons", ("file", "licenses/README.md")),
    ("inter", "Inter - SIL Open Font License 1.1", ("file", "licenses/Inter-OFL-1.1.txt")),
    ("literata", "Literata - SIL Open Font License 1.1", ("file", "licenses/Literata-OFL-1.1.txt")),
    ("remix-icon", "Remix Icon - Apache License 2.0", ("file", "licenses/RemixIcon-4.6.0-Apache-2.0.txt")),
    ("issigtool", "ISSigTool (Inno Setup) - Inno Setup License", ("file", "issigtool/license.txt")),
)


def documents() -> list[dict]:
    """The listed documents present in this copy, in list order. A missing one is left out, never replaced."""
    found = ((identifier, title, _read(source)) for identifier, title, source in DOCUMENTS)
    return [{"id": identifier, "title": title, "text": text} for identifier, title, text in found if text is not None]


def _read(source) -> str | None:
    kind, value = source
    try:
        if kind == "file":
            return _read_file(_ROOT / value)
        if kind == "python":
            # A packaged build keeps the interpreter's licence in licenses/python (scripts/pecunia.spec).
            packaged = _ROOT / "licenses" / "python" / "LICENSE.txt"
            return _read_file(packaged if getattr(sys, "frozen", False) else Path(sys.base_prefix) / "LICENSE.txt")
        name, relative = value
        # read_text reads inside the package's own metadata folder; None when the file is not there.
        text = metadata.distribution(name).read_text(relative)
        return text.replace("\r\n", "\n") if text is not None and len(text) <= DOCUMENT_LIMIT else None
    except (OSError, UnicodeError, metadata.PackageNotFoundError):
        return None


def _read_file(path: Path) -> str | None:
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_size > DOCUMENT_LIMIT:
        return None
    with open(path, "rb") as file:
        raw = file.read(DOCUMENT_LIMIT + 1)
    if len(raw) > DOCUMENT_LIMIT:
        return None
    return raw.decode("utf-8").replace("\r\n", "\n")
