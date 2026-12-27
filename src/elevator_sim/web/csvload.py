"""Validate request CSV text uploaded from the page and explain what is wrong with it."""

from __future__ import annotations

import csv
import io
import re

from ..contract import BuildingSpec, ContractError, Request, validate_request
from ..io_formats import REQUEST_HEADER, parse_requests

MAX_CSV_BYTES = 1_000_000
_NAME = "file"
_HINTS = (
    ("header must be", f"The first line must be exactly {','.join(REQUEST_HEADER)}"),
    ("whole floor number", "Floors are whole numbers such as 0 or 3, without a decimal point."),
    ("different floors", "Change src or dst of this row."),
    ("duplicate request_id", "Give every request its own request_id."),
    ("floor outside", "Use floors that exist in this building."),
    ("no elevator serves", "Pick two floors that one elevator serves, or start with another building (-b)."),
    ("must be sorted", "Sort the rows by time_s, then by request_id."),
)


class CsvError(ValueError):
    """An unusable requests file: ``line`` (when known) and a ``hint`` telling how to fix it."""

    def __init__(self, message: str, line: int | None = None, hint: str = ""):
        super().__init__(message)
        self.line = line
        self.hint = hint or next((h for key, h in _HINTS if key in message),
                                 "Each row needs a text id, a time in seconds and two whole floor numbers.")


def parse_csv(text: str, building: BuildingSpec) -> list[Request]:
    """Contract validation of an uploaded file, including that some elevator can serve every row."""
    text = text.removeprefix("\ufeff")
    if len(text.encode("utf-8", errors="replace")) > MAX_CSV_BYTES:
        raise CsvError("The file is larger than 1 MB.", hint="Split it into smaller files.")
    if "\ufffd" in text or "\0" in text:
        raise CsvError("The file is not UTF-8 text.", hint="Save it as CSV with UTF-8 encoding.")
    try:
        requests = parse_requests(io.StringIO(text, newline=""), _NAME, building.floors)
        for line, request in enumerate(requests, start=2):
            try:
                validate_request(request, building)
            except ContractError as exc:
                raise ContractError(f"{_NAME}:{line}: {exc}") from exc
    except (ContractError, csv.Error) as exc:
        match = re.match(rf"{_NAME}(?::(\d+))?: (.*)", str(exc), re.DOTALL)
        line = int(match[1]) if match and match[1] else None
        message = match[2] if match else str(exc)
        raise CsvError(message, line if line else (1 if "header" in message else None)) from exc
    if not requests:
        raise CsvError("The file has a header but no requests.", hint="Add at least one row under the header.")
    return requests
