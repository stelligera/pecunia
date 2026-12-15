"""The bank file and import preview of one session, kept in memory between import steps.

The SessionManager holds the engine lock for every call and clears this workspace when the session ends. At most
one uploaded file and one preview exist at a time. A commit uses only the file and the preview stored here: rows or
preview contents sent back by the browser never become financial data.
"""

from __future__ import annotations

import copy
import json
import secrets
from dataclasses import dataclass, field, replace

import sqlcipher3

from pecunia import import_commit, import_inspect, import_mapping, import_preview, settings, storage
from pecunia._validation import check_revision, invalid
from pecunia.storage import StorageError

MODEL_FORMAT = "pecunia-import-templates"
MAX_MODEL_BYTES = 64 * 1024 * 1024
MODEL_REQUIRED_FIELDS = frozenset({
    "name", "columns", "description_headers", "currency_headers", "sheet_names", "header_row",
    "amount_mode", "delimiter", "decimal", "date_format",
})
MODEL_OPTIONAL_FIELDS = frozenset({"id", "product_type"})


@dataclass(frozen=True)
class _UploadedFile:
    id: str
    name: str
    data: bytes = field(repr=False)


@dataclass(frozen=True)
class _Preview:
    id: str
    result: import_preview.ImportDuplicatePreview
    model: settings.ImportModelInput = field(repr=False)


class ImportWorkspace:
    """One session's uploaded file and preview. The caller serializes access (the engine lock)."""

    def __init__(self) -> None:
        self._file: _UploadedFile | None = None
        self._preview: _Preview | None = None

    def clear(self) -> None:
        """Forget the uploaded file and the preview, so nothing can be committed any more."""
        self._preview = None
        self._file = None

    def upload(self, data: bytes, file_name: str) -> str:
        """Replace the active file, but only after the new one has passed the full inspection."""
        import_inspect.inspect_import_file(data, file_name=file_name)
        uploaded = _UploadedFile(secrets.token_hex(32), file_name, data)
        self._preview = None
        self._file = uploaded
        return uploaded.id

    def _require_file(self, file_id: str) -> _UploadedFile:
        if self._file is None or type(file_id) is not str or file_id != self._file.id:
            raise StorageError("data.conflict", "The uploaded file is no longer available.")
        return self._file

    def inspect(self, file_id: str, delimiter: str = "auto", sheet_name: str | None = None,
                header_row: int | None = None) -> import_inspect.ImportInspection:
        uploaded = self._require_file(file_id)
        # Reading the file again with other settings invalidates the preview, even if the reading fails. An unknown
        # file id is refused above, so it cannot invalidate the preview of the current file.
        self._preview = None
        return import_inspect.inspect_import_file(uploaded.data, file_name=uploaded.name, delimiter=delimiter,
                                                 sheet_name=sheet_name, header_row=header_row)

    def preview(self, connection: sqlcipher3.Connection, file_id: str, model: settings.ImportModelInput,
                product_id: str, sheet_name: str | None = None, auto_create_categories: bool = False
                ) -> tuple[str, import_preview.ImportDuplicatePreview]:
        uploaded = self._require_file(file_id)
        # ImportModelInput is frozen, but its dictionaries and lists are mutable.
        # The saved interpretation must remain the one the user actually reviewed.
        self._preview = None
        owned_model = copy.deepcopy(model)
        result = import_preview.preview_import_duplicates(
            connection, uploaded.data, file_name=uploaded.name, model=owned_model,
            product_id=product_id, sheet_name=sheet_name, auto_create_categories=auto_create_categories)
        self._preview = _Preview(secrets.token_hex(32), result, owned_model)
        return self._preview.id, result

    def test(self, connection: sqlcipher3.Connection, file_id: str, model: settings.ImportModelInput,
             sheet_name: str | None = None) -> import_mapping.ModelApplication:
        """Test the whole file without saving, returning at most five interpreted rows."""
        uploaded = self._require_file(file_id)
        currency = connection.execute("SELECT currency_code FROM meta WHERE singleton = 1").fetchone()[0]
        result = import_mapping.apply_import_model(
            uploaded.data, file_name=uploaded.name, model=copy.deepcopy(model),
            profile_currency=currency, sheet_name=sheet_name)
        source_rows = sorted({row.source_row for row in result.candidates}
                             | {issue.source_row for issue in result.row_issues})[:5]
        return replace(result, candidates=tuple(row for row in result.candidates if row.source_row in source_rows),
                       row_issues=tuple(issue for issue in result.row_issues if issue.source_row in source_rows))

    def commit(self, connection: sqlcipher3.Connection, preview_id: str, expected_revision: int,
               rows: list[import_commit.ImportRowChoice], confirm_missing_currency: bool
               ) -> import_commit.ImportCommitResult:
        """Commit the stored preview once. After an uncertain outcome the preview is discarded, never replayed."""
        check_revision(expected_revision)
        preview, uploaded = self._preview, self._file
        if (preview is None or uploaded is None or type(preview_id) is not str or preview_id != preview.id
                or expected_revision != preview.result.revision):
            self._preview = None
            raise StorageError("data.conflict", "The import preview is no longer current.")
        try:
            result = import_commit.commit_import_movements(
                connection, preview.result, uploaded.data, file_name=uploaded.name, model=preview.model,
                product_id=preview.result.product_id, sheet_name=preview.result.application.sheet_name,
                rows=rows, confirm_missing_currency=confirm_missing_currency)
        except StorageError as error:
            if error.code == "data.conflict":
                self._preview = None
            elif error.code in ("internal", "storage.io"):
                self.clear()
            raise
        except BaseException:
            # A driver or connection failure may leave it unknown whether the commit happened. Discard the file and
            # the preview before the SessionManager checks the connection, so the import cannot run twice.
            self.clear()
            raise
        self.clear()
        return result


