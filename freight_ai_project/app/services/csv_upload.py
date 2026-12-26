"""Strict CSV input validation shared by upload/import endpoints."""
import csv
from io import StringIO
from pathlib import Path

from fastapi import HTTPException, UploadFile


async def read_validated_csv(
    file: UploadFile,
    *,
    allowed_columns: set[str],
    required_columns: set[str] | None = None,
    require_any_columns: set[str] | None = None,
) -> tuple[list[str], list[dict[str, str | None]]]:
    """Read UTF-8 CSV, rejecting wrong file types, malformed headers and unknown columns."""
    if Path(file.filename or "").suffix.casefold() != ".csv":
        raise HTTPException(415, "This endpoint requires a .csv file.")
    raw = await file.read()
    if not raw:
        raise HTTPException(422, "Uploaded CSV is empty.")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise HTTPException(422, "CSV must be UTF-8 encoded.") from exc

    try:
        reader = csv.DictReader(StringIO(text), strict=True)
        headers = [header.strip().casefold() if header else "" for header in (reader.fieldnames or [])]
        if not headers or any(not header for header in headers):
            raise HTTPException(422, "CSV must have a non-empty header row.")
        if len(headers) != len(set(headers)):
            raise HTTPException(422, "CSV contains duplicate column names.")
        allowed = {column.casefold() for column in allowed_columns}
        unknown = sorted(set(headers) - allowed)
        if unknown:
            raise HTTPException(422, f"CSV contains unsupported columns: {unknown}")
        missing = sorted({column.casefold() for column in (required_columns or set())} - set(headers))
        if missing:
            raise HTTPException(422, f"CSV is missing required columns: {missing}")
        if require_any_columns and not set(headers).intersection({c.casefold() for c in require_any_columns}):
            raise HTTPException(422, "CSV does not contain any recognized shipment columns.")

        reader.fieldnames = headers
        rows = []
        for row_number, row in enumerate(reader, start=2):
            if None in row:
                raise HTTPException(422, f"CSV row {row_number} has more values than the header.")
            normalized = {str(key).casefold(): value for key, value in row.items()}
            if any(value is not None and str(value).strip() for value in normalized.values()):
                rows.append(normalized)
    except csv.Error as exc:
        raise HTTPException(422, f"CSV structure is invalid: {exc}") from exc

    if not rows:
        raise HTTPException(422, "CSV must contain at least one data row.")
    await file.seek(0)
    return headers, rows
