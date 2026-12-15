"""Synthetic files and independent oracles for the browser tests of uploads and downloads."""
import argparse
import json
import sys
import hashlib
import zipfile
from xml.etree import ElementTree
from contextlib import closing
from pecunia import storage
from datetime import datetime
from pathlib import Path
import openpyxl


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("operation")
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    details = json.load(sys.stdin)
    if args.operation == "read-xlsx":
        book = openpyxl.load_workbook(args.path, read_only=True, data_only=False)
        try:
            sheet = book.active
            with zipfile.ZipFile(args.path) as archive:
                hyperlinks = sum(len(ElementTree.fromstring(archive.read(name)).findall(
                    ".//{http://schemas.openxmlformats.org/spreadsheetml/2006/main}hyperlink"))
                    for name in archive.namelist() if name.startswith("xl/worksheets/") and name.endswith(".xml"))
            print(json.dumps({"hyperlinks": hyperlinks, "rows": [[cell.value for cell in row] for row in sheet],
                              "types": [[cell.data_type for cell in row] for row in sheet]}, default=str))
        finally:
            book.close()
    elif args.operation == "make-xlsx":
        book = openpyxl.Workbook()
        sheet = book.active
        sheet.title = " Synthetic sheet "
        sheet.append([" Date ", "Incoming", "Outgoing", "Description", "Currency"])
        sheet.append([datetime(2026, 11, 28), 123.45, None, "Synthetic XLSX Income", "USD"])
        sheet.append([datetime(2026, 11, 28), None, 0.01, "Synthetic XLSX Expense", "USD"])
        book.save(args.path)
        book.close()
    elif args.operation == "make-xlsx-positions":
        # Physical positions: column A and column C stay empty and the headers reach Z, AA and AB.
        book = openpyxl.Workbook()
        sheet = book.active
        sheet.title = "Synthetic positions"
        for row, values in enumerate(details["rows"], 1):
            for column, value in enumerate(values, 1):
                if value is not None:
                    sheet.cell(row, column, value)
        book.save(args.path)
        book.close()
    elif args.operation == "make-xlsx-reinspect":
        book = openpyxl.Workbook()
        for index in range(12):
            sheet = book.active if index == 0 else book.create_sheet()
            sheet.title = "Intro " + str(index)
            for row in range(12):
                sheet.append(["Preliminary " + str(row)])
        sheet = book.create_sheet(" Statement ")
        sheet.append(["PF"])
        sheet.cell(19, 1, "Date")
        for column, value in enumerate(["Amount", "Description", "Currency", "Unused", "Unused"], 2):
            sheet.cell(19, column, value)
        sheet.append([datetime(2026, 11, 26), -12.34, "Synthetic row twenty", "USD"])
        sheet.append([datetime(2026, 11, 27), 20.01, "Synthetic row twenty-one", "USD"])
        if details.get("extraDescription"):
            sheet.cell(19, 7, "Detail")
            sheet.cell(20, 7, "Synthetic detail twenty")
            sheet.cell(21, 7, "Synthetic detail twenty-one")
        if details.get("reordered"):
            # Same exact names, reordered: mapping must follow names, never visual positions.
            sheet.cell(30, 1, "Description")
            for column, value in enumerate(["Currency", "Amount", "Date"], 2):
                sheet.cell(30, column, value)
            sheet.append(["Synthetic reordered", "USD", 1.23, datetime(2026, 11, 28)])
            sheet.cell(40, 1, "Date")
            for column, value in enumerate(["Amount", "Amount", "Description", "Currency"], 2):
                sheet.cell(40, column, value)
        book.save(args.path)
        book.close()
    elif args.operation == "read-backup":
        with zipfile.ZipFile(args.path) as archive:
            names = archive.namelist()
            databases = [name for name in names if name.endswith(".db")]
            assert len(databases) == 1 and len(set(names)) == len(names)
            with archive.open(databases[0]) as reader:
                prefix = reader.read(16)
            with archive.open(databases[0]) as reader:
                digest = hashlib.file_digest(reader, "sha256").hexdigest()
            manifest = json.loads(archive.read("manifest.json"))
            print(json.dumps({"names": names, "database": databases[0], "sha256": digest,
                              "encrypted": prefix != b"SQLite format 3\0", "manifest": manifest}))
    elif args.operation == "read-db":
        owner = storage.TemporaryConnections()
        try:
            with closing(storage.open_database(args.path, details.get("password"), owner=owner)) as connection:
                result = {"revision": storage.read_revision(connection),
                          "integrity": connection.execute("PRAGMA integrity_check").fetchall(),
                          "foreign_keys": connection.execute("PRAGMA foreign_key_check").fetchall(),
                          "copies": connection.execute("SELECT count(*) FROM auto_backup_copies").fetchone()[0]}
                if details.get("snapshot"):
                    result["tables"] = {}
                    for table in ("transactions", "planned", "plan_matches", "products", "product_groups",
                                  "import_batches", "categories", "rules", "import_models"):
                        cursor = connection.execute("SELECT * FROM " + table + " ORDER BY 1")
                        columns = [column[0] for column in cursor.description]
                        result["tables"][table] = [dict(zip(columns, row)) for row in cursor]
                print(json.dumps(result))
        finally:
            owner.finish()
    else:
        raise ValueError("Unknown fixture operation")


if __name__ == "__main__":
    main()
