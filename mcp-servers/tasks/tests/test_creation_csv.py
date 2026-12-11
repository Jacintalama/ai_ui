"""Reports from real CSV uploads, including quoted fields and missing values."""
import importlib

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


SALES = ('\ufefforder;region;units\r\n'
         '1001;North;12\r\n1002;"West; coast";7\r\n'
         '1003;North;2\r\n1004;;14\r\n1005;North;7\r\n').encode()


def test_import_uses_every_record_and_keeps_quoted_categories():
    from csv_report import build_csv_report
    report = build_csv_report(SALES, "regional-orders.csv")
    assert report.total == 5 and report.source == "regional-orders.csv"
    region = next(b for b in report.breakdowns if "region" in b.label)
    assert dict(region.counts) == {"North": 3, "West; coast": 1, "(blank)": 1}
    assert all(sum(n for _, n in b.counts) == 5 for b in report.breakdowns)


def test_numeric_ranges_cover_the_low_and_high_values():
    from csv_report import build_csv_report
    raw = ("Units\n" + "\n".join(map(str, range(1, 13))) + "\n12\n").encode()
    bars = build_csv_report(raw, "units.csv").breakdowns[0].counts
    assert len(bars) <= 6
    assert bars[0][0].startswith("1 ") and bars[-1][0].endswith(" 12")
    assert sum(n for _, n in bars) == 13


def test_empty_physical_lines_do_not_discard_records_with_missing_fields():
    from csv_report import build_csv_report
    raw = b'city,comment\r\nZurich,"first line\r\nsecond line"\r\n\r\n,\r\n'
    assert build_csv_report(raw, "daily.csv").total == 2


def test_semicolon_export_with_commas_in_headers_and_utf16_bom():
    from csv_report import build_csv_report
    raw = "Region, office;Units, items\nParis;8\nLyon;3\n".encode("utf-16")
    report = build_csv_report(raw, "offices.csv")
    assert report.breakdowns[0].label == "Region, office"
    assert dict(report.breakdowns[0].counts) == {"Paris": 1, "Lyon": 1}


def test_report_discloses_which_columns_and_rows_were_summarized():
    from csv_report import build_csv_report
    raw = b"id,city,status,region\n1,Bern,new,west\n2,Bern,old,east\n3,Vaud,new,west\n"
    report = build_csv_report(raw, "customers.csv")
    assert [b.label for b in report.breakdowns] == ["city", "status", "region"]
    assert "3 of 4 columns" in report.note and "all 3 rows" in report.note


def test_grouped_category_chart_totals_include_blank_and_remaining_values():
    from csv_report import build_csv_report
    rows = ["(blank)", '""', "a", "b", "c", "d", "e", "f", "g", "h"]
    chart = build_csv_report(("Value\n" + "\n".join(rows)).encode(), "counts.csv")
    bars = chart.breakdowns[0].counts
    assert len(bars) == 6 and sum(n for _, n in bars) == len(rows)
    assert len(dict(bars)) == 6


@pytest.mark.parametrize("raw", [b"", b"a,b\n", b"a,b\n1,2,3\n",
                                 b'a,b\n1,"unfinished', b'\xffcolumn,bin\n1,2',
                                 b"field\n\x00"])
def test_malformed_upload_does_not_create_a_partial_report(raw):
    from csv_report import build_csv_report
    with pytest.raises(ValueError):
        build_csv_report(raw, "orders.csv")


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(importlib.import_module("routes_creation_csv").router,
                       prefix="/api/tasks")
    return TestClient(app)


@pytest.mark.parametrize("kind", ["data", "slides"])
def test_upload_saves_a_ready_owner_scoped_creation(client, monkeypatch, kind):
    import creations
    import creation_page

    writes = []

    async def db(statement, params):
        if "count(*)" in statement:
            return [{"n": 0}]
        writes.append(params)
        return []

    monkeypatch.setattr(creations, "_run", db)
    url = "/api/tasks/creations/from-csv?kind=" + kind
    assert client.post(url, content=SALES).status_code == 401
    result = client.post(url, headers={"X-User-Email": "Analyst@example.test",
                                      "Content-Type": "text/csv",
                                      "X-Csv-Filename": "regional-orders.csv"}, content=SALES)
    assert result.status_code == 200, result.text
    assert result.json()["kind"] == kind
    assert len(writes) == 1 and writes[0]["e"] == "analyst@example.test"
    saved = writes[0]["h"]
    assert writes[0]["s"] == "ready" and "North" in saved and "regional-orders" in saved
    assert creation_page.problem(kind, saved) == ""


def test_invalid_uploads_return_a_readable_error(client):
    from csv_report import MAX_BYTES
    url = "/api/tasks/creations/from-csv?kind=data"
    headers = {"X-User-Email": "user@example.test", "Content-Type": "text/csv"}
    assert client.post(url, headers=headers, content=b"x" * (MAX_BYTES + 1)).status_code == 413
    assert client.post(url, headers={**headers, "Content-Type": "text/plain"},
                       content=b"").status_code == 415
    response = client.post(url, headers=headers, content=b"a,b\n1,2,3\n")
    assert response.status_code == 422 and "line 2" in response.json()["detail"]
