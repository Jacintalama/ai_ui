"""Check PDF page rendering in Chromium after running provision_pdfjs.sh."""
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import os
from pathlib import Path
from threading import Thread

from playwright.sync_api import sync_playwright
from reportlab.pdfgen.canvas import Canvas


def test_pdf_highlight_opens_the_cited_page_and_the_correct_occurrence():
    static = Path(__file__).resolve().parents[1] / "mcp-servers/tasks/static"
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=static))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    data = BytesIO()
    pdf = Canvas(data, pagesize=(400, 440))
    pdf.drawString(30, 380, "Page one")
    pdf.showPage()
    pdf.drawString(30, 390, "Staff: badge required.")
    pdf.drawString(30, 190, "Visitors: badge required.")
    pdf.save()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel=os.environ.get("PW_CHANNEL") or None)
            page = browser.new_page()
            page.goto(f"http://127.0.0.1:{server.server_port}/")
            page.evaluate("""async bytes => {
                document.body.innerHTML = '<div id="preview" style="width:400px"></div>';
                const {renderCitationPage} = await import('/agent-citation-pdf.mjs');
                await renderCitationPage(document.querySelector('#preview'),
                    new Uint8Array(bytes).buffer, 2, 'badge required.',
                    {before: 'Staff: badge required.\\n', excerpt: 'Visitors: badge required.'});
            }""", list(data.getvalue()))
            canvas = page.locator("#preview canvas").bounding_box()
            mark = page.locator("#preview [data-citation-highlight]").bounding_box()
            assert canvas and mark
            assert 0.52 < (mark["y"] - canvas["y"]) / canvas["height"] < 0.61
            assert mark["width"] > 40
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


if __name__ == "__main__":
    test_pdf_highlight_opens_the_cited_page_and_the_correct_occurrence()