def model_from_object(value: object, *, current_import: bool = False) -> settings.ImportModelInput:
    """Decode an import model object with exactly the fields the settings expect, without inventing defaults.

    `current_import` admits the amount modes that only the import in progress may use (model test and preview);
    a model to save or export is decoded without it, so those modes are refused there."""
    if type(value) is not dict or not MODEL_REQUIRED_FIELDS <= value.keys() \
            or value.keys() - MODEL_REQUIRED_FIELDS - MODEL_OPTIONAL_FIELDS:
        raise invalid("model", "must contain exactly the supported model fields.")
    for name in ("name", "amount_mode", "delimiter", "decimal", "date_format"):
        if type(value[name]) is not str:
            raise invalid("model", "has an invalid field type.")
    if type(value["columns"]) is not dict or not all(
            type(key) is str and type(header) is str for key, header in value["columns"].items()):
        raise invalid("model.columns", "must map supported column names to text headers.")
    for name in ("description_headers", "currency_headers", "sheet_names"):
        if type(value[name]) is not list or not all(type(text) is str for text in value[name]):
            raise invalid(f"model.{name}", "must be a list of text headers or sheet names.")
    if value["header_row"] is not None and type(value["header_row"]) is not int:
        raise invalid("model.header_row", "must be an integer or null.")
    for name in MODEL_OPTIONAL_FIELDS:
        if value.get(name) is not None and type(value[name]) is not str:
            raise invalid(f"model.{name}", "must be text or null.")
    return validate_models([settings.ImportModelInput(**copy.deepcopy(value))], current_import=current_import)[0]


def validate_models(models: object, *, current_import: bool = False) -> tuple[settings.ImportModelInput, ...]:
    """Return normalized models, validated by the same code that validates them when they are saved (with
    `current_import`, as a model of the import in progress: see `settings._model_definition`)."""
    if not isinstance(models, (list, tuple)) or not models:
        raise invalid("models", "must contain from 1 to 200 import models.")
    checked = settings._check_import_models(copy.deepcopy(models), current_import=current_import)
    return tuple(model for model, _ in checked)


def _portable_model(model: settings.ImportModelInput) -> dict:
    result = {"name": model.name, "columns": model.columns,
              "description_headers": model.description_headers, "currency_headers": model.currency_headers,
              "sheet_names": model.sheet_names, "header_row": model.header_row, "amount_mode": model.amount_mode,
              "delimiter": model.delimiter, "decimal": model.decimal, "date_format": model.date_format}
    if model.product_type is not None:
        result["product_type"] = model.product_type
    return result


def export_models(models: object) -> bytes:
    """Build the portable export file (format version 1). Profile identifiers are not included."""
    portable = [_portable_model(model) for model in validate_models(models)]
    envelope = {"format": MODEL_FORMAT, "format_version": 1, "templates": portable}
    return (json.dumps(envelope, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Repeated JSON field")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise ValueError("Non-finite JSON number")


def import_models(rawbytes: bytes) -> tuple[settings.ImportModelInput, ...]:
    """Read a strict UTF-8 model envelope into memory; no settings are saved."""
    if type(rawbytes) is not bytes or not rawbytes:
        raise invalid("models", "must be non-empty UTF-8 JSON bytes.")
    if len(rawbytes) > MAX_MODEL_BYTES:
        raise invalid("models", "exceeds the maximum model document size.")
    try:
        envelope = json.loads(rawbytes.decode("utf-8"), object_pairs_hook=_unique_object,
                              parse_constant=_reject_constant)
    except (UnicodeError, ValueError, RecursionError):
        raise invalid("models", "must be a valid UTF-8 model document.") from None
    if (type(envelope) is not dict or set(envelope) != {"format", "format_version", "templates"}
            or envelope["format"] != MODEL_FORMAT or type(envelope["format_version"]) is not int
            or envelope["format_version"] != 1 or type(envelope["templates"]) is not list):
        raise invalid("models", "must be a version-one import model envelope.")
    models = []
    if not 1 <= len(envelope["templates"]) <= settings.IMPORT_MODELS_MAX:
        raise invalid("models", "must contain from 1 to 200 import models.")
    for value in envelope["templates"]:
        if type(value) is not dict or "id" in value:
            raise invalid("models", "portable models cannot contain profile identifiers.")
        models.append(model_from_object(value))
    return validate_models(models)
