"""The local test site serves the made-up bakery with the real bubble in it."""
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sitebot_test_site as site  # noqa: E402


def _get(port: int, path: str) -> str:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/{path}", timeout=5) as r:
        return r.read().decode("utf-8")


def test_every_page_carries_the_bubble_for_the_key_given():
    httpd = site.start("https://ai.example", "sb_test", 0)
    port = httpd.server_address[1]
    try:
        for page in ("", "menu.html", "contact.html"):
            html = _get(port, page)
            assert ('<script src="https://ai.example/tasks/static/sitebot.js" '
                    'data-key="sb_test" async></script>\n</body>') in html
        assert "Rosa's Bakery" in _get(port, "index.html")
    finally:
        httpd.shutdown()


def test_nothing_outside_the_site_folder_is_served():
    httpd = site.start("https://ai.example", "sb_test", 0)
    port = httpd.server_address[1]
    try:
        try:
            body = _get(port, "..%2Fsitebot_test_site.py")
        except urllib.error.HTTPError as exc:
            assert exc.code == 404
        else:
            assert "sync_playwright" not in body
    finally:
        httpd.shutdown()


def test_the_domain_is_one_a_chatbot_accepts():
    import re
    assert re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", site.HOST)
