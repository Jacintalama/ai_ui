"""A Word, PDF or Excel file made in the main chat reaches the person (2026-12-10).

Live: "write me a one page document" made the file (POST /files/generate 200)
and the reply said "Download it above" over nothing. The tool's HTML download
went only to the model.
"""
import asyncio
import base64

import pytest
from fastapi import HTTPException

import agent_tools
import made_files
import routes_agent_turn
import routes_made_files
from auth import CurrentUser

DOCX = b"PK\x03\x04 a word file"
B64 = base64.b64encode(DOCX).decode()
DOC_HTML = (
    '<div style="padding:18px"><h3>Word document ready: Leave Policy.docx</h3><p>1 KB</p>'
    '<a href="data:application/vnd.openxmlformats-officedocument.wordprocessingml.document;base64,'
    + B64 + '" download="Leave Policy.docx" style="display:inline-block">Download Leave Policy.docx</a>'
    '<p>Saved to your Google Drive: <a href="https://drive.google.com/x" target="_blank">open in Drive</a></p></div>')
XLSX_HTML = ('<div><a href="data:application/vnd.openxmlformats-officedocument.spreadsheetml.sheet;base64,'
             + B64 + '" download="Budget.xlsx" style="x">Download Budget.xlsx</a></div>')


class Rows:
    def __init__(self):
        self.saved = []

    async def __call__(self, sql, params):
        if sql.startswith("INSERT"):
            self.saved.append(params)
            return []
        return [{"filename": s["n"], "mime": s["m"], "data": s["d"]}
                for s in self.saved if s["i"] == params["i"] and s["e"] == params["e"]]


@pytest.fixture()
def rows(monkeypatch):
    r = Rows()
    monkeypatch.setattr(made_files, "_run", r)
    return r


def test_the_files_inside_a_tools_answer_are_found():
    assert made_files.found(DOC_HTML) == [(
        "Leave Policy.docx",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document", DOCX)]
    assert made_files.found(XLSX_HTML)[0][0] == "Budget.xlsx"
    assert made_files.found("no file here") == []
    assert made_files.found(None) == []


def test_the_model_gets_a_short_line_not_the_file():
    told = made_files.for_model(DOC_HTML)
    assert B64 not in told and "data:" not in told and "<" not in told
    assert made_files.TOLD in told
    assert "[open in Drive](https://drive.google.com/x)" in told


async def test_outside_the_main_chat_nothing_changes(rows):
    assert await made_files.keep("a@b.c", DOC_HTML) == DOC_HTML
    assert rows.saved == []


async def test_in_the_main_chat_the_file_is_kept_for_its_owner(rows):
    with made_files.collecting() as kept:
        told = await made_files.keep("a@b.c", DOC_HTML)
    assert made_files.TOLD in told
    assert [(s["e"], s["n"], s["d"]) for s in rows.saved] == [("a@b.c", "Leave Policy.docx", DOCX)]
    assert kept == [(rows.saved[0]["i"], "Leave Policy.docx")]


async def test_a_failed_save_keeps_the_tools_answer(monkeypatch):
    async def broken(sql, params):
        raise RuntimeError("db down")
    monkeypatch.setattr(made_files, "_run", broken)
    with made_files.collecting() as kept:
        assert await made_files.keep("a@b.c", DOC_HTML) == DOC_HTML
    assert kept == []


async def test_the_runner_keeps_a_native_tools_file(rows):
    source = ("class Tools:\n"
              "    async def create_document(self, title='', __user__=None):\n"
              "        return " + repr(DOC_HTML) + "\n")
    with made_files.collecting() as kept:
        out = await agent_tools._run_native(source, "create_document", {"title": "x"}, "a@b.c")
    assert made_files.TOLD in out and B64 not in out
    assert len(kept) == 1


def test_the_link_goes_under_the_answer_once():
    fid = "0c9a1f3e-8f4e-4b8e-9b5d-2a1c3d4e5f60"
    copied = "Done. [Download it](/api/tasks/made-files/" + fid + ")"
    out = made_files.with_links(copied, [(fid, "Leave Policy.docx")])
    assert out == "Done.\n\n[Download Leave Policy.docx](/api/tasks/made-files/" + fid + ")"


def test_the_main_chat_reply_carries_the_links():
    out = routes_agent_turn._reply([{"agent": None, "answer": "Done, here it is."}])
    got = routes_agent_turn._with_file_links(out, [("abc", "Budget.xlsx")])
    assert got["turns"][-1]["answer"].endswith("[Download Budget.xlsx](/api/tasks/made-files/abc)")
    assert routes_agent_turn._with_file_links(out, []) is out


def test_a_held_question_gets_no_link():
    held = {"agent": None, "answer": "May I?", "pending": {"calls": [{"x": 1}]}}
    out = routes_agent_turn._reply([held])
    assert routes_agent_turn._with_file_links(out, [("abc", "B.xlsx")]) is out


async def test_only_the_owner_can_download(rows):
    with made_files.collecting():
        await made_files.keep("a@b.c", DOC_HTML)
    fid = rows.saved[0]["i"]
    got = await routes_made_files.download(fid, CurrentUser(email="a@b.c"))
    assert got.body == DOCX
    assert got.headers["content-disposition"] == 'attachment; filename="Leave Policy.docx"'
    for who, which in (("x@y.z", fid), ("a@b.c", "not-an-id")):
        with pytest.raises(HTTPException) as e:
            await routes_made_files.download(which, CurrentUser(email=who))
        assert e.value.status_code == 404


def test_a_filename_cannot_break_the_link_or_the_header():
    assert made_files.safe_name('a"b]\r\n(c).docx') == "a_b_(c).docx"
    assert made_files.safe_name("") == "file"


def test_main_registers_the_download_route():
    src = open("main.py", encoding="utf8").read()
    assert ('app.include_router(made_files_router, prefix="/api/tasks")' in src)
