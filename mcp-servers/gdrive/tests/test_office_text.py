"""Excel, Word and PowerPoint files in Drive are read as words, not base64.

2026-12-11: asked to make slides from "Creation Test.xlsx", the chat found
the file and said it was "a binary Excel file with no readable text".
"""
import io
import zipfile

import pytest

import office_text as ot


def _xlsx() -> bytes:
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sales"
    ws.append(["Month", "Coffee", "Cake", "Open"])
    ws.append(["Jan", 1200, 340.5, True])
    ws.append(["Feb", 1350, None, False])
    ws["F5"] = "far, away"
    second = wb.create_sheet("Staff")
    second.append(["Name", "Role"])
    second.append(["Cara", "Barista"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_a_spreadsheet_is_read_as_csv_one_block_per_sheet():
    text, cut = ot.text_of(_xlsx(), ot.XLSX, 100000)
    assert not cut
    sales, staff = text.split("## Sheet: Staff")
    assert sales.startswith("## Sheet: Sales\n")
    assert "Month,Coffee,Cake,Open\nJan,1200,340.5,TRUE\nFeb,1350,,FALSE\n" in sales
    # A gap is kept as empty cells, and a comma is quoted.
    assert ',,,,,"far, away"' in sales
    assert "Name,Role\nCara,Barista" in staff


def test_a_document_and_a_deck_are_read_as_their_words():
    docx = pytest.importorskip("docx")
    pptx = pytest.importorskip("pptx")
    d = docx.Document()
    d.add_heading("Leave policy", 1)
    d.add_paragraph("Everyone gets 20 days.")
    buf = io.BytesIO()
    d.save(buf)
    text, _ = ot.text_of(buf.getvalue(), ot.DOCX, 100000)
    assert text == "Leave policy\nEveryone gets 20 days."

    deck = pptx.Presentation()
    for title in ("Q1 plan", "Hiring"):
        s = deck.slides.add_slide(deck.slide_layouts[1])
        s.shapes.title.text = title
        s.placeholders[1].text = "Point about " + title
    buf = io.BytesIO()
    deck.save(buf)
    text, _ = ot.text_of(buf.getvalue(), ot.PPTX, 100000)
    assert text == ("## Slide 1\nQ1 plan\nPoint about Q1 plan\n\n"
                    "## Slide 2\nHiring\nPoint about Hiring")


def test_dates_and_times_read_as_dates_not_day_counts():
    openpyxl = pytest.importorskip("openpyxl")
    import datetime
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Day", "Opens", "Shift", "Sold"])
    ws.append([datetime.date(2026, 1, 15), datetime.time(9, 30),
               datetime.datetime(2026, 1, 15, 14, 0), 42])
    ws["A3"] = datetime.date(2026, 2, 1)
    ws["A3"].number_format = "dd mmm yyyy"
    ws["B3"] = 0.5
    ws["B3"].number_format = '0.0"d"'
    buf = io.BytesIO()
    wb.save(buf)
    text, _ = ot.text_of(buf.getvalue(), ot.XLSX, 100000)
    assert "2026-01-15,09:30,2026-01-15 14:00,42" in text
    assert "2026-02-01,0.5" in text


def test_it_is_cut_at_the_limit_and_says_so():
    text, cut = ot.text_of(_xlsx(), ot.XLSX, 20)
    assert cut and len(text) == 20


@pytest.mark.parametrize("mime, name, kind", [
    (ot.XLSX, "x", ot.XLSX),
    ("application/octet-stream", "Creation Test.XLSX", ot.XLSX),
    ("application/octet-stream", "notes.docx", ot.DOCX),
    ("", "deck.pptx", ot.PPTX),
    ("application/pdf", "a.pdf", None),
    ("application/vnd.ms-excel", "old.xls", None),
])
def test_which_files_it_reads(mime, name, kind):
    assert ot.kind_of(mime, name) == kind


def test_not_a_zip_is_unreadable():
    with pytest.raises(ot.Unreadable):
        ot.text_of(b"not a zip at all", ot.XLSX, 100)


def test_a_file_that_unpacks_to_too_much_is_not_read(monkeypatch):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("xl/workbook.xml", b"<a/>" + b" " * 5000)
    monkeypatch.setattr(ot, "MAX_UNPACKED", 1000)
    with pytest.raises(ot.Unreadable, match="too large"):
        ot.text_of(buf.getvalue(), ot.XLSX, 100)


def test_a_damaged_file_is_unreadable_not_a_crash():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", b"<w:document")
    with pytest.raises(ot.Unreadable, match="damaged"):
        ot.text_of(buf.getvalue(), ot.DOCX, 100)


async def test_the_drive_reader_answers_with_the_words(monkeypatch):
    import httpx
    import main

    data = _xlsx()

    async def token(email):
        return "tok"

    async def meta(token, path, params=None):
        return {"mimeType": ot.XLSX, "name": "Creation Test.xlsx", "size": str(len(data))}

    real = httpx.AsyncClient
    monkeypatch.setattr(main, "get_valid_token", token)
    monkeypatch.setattr(main, "drive_request", meta)
    monkeypatch.setattr(main.httpx, "AsyncClient", lambda *a, **k: real(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, content=data))))

    class Req:
        headers = {"X-User-Email": "ana@example.com"}
        query_params = {}
    monkeypatch.setattr(main, "get_user_email", lambda request: "ana@example.com")
    got = await main.read_file(main.ReadFileInput(file_id="abc"), Req())
    assert got["file_type"] == "csv" and "base64" not in got
    assert "Jan,1200,340.5,TRUE" in got["content"] and got["truncated"] is False
