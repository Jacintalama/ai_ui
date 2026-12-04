"""The banner over the Cron page says where an answer goes (2026-12-04).

It said "Results are delivered to your linked Discord / Slack.", which was
true when every schedule was made from Discord or Slack. Found with
Playwright on the live page: a schedule made on the web posts nowhere but
Cron Outputs, and one with "Email me the answer" goes to the inbox too, so
the line under the title said the opposite of the form's own note.
"""
import pathlib
import re

CRON = pathlib.Path(__file__).resolve().parents[1] / "static" / "cron.html"


def _banner() -> str:
    html = CRON.read_text(encoding="utf-8")
    got = re.search(r'<div class="delivery-note standalone">(.*?)</div>', html, re.S)
    assert got, "the banner is gone"
    text = re.sub(r"<[^>]+>", " ", got.group(1))
    return " ".join(text.replace("&ldquo;", '"').replace("&rdquo;", '"').split())


def test_the_banner_says_every_answer_lands_in_cron_outputs():
    assert _banner() == (
        'Every answer lands in Cron Outputs. Tick "Email me the answer" to '
        "get it by email as well, or make the schedule from Discord or Slack "
        "and it posts there too.")
