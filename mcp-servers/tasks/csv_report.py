"""Turn a bounded CSV upload into row counts for the Creations report renderer."""
from __future__ import annotations

import csv
import io
import re
from collections import Counter
from decimal import Decimal
from itertools import islice
from pathlib import PureWindowsPath

from creation_reports import Breakdown, Report

MAX_BYTES = 2 * 1024 * 1024
MAX_ROWS = 20_000
MAX_COLUMNS = 100
MAX_BARS = 6
_NUMBER = re.compile(r"[+-]?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?\Z")


def _delimiter(text: str) -> str:
    # Header punctuation is ambiguous. Prefer a separator that also fits
    # the first few complete records, including quoted multi-line records.
    scores = {}
    for delimiter in (",", ";", "\t"):
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
        records = (row for row in reader if row)
        width = matching = 0
        try:
            width = len(next(records, []))
            matching = sum(len(row) == width for row in islice(records, 8))
        except csv.Error:
            pass  # The main reader reports malformed records with their line number.
        scores[delimiter] = (width > 1, matching, width)
    return max(scores, key=scores.get)


def _numeric_counts(values: Counter) -> list[tuple[str, int]]:
    """Adjacent intervals across the observed distinct values, with exact row counts."""
    counts = Counter()
    for value, count in values.items():
        if not value:
            continue
        if len(value) > 40 or not _NUMBER.fullmatch(value):
            return []
        counts[Decimal(value)] += count
    sorted_values = sorted(counts)
    if not sorted_values:
        return []
    slots = min(MAX_BARS - int("" in values), len(sorted_values))
    bars = []
    for i in range(slots):
        group = sorted_values[i * len(sorted_values) // slots:(i + 1) * len(sorted_values) // slots]
        label = str(group[0]) if len(group) == 1 else f"{group[0]} to {group[-1]}"
        bars.append((label, sum(counts[number] for number in group)))
    return bars


def _breakdown(header: str, values: Counter) -> Breakdown:
    bars = _numeric_counts(values)
    if not bars:
        # Free-text fields with long entries are better summarized by completeness.
        if any(len(value) > 100 for value in values):
            return Breakdown(header, [("Filled", sum(values.values()) - values[""]),
                                      ("Blank", values[""])])
        categories = [(key, n) for key, n in values.most_common() if key]
        slots = MAX_BARS - int("" in values)
        bars = categories[:slots]
        if len(categories) > slots:
            bars = categories[:slots - 1]
            rest = categories[slots - 1:]
            label = f"Other ({len(rest)} categories)"
            while label in values:
                label += "*"
            bars.append((label, sum(n for _, n in rest)))
    if "" in values:
        label = "(blank)"
        while label in values:
            label += "*"
        bars.append((label, values[""]))
    return Breakdown(header, bars)


def build_csv_report(raw: bytes, filename: str) -> Report:
    if len(raw) > MAX_BYTES:
        raise ValueError("Choose a CSV file of 2 MiB or less.")
    try:
        encoding = "utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
        text = raw.decode(encoding)
    except UnicodeError as exc:
        raise ValueError("Save the CSV as UTF-8 and upload it again.") from exc
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", text):
        raise ValueError("Upload a text CSV file.")
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=_delimiter(text), strict=True)
    try:
        headers = next((row for row in reader if row), [])
        if not headers or not any(cell.strip() for cell in headers):
            raise ValueError("The CSV needs a header row with column names.")
        if len(headers) > MAX_COLUMNS or any(len(cell) > 120 for cell in headers):
            raise ValueError("Use at most 100 columns and column names of up to 120 characters.")
        counts = [Counter() for _ in headers]
        total = 0
        for row in reader:
            if not row:
                continue
            if len(row) != len(headers):
                raise ValueError(f"CSV line {reader.line_num} has {len(row)} fields. "
                                 f"The header has {len(headers)}.")
            total += 1
            if total > MAX_ROWS:
                raise ValueError("Choose a CSV with up to 20,000 data rows.")
            for column, value in zip(counts, row):
                column[value.strip()] += 1
    except csv.Error as exc:
        raise ValueError(f"CSV line {reader.line_num} could not be read. "
                         "Check the quoting and field lengths.") from exc
    if not total:
        raise ValueError("The CSV needs at least one data row after the header.")

    # Prefer columns with repeated values over unique identifiers and free text.
    selected = sorted(range(len(headers)), key=lambda i: (
        len(counts[i]) == 1, len(counts[i]), i))[:3]
    names = [h.strip() or f"Column {i + 1}" for i, h in enumerate(headers)]
    breakdowns = []
    for i in selected:
        name = names[i]
        if names.count(name) > 1:
            name = f"{name} (column {i + 1})"
        breakdowns.append(_breakdown(name, counts[i]))
    source = PureWindowsPath(filename).name
    source = "".join(c for c in source if c.isprintable()).strip()[:150] or "Uploaded CSV"
    title = PureWindowsPath(source).stem + " report"
    columns = "column" if len(headers) == 1 else "columns"
    rows = "row" if total == 1 else "rows"
    return Report(title=title, source=source, total=total, unit="Rows", breakdowns=breakdowns,
                  note=f"Charts cover {len(selected)} of {len(headers)} {columns} and all "
                       f"{total:,} {rows}. Numeric ranges and grouped categories show row counts.")
