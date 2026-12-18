"""A local website to try a website chatbot on, as a visitor would.

The chatbot answers only on a site in its domains, and a domain must look
like name.tld, so plain "localhost" is refused. "bakery.localhost" is
accepted, and Chrome sends every *.localhost name to this computer, so the
test site lives at http://bakery.localhost:8765.

Once, on the chatbot you test with: add bakery.localhost under Advanced,
More, Look and limits, Sites it may appear on, and switch it on.

    # serve the site with the real bubble on every page, then open it
    python scripts/sitebot_test_site.py serve --key sb_...

    # ask questions as a visitor in a real browser and print the answers
    python scripts/sitebot_test_site.py check --key sb_... \
        --ask "When are you open on Saturday?" --ask "I want to book a tasting"

    # and send the form the chatbot offers, as a visitor
    python scripts/sitebot_test_site.py check --key sb_... \
        --ask "I want to book a demo" --name "Test Visitor" --email test@example.com

--server picks the platform: production by default, or the local stack
(http://localhost:8090). The site is made up (scripts/sitebot_test_site/).
Every answer on production is a real model call and counts towards the
chatbot's answers for the day.
"""
from __future__ import annotations

import argparse
import functools
import http.server
import sys
import threading
from pathlib import Path

SITE = Path(__file__).resolve().parent / "sitebot_test_site"
HOST = "bakery.localhost"
PROD = "https://ai-ui.coolestdomain.win"


def embed(server: str, key: str) -> str:
    return (f'<script src="{server.rstrip("/")}/tasks/static/sitebot.js" '
            f'data-key="{key}" async></script>')


class Pages(http.server.SimpleHTTPRequestHandler):
    """Serves the test site, with the bubble put in before </body>."""

    script = ""

    def do_GET(self) -> None:  # noqa: N802 (the stdlib's name)
        path = self.path.split("?")[0].lstrip("/") or "index.html"
        page = (SITE / path).resolve()
        if page.suffix != ".html" or SITE not in page.parents or not page.is_file():
            super().do_GET()
            return
        html = page.read_text(encoding="utf-8").replace("</body>", self.script + "\n</body>")
        data = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args) -> None:
        pass


def start(server: str, key: str, port: int) -> http.server.ThreadingHTTPServer:
    handler = functools.partial(type("P", (Pages,), {"script": embed(server, key)}),
                                directory=str(SITE))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


def check(url: str, questions: list[str], headed: bool, wait_s: int,
          visitor: tuple[str, str] | None = None) -> int:
    from playwright.sync_api import TimeoutError as Late, sync_playwright

    failed = 0
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not headed)
        page = browser.new_page()
        page.goto(url)
        try:
            page.locator("io-sitebot button.open").click(timeout=15_000)
        except Late:
            print("FAIL: no chat bubble. Is the chatbot on, and is", HOST, "in its sites?")
            browser.close()
            return 1
        print("bubble:", page.locator("io-sitebot .head span").first.inner_text())
        for q in questions:
            before = page.locator("io-sitebot .m.bot").count()
            page.locator("io-sitebot form.row input.in").fill(q)
            page.locator("io-sitebot form.row button.send").click()
            try:
                page.wait_for_function(
                    "(n) => { const r = document.querySelector('io-sitebot').shadowRoot;"
                    " const b = r.querySelectorAll('.m.bot');"
                    " const t = b.length > n ? b[b.length - 1].textContent.trim() : '';"
                    " return t && t !== 'Typing\u2026'; }",
                    arg=before, timeout=wait_s * 1000)
            except Late:
                print(f"FAIL: no answer to {q!r} in {wait_s}s")
                failed += 1
                continue
            answer = page.locator("io-sitebot .m.bot").last.inner_text().strip()
            offers = page.locator("io-sitebot .offer button").all_inner_texts()
            print(f"\nvisitor: {q}\nchatbot: {answer}")
            if offers:
                print("offers :", ", ".join(offers))
            if offers and visitor:
                failed += _fill(page, offers[-1], visitor, wait_s)
        if headed:
            input("\nPress Enter to close the browser.")
        browser.close()
    return 1 if failed else 0


def _fill(page, offer: str, visitor: tuple[str, str], wait_s: int) -> int:
    """Press the last offer, send the form as the visitor, print the reply."""
    from playwright.sync_api import TimeoutError as Late

    before = page.locator("io-sitebot .m.bot").count()
    page.locator("io-sitebot .offer button").last.click()
    form = page.locator("io-sitebot form.lead")
    form.get_by_label("Name").fill(visitor[0])
    form.get_by_label("Email").fill(visitor[1])
    form.locator("button.send").click()
    try:
        page.wait_for_function(
            "(n) => document.querySelector('io-sitebot').shadowRoot"
            ".querySelectorAll('.m.bot').length > n", arg=before, timeout=wait_s * 1000)
    except Late:
        said = form.locator(".err").inner_text().strip()
        print(f"FAIL: the {offer!r} form did not go through" + (f": {said}" if said else ""))
        return 1
    print(f"sent   : {offer} as {visitor[0]} <{visitor[1]}>")
    print("chatbot:", page.locator("io-sitebot .m.bot").last.inner_text().strip())
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("mode", choices=("serve", "check"))
    ap.add_argument("--key", required=True, help="the chatbot's public key, sb_...")
    ap.add_argument("--server", default=PROD)
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--ask", action="append", default=[], help="a visitor question (repeat)")
    ap.add_argument("--page", default="index.html")
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--name", help="fill an offered form as this visitor (with --email)")
    ap.add_argument("--email")
    ap.add_argument("--wait", type=int, default=60, help="seconds to wait for each answer")
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")   # the bubble's list bullets
    httpd = start(a.server, a.key, a.port)
    url = f"http://{HOST}:{a.port}/{a.page}"
    try:
        if a.mode == "serve":
            print("Test site:", url, "(Ctrl+C to stop)")
            threading.Event().wait()
            return 0
        visitor = (a.name, a.email) if a.name and a.email else None
        return check(url, a.ask or ["What are your opening hours?"], a.headed, a.wait, visitor)
    except KeyboardInterrupt:
        return 0
    finally:
        httpd.shutdown()


if __name__ == "__main__":
    sys.exit(main())
