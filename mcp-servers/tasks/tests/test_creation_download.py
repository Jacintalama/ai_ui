"""Real Office files for the version open in Creations."""
from io import BytesIO
import json
from unittest.mock import AsyncMock

from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from PIL import Image
from pptx import Presentation
import pytest

import creation_page as page
import creations
import routes_creations


@pytest.fixture
def download(monkeypatch):
    app = FastAPI()
    app.include_router(routes_creations.router)
    client = TestClient(app)

    def get(kind, html, data=None, status="ready", owner=True):
        row = {"kind": kind, "title": "Q1 plan", "live_version": 3, "data": data or {}}
        monkeypatch.setattr(creations, "get", AsyncMock(return_value=row if owner else None))
        monkeypatch.setattr(creations, "versions", AsyncMock(return_value=[{"n": 2, "status": status}]))
        fetch = AsyncMock(return_value=html)
        monkeypatch.setattr(creations, "html_of", fetch)
        response = client.get("/creations/example/download?v=2", headers={"X-User-Email": "owner@example.org"})
        if response.is_success:
            fetch.assert_awaited_once_with("example", 2)
        return response
    return get


def test_workbook_contains_current_cells_types_and_formulas(download):
    rows = [["Item", "Cost"], ["Rent", "800"], ["Total", "=SUM(B2:B2)"],
            ["Code", "0012"], ["Discount", "5%"], ["Literal", "'=2+3"],
            ["Formula outside editor", "=NOT_SUPPORTED(B2)"], ["Padded", ""]]
    typed = {"aiui-edit:2": json.dumps({"rows": rows, "rowCount": 10, "columnCount": 3}),
             "aiui-edit:3": '{"rows":[["other version"]]}'}
    response = download("sheet", page.blank("sheet"), typed)
    assert response.status_code == 200
    assert "spreadsheetml.sheet" in response.headers["content-type"]
    assert "attachment" in response.headers["content-disposition"]
    sheet = load_workbook(BytesIO(response.content)).active
    assert (sheet.max_row, sheet.max_column) == (10, 3)
    assert sheet["B2"].value == 800 and sheet["B3"].data_type == "f"
    assert sheet["B3"].value == "=SUM(B2:B2)"
    assert sheet["B4"].value == "0012" and sheet["B5"].value == 0.05
    assert sheet["B6"].data_type == "s" and sheet["B6"].value == "=2+3"
    assert sheet["B7"].data_type == "s"


def test_slide_download_keeps_visuals_order_and_accessible_words(download):
    html = """<html><head><style>.slide{background:#123456;color:white}</style></head><body>
    <section class="slide"><h1>Opening</h1><p>Updated figure</p></section>
    <section class="slide" style="background:#777"><h1>Closing</h1></section></body></html>"""
    response = download("slides", html)
    assert response.status_code == 200
    assert "presentationml.presentation" in response.headers["content-type"]
    deck = Presentation(BytesIO(response.content))
    assert len(deck.slides) == 2
    assert "Updated figure" in deck.slides[0].notes_slide.notes_text_frame.text
    assert "Closing" in deck.slides[1].notes_slide.notes_text_frame.text
    picture = deck.slides[0].shapes[0]
    image = Image.open(BytesIO(picture.image.blob)).convert("RGB")
    assert image.size == (1280, 720) and image.getpixel((1100, 600)) == (18, 52, 86)


def test_download_requires_an_owned_ready_version(download):
    assert download("sheet", "", owner=False).status_code == 404
    assert download("sheet", "", status="making").status_code == 409
    assert download("page", "<html></html>").status_code == 422


def test_existing_html_table_opens_as_editable_rows_and_downloads(download):
    html = """<html><body><table><thead><tr><th>Item</th><th>Cost</th></tr></thead>
    <tbody><tr><td><b>Office</b> rent</td><td>800</td></tr></tbody></table></body></html>"""
    assert page.problem(page.SHEET, html) == ""
    response = download("sheet", html)
    assert response.status_code == 200
    sheet = load_workbook(BytesIO(response.content)).active
    assert list(sheet.values) == [("Item", "Cost"), ("Office rent", 800)]


async def test_model_retries_an_empty_sheet_and_saves_the_populated_result(monkeypatch):
    full = page._page_of("sheet", "Budget", '{"rows":[["Item","Cost"],["Rent","800"]]}')
    model = AsyncMock(side_effect=[page.blank("sheet"), full])
    monkeypatch.setattr(creations, "_ask_model", model)
    write = AsyncMock(return_value=[])
    monkeypatch.setattr(creations, "_run", write)
    await creations.make("example", 1, page.SHEET, "Make the shop budget", "")
    assert model.await_count == 2
    assert write.await_args_list[0].args[1]["h"] == full
