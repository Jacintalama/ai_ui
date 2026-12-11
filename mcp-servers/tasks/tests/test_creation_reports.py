import json

import pytest
from lxml import html

import creation_page as page
import creation_reports as reports
import creations


def sample():
    return reports.Report("Review <queue>", "GitHub · team/project", 17, "Pull requests", [
        reports.Breakdown("State", [("Open", 5), ("Merged", 10), ("Closed", 2)]),
    ], "Most recent records")


@pytest.mark.parametrize("kind", [page.DATA, page.SLIDES])
def test_report_shows_checkable_counts_source_and_scope(kind):
    raw = reports.render_report(kind, sample())
    assert not page.problem(kind, raw)
    doc = html.fromstring(raw)
    assert doc.findtext(".//title") == "Review <queue>"
    assert "17" in doc.text_content() and "GitHub · team/project" in doc.text_content()
    assert "Most recent records" in doc.text_content()
    assert [[c.text_content().strip() for c in row.xpath("./th|./td")] for row in doc.xpath(".//tbody/tr")] == [
        ["Open", "5"], ["Merged", "10"], ["Closed", "2"]]


def test_slide_breakdowns_paginate_without_losing_categories():
    report = reports.Report("Work", "CSV", 23, "Rows", [
        reports.Breakdown("Team", [(str(i), 1) for i in range(23)])])
    doc = html.fromstring(reports.render_report(page.SLIDES, report))
    slides = doc.xpath("./body/section[@class='slide']")
    assert len(slides) > 2
    assert sum(len(s.xpath(".//tbody/tr")) for s in slides) == 23
    assert max(len(s.xpath(".//tbody/tr")) for s in slides) <= 7


@pytest.mark.asyncio
async def test_known_records_are_saved_ready_under_the_owner_without_a_model(monkeypatch):
    inserts = []
    async def run(statement, params):
        if "INSERT INTO tasks.creation " in statement:
            inserts.append(params)
        return [{"n": 0}]
    monkeypatch.setattr(creations, "_run", run)
    result = await reports.save_report("reader@example.com", page.DATA, sample())
    assert result["kind"] == page.DATA
    assert inserts[0]["e"] == "reader@example.com" and inserts[0]["s"] == creations.READY
    assert "Most recent records" in inserts[0]["h"]

    await reports.save_report_sheet("reader@example.com", sample(), [
        ["Title", "Number"], ["=1+2</script>", "12"], ["'existing", "13"]])
    raw = inserts[-1]["h"]
    sheet = json.loads(html.fromstring(raw).get_element_by_id("aiui-data").text)
    assert sheet["rows"][1:] == [["'=1+2</script>", "12"], ["''existing", "13"]]
    assert not page.problem(page.SHEET, raw)
