"""Download the selected Creations version as an Office document."""
from __future__ import annotations

import asyncio
from io import BytesIO
import json
import math
import re

import creation_page as page


FORMATS = {
    page.SLIDES: ("pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation"),
    page.SHEET: ("xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
}
_RENDER_SLOT = asyncio.Semaphore(1)
_FORMULA_TOKEN = re.compile(
    r'"(?:[^"]|"")*"|\$?[A-Z]\$?\d+\b|\d*\.?\d+(?:E[+-]?\d+)?|[A-Z]+|[-+*/^&=<>()%,:;\s]',
    re.I | re.ASCII,
)
_NAMES = set("SUM AVERAGE MIN MAX COUNT COUNTA ROUND ABS IF SUMIF COUNTIF TRUE FALSE".split())
_NUMBER = re.compile(
    r"(-?)([$₱€£]?)(-?)(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?([eE][+-]?\d+)?(%)?"
)
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def _formula(text: str) -> str | None:
    """Export only expressions in the editor's formula vocabulary."""
    pos = 1
    tokens = ["="]
    while pos < len(text):
        match = _FORMULA_TOKEN.match(text, pos)
        if not match:
            return None
        token = match.group()
        if token.isalpha() and token.upper() not in _NAMES:
            return None
        tokens.append("," if token == ";" else token)
        pos = match.end()
    return "".join(tokens) if len(tokens) > 1 else None


def _write_cell(cell, raw):
    text = _CONTROL.sub("\ufffd", str(raw))
    if len(text) > 32767:
        raise ValueError("A cell exceeds Excel's limit of 32,767 characters.")
    if text.startswith("="):
        formula = _formula(text)
        if formula:
            cell.value = formula
            return
    match = _NUMBER.fullmatch(text.strip())
    if match:
        sign, currency, negative, whole, decimal, exponent, percent = match.groups()
        digits = whole.replace(",", "")
        # Excel keeps only 15 significant digits. Preserve identifiers verbatim.
        leading_zero = len(digits) > 1 and digits.startswith("0")
        if not leading_zero and len(digits + (decimal or "")[1:]) <= 15:
            number = float(digits + (decimal or "") + (exponent or ""))
            if math.isfinite(number):
                cell.value = (-number if bool(sign) != bool(negative) else number) / (100 if percent else 1)
                if percent:
                    places = "." + "0" * (len(decimal) - 1) if decimal else ""
                    cell.number_format = "0" + places + "%"
                elif currency:
                    cell.number_format = '"%s"#,##0.00' % currency
                return
    cell.value = text[1:] if text.startswith("'") else text
    cell.data_type = "s"


def workbook(html: str, title: str) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    content = page._content(page.SHEET, html)
    if not content:
        raise ValueError("This version has no readable spreadsheet.")
    data = json.loads(content)
    book = Workbook()
    book.properties.title = _CONTROL.sub("", title)
    sheet = book.active
    rows = data["rows"][:1000]
    for r, row in enumerate(rows, 1):
        for c, raw in enumerate(row[:26], 1):
            if raw is None or raw == "":
                continue
            cell = sheet.cell(r, c)
            _write_cell(cell, raw)
            if r == 1:
                cell.font = Font(bold=True)
            col = sheet.column_dimensions[get_column_letter(c)]
            width = len(str(raw)) if cell.data_type != "f" else 12
            col.width = min(48, max(col.width, width + 2))
    # An explicitly added blank row or column must also exist in the file.
    height = max(1, len(rows), data.get("rowCount", 1))
    width = max(data.get("columnCount", 1), min(26, max((len(r) for r in rows), default=1)))
    corner = sheet.cell(height, width)
    if corner.value is None:
        corner.value = ""
    output = BytesIO()
    book.save(output)
    return output.getvalue()


async def presentation(html: str, title: str) -> bytes:
    """Capture each slide through the same player used by the browser."""
    from lxml import html as markup
    from playwright.async_api import async_playwright
    from pptx import Presentation
    from pptx.util import Inches

    # The browser never runs the creation's scripts. Remove navigation and
    # nested documents before it sees the HTML, including meta refresh.
    document = markup.document_fromstring(html)
    markup.etree.strip_elements(document, "script", "iframe", "frame", "object", "embed",
                                "meta", "base", "link", with_tail=False)
    static = markup.tostring(document, encoding="unicode", method="html")
    deck = Presentation()
    deck.core_properties.title = _CONTROL.sub("", title)
    deck.slide_width, deck.slide_height = Inches(40 / 3), Inches(7.5)
    async with _RENDER_SLOT, async_playwright() as pw:
        browser = await pw.chromium.launch()
        try:
            context = await browser.new_context(viewport={"width": 1280, "height": 720},
                                                java_script_enabled=False, offline=True,
                                                service_workers="block", reduced_motion="reduce")
            await context.route("**/*", lambda route: route.abort())
            tab = await context.new_page()
            await tab.set_content(page.wrap(page.SLIDES, static, {}), wait_until="domcontentloaded")
            count = await tab.locator("section.slide").count()
            if not 1 <= count <= 80:
                raise ValueError("A PowerPoint download supports 1 to 80 slides.")
            # Playwright runs this one trusted script even with site JS disabled.
            show = await tab.evaluate_handle("() => " + page.PLAYER_SCRIPT)
            await tab.evaluate("document.getElementById('aiui-deck').style.setProperty('display','none','important')")
            total = 0
            for index in range(count):
                if index:
                    await show.evaluate("(selectSlide, index) => selectSlide(index)", index)
                visible = tab.locator("body > section.slide[data-on]")
                words = (await visible.inner_text())[:30000]
                image = await tab.screenshot(animations="disabled", timeout=10000)
                total += len(image)
                if total > 32 * 1024 * 1024:
                    raise ValueError("This deck exceeds the 32 MB PowerPoint download limit.")
                slide = deck.slides.add_slide(deck.slide_layouts[6])
                picture = slide.shapes.add_picture(BytesIO(image), 0, 0, deck.slide_width, deck.slide_height)
                picture.name = (words.splitlines() or [f"Slide {index + 1}"])[0][:200]
                picture._element.nvPicPr.cNvPr.set("descr", words[:2048])
                slide.notes_slide.notes_text_frame.text = words
        finally:
            await browser.close()
    output = BytesIO()
    deck.save(output)
    return output.getvalue()
