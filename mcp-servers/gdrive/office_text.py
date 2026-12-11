"""The words inside an Excel, Word or PowerPoint file, for a model to read.

`gdrive_read_file` used to hand these back as base64, which no model can
read: asked on 2026-12-11 to make slides from "Creation Test.xlsx", the chat
found the file and answered that it was "a binary Excel file with no
readable text". These formats are zip files of XML, so the standard library
is enough: no new package in the image, and nothing is executed.

A spreadsheet comes back as CSV, one block per sheet. A document or a deck
comes back as its paragraphs, a deck slide by slide.
"""
from __future__ import annotations

import csv
import datetime
import io
import posixpath
import re
import zipfile
import xml.etree.ElementTree as ET

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
_BY_EXT = {".xlsx": XLSX, ".xlsm": XLSX, ".docx": DOCX, ".pptx": PPTX}

#: Past this much unpacked XML it is not read: a small file that unpacks
#: to gigabytes is the oldest trick there is.
MAX_UNPACKED = 60 * 1024 * 1024

_MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_PKG = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"


class Unreadable(Exception):
    """Not a file of this kind, or too big once unpacked."""


def kind_of(mime_type: str, name: str) -> str | None:
    """XLSX, DOCX, PPTX or None. Drive sometimes says octet-stream, so the
    name's ending counts too."""
    if mime_type in (XLSX, DOCX, PPTX):
        return mime_type
    return _BY_EXT.get(posixpath.splitext((name or "").lower())[1])


def text_of(data: bytes, kind: str, limit: int) -> tuple[str, bool]:
    """(text, cut short). Raises Unreadable."""
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise Unreadable("not a valid Office file") from exc
    with z:
        if sum(i.file_size for i in z.infolist()) > MAX_UNPACKED:
            raise Unreadable("too large once unpacked")
        if kind == XLSX:
            text = _sheets(z)
        elif kind == DOCX:
            text = _paragraphs(_xml(z, "word/document.xml"), _W)
        elif kind == PPTX:
            text = _slides(z)
        else:
            raise Unreadable("not an Office file")
    return text[:limit], len(text) > limit


def _xml(z: zipfile.ZipFile, path: str) -> ET.Element:
    try:
        return ET.fromstring(z.read(path))
    except KeyError as exc:
        raise Unreadable("missing " + path) from exc
    except ET.ParseError as exc:
        raise Unreadable("damaged " + path) from exc


# --- spreadsheets -------------------------------------------------------------

def _col(ref: str) -> int:
    """'C7' -> 2."""
    n = 0
    for ch in re.match(r"[A-Z]*", ref or "").group(0):
        n = n * 26 + ord(ch) - 64
    return max(n - 1, 0)


#: Excel's own number formats that show a date or a time.
_DATE_IDS = set(range(14, 23)) | set(range(27, 37)) | {45, 46, 47} | set(range(50, 59))


def _date_styles(z: zipfile.ZipFile) -> set[int]:
    """The cell styles that show a date: Excel keeps a date as a number of
    days, and without this "15 Jan" reads as 46037."""
    if "xl/styles.xml" not in z.namelist():
        return set()
    root = _xml(z, "xl/styles.xml")
    custom = set()
    for f in root.iter(_MAIN + "numFmt"):
        code = re.sub(r'"[^"]*"|\[[^\]]*\]|\\.', "", f.get("formatCode", "").lower())
        if re.search(r"[dy]|h+:|:s", code):
            custom.add(int(f.get("numFmtId", "0")))
    xfs = root.find(_MAIN + "cellXfs")
    return {i for i, xf in enumerate(xfs if xfs is not None else [])
            if int(xf.get("numFmtId", "0")) in _DATE_IDS | custom}


def _as_date(value: str) -> str:
    try:
        days = float(value)
    except ValueError:
        return value
    if not 0 <= days < 2958466:
        return value
    when = datetime.datetime(1899, 12, 30) + datetime.timedelta(days=days)
    if days == int(days):
        return when.strftime("%Y-%m-%d")
    if days < 1:
        return when.strftime("%H:%M")
    return when.strftime("%Y-%m-%d %H:%M")


def _sheets(z: zipfile.ZipFile) -> str:
    dates = _date_styles(z)
    shared: list[str] = []
    if "xl/sharedStrings.xml" in z.namelist():
        for si in _xml(z, "xl/sharedStrings.xml").iter(_MAIN + "si"):
            shared.append("".join(t.text or "" for t in si.iter(_MAIN + "t")))
    book = _xml(z, "xl/workbook.xml")
    rels = {r.get("Id"): r.get("Target", "")
            for r in _xml(z, "xl/_rels/workbook.xml.rels").iter(_PKG + "Relationship")}
    out = []
    for sheet in book.iter(_MAIN + "sheet"):
        target = rels.get(sheet.get(_REL + "id"), "")
        path = target.lstrip("/") if target.startswith("/") else posixpath.normpath("xl/" + target)
        if path not in z.namelist():
            continue
        rows = []
        for row in _xml(z, path).iter(_MAIN + "row"):
            cells: dict[int, str] = {}
            for at, c in enumerate(row.iter(_MAIN + "c")):
                cells[_col(c.get("r")) if c.get("r") else at] = _cell(c, shared, dates)
            if any(v != "" for v in cells.values()):
                width = max(cells) + 1
                rows.append([cells.get(i, "") for i in range(width)])
        buf = io.StringIO()
        csv.writer(buf, lineterminator="\n").writerows(rows)
        out.append("## Sheet: %s\n%s" % (sheet.get("name", "Sheet"), buf.getvalue()))
    return "\n".join(out).strip()


def _cell(c: ET.Element, shared: list[str], dates: set[int]) -> str:
    kind = c.get("t")
    if kind == "inlineStr":
        return "".join(t.text or "" for t in c.iter(_MAIN + "t"))
    v = c.find(_MAIN + "v")
    value = v.text if v is not None and v.text is not None else ""
    if kind == "s":
        try:
            return shared[int(value)]
        except (ValueError, IndexError):
            return ""
    if kind == "b":
        return "TRUE" if value == "1" else "FALSE"
    if value and kind in (None, "n") and c.get("s", "").isdigit() and int(c.get("s")) in dates:
        return _as_date(value)
    return value


# --- documents and decks ------------------------------------------------------

def _paragraphs(root: ET.Element, ns: str) -> str:
    lines = []
    for p in root.iter(ns + "p"):
        line = "".join(t.text or "" for t in p.iter(ns + "t")).strip()
        if line:
            lines.append(line)
    return "\n".join(lines)


def _slides(z: zipfile.ZipFile) -> str:
    names = [n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)]
    names.sort(key=lambda n: int(re.search(r"(\d+)\.xml$", n).group(1)))
    return "\n\n".join("## Slide %d\n%s" % (i, _paragraphs(_xml(z, n), _A))
                       for i, n in enumerate(names, 1)).strip()
