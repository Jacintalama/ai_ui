"""A website chatbot's chats and leads, as rows of one sheet (2026-12-18).

Owner: "Everything in one Sheet", kept "until I delete them"."""
import json

import pytest

import creation_page as page
import creations
import site_chatbot as bots
import site_sheet as sheet

BOT = {"id": "6f1c1b7e-1c2d-4e5f-8a9b-0c1d2e3f4a5b", "name": "Basecamp",
       "user_email": "owner@example.com", "agent_id": "agent-mia-1"}


# --- the rows ---------------------------------------------------------------------

def test_a_turn_is_two_rows_visitor_then_the_chatbot():
    rows = sheet.turn_rows("2026-12-18T09:05:00+00:00", "Visitor ABC123", "Basecamp",
                           "How much is Plus?", "$15 per user a month.", "https://basecamp.com/")
    assert rows == [
        ["2026-12-18 09:05 UTC", "Visitor ABC123", "Visitor", "How much is Plus?", "https://basecamp.com/"],
        ["2026-12-18 09:05 UTC", "Visitor ABC123", "Basecamp", "$15 per user a month.", "https://basecamp.com/"]]


def test_a_visitor_cannot_put_a_formula_in_the_owners_sheet():
    row = sheet.turn_rows(None, "Visitor A", "Bot", "=HYPERLINK(\"http://x\")", "-1", "")[0]
    assert row[3] == "'=HYPERLINK(\"http://x\")"
    assert sheet.cell("+44 20 7946 0000") == "'+44 20 7946 0000"
    assert sheet.cell("@me") == "'@me"


def test_a_cell_is_one_line_and_not_endless():
    assert sheet.cell("line one\n\nline   two") == "line one line two"
    long = sheet.cell("x" * 5000)
    assert len(long) == sheet.MAX_CELL and long.endswith("\u2026")


def test_the_same_visitor_gets_the_same_short_name_and_none_of_the_key():
    key = "v_6c2d0f5b8a9e4c1d"
    assert sheet.visitor(key) == sheet.visitor(key)
    assert sheet.visitor(key) != sheet.visitor("v_other")
    assert key not in sheet.visitor(key) and sheet.visitor(key).startswith("Visitor ")


def test_a_lead_is_one_row_with_only_what_was_given():
    row = sheet.lead_row("2026-12-18T10:00:00Z", "Visitor A",
                         {"name": "Ana", "email": "ana@example.com", "phone": "", "message": "Call me"},
                         "https://basecamp.com/pricing")
    assert row == ["2026-12-18 10:00 UTC", "Visitor A", "Lead form",
                   "Name: Ana \u00b7 Email: ana@example.com \u00b7 Note: Call me",
                   "https://basecamp.com/pricing"]


def test_the_sheet_is_named_for_the_agent():
    assert sheet.title("Mia") == "Chats with Mia"
    assert sheet.title("Mia", "2026-12-18T00:00:00Z", continued=True) == "Chats with Mia from 2026-12-18"


def test_a_full_sheet_does_not_fit_more():
    rows = [sheet.HEAD] + [["a"] * 5] * (sheet.MAX_ROWS - 2)
    assert sheet.fits(rows, [["b"] * 5])
    assert not sheet.fits(rows, [["b"] * 5, ["c"] * 5])


def test_the_sheet_page_opens_in_the_editor_with_the_rows():
    html = sheet.sheet_html("Chats with Mia", [sheet.HEAD, ["x", "y", "z", "w", "v"]])
    assert page.problem(page.SHEET, html) == ""
    assert json.loads(page._content(page.SHEET, html))["rows"][1] == ["x", "y", "z", "w", "v"]


# --- writing -----------------------------------------------------------------------

class Store:
    """creations and the chatbot row, in memory."""

    def __init__(self, monkeypatch, sheet_id=None, seed=None):
        self.sheet_id, self.made, self.saved = sheet_id, [], []
        self.creation = None
        self.seed = seed or []

        async def run(sql, params):
            if sql.startswith("SELECT sheet_id"):
                return [{"s": self.sheet_id}]
            if sql.startswith("UPDATE tasks.site_chatbot SET sheet_id"):
                self.sheet_id = params["s"]
                return []
            raise AssertionError(sql)

        async def get(email, cid):
            c = self.creation
            return dict(c) if c and c["id"] == cid and email == BOT["user_email"] else None

        async def html_of(cid, n):
            return self.creation["html"]

        async def save_data(cid, data):
            self.saved.append(data)
            self.creation["data"] = data

        async def keep(email, kind, title, html):
            cid = "c%d" % (len(self.made) + 1)
            self.made.append({"title": title, "rows": json.loads(page._content(kind, html))["rows"]})
            self.creation = {"id": cid, "kind": kind, "live_version": 1, "data": {}, "html": html}
            return cid

        async def voice(email, aid):
            return {"name": "Mia"}

        async def seed_(bot):
            return list(self.seed)

        monkeypatch.setattr(bots, "_run", run)
        monkeypatch.setattr(bots, "_agent_voice", voice)
        monkeypatch.setattr(creations, "get", get)
        monkeypatch.setattr(creations, "html_of", html_of)
        monkeypatch.setattr(creations, "save_data", save_data)
        monkeypatch.setattr(creations, "keep", keep)
        monkeypatch.setattr(sheet, "seed", seed_)

    def rows(self):
        typed = self.creation["data"].get(page.EDIT_KEY % 1)
        return json.loads(typed)["rows"] if typed else self.made[-1]["rows"]


async def test_the_first_chat_makes_the_sheet_with_what_is_already_kept(monkeypatch):
    kept = [["t", "Visitor A", "Visitor", "hi", ""], ["t", "Visitor A", "Basecamp", "hello", ""]]
    store = Store(monkeypatch, seed=kept)
    await sheet.add(BOT, [kept[-1]])                      # the turn just recorded is in seed
    assert store.made[0]["title"] == "Chats with Mia"
    assert store.made[0]["rows"] == [sheet.HEAD] + kept
    assert store.sheet_id == "c1"


async def test_later_rows_go_on_the_end_of_the_same_sheet(monkeypatch):
    store = Store(monkeypatch)
    await sheet.add(BOT, [["1", "", "", "", ""]])
    store.sheet_id = "c1"
    await sheet.add(BOT, [["2", "", "", "", ""], ["3", "", "", "", ""]])
    assert len(store.made) == 1
    assert [r[0] for r in store.rows()] == ["When", "2", "3"]   # seed was empty; then the new rows
    await sheet.add(BOT, [["4", "", "", "", ""]])
    assert [r[0] for r in store.rows()][-2:] == ["3", "4"]


async def test_a_deleted_sheet_is_made_again_without_the_old_rows(monkeypatch):
    store = Store(monkeypatch, sheet_id="gone", seed=[["old", "", "", "", ""]])
    await sheet.add(BOT, [["new", "", "", "", ""]])
    assert store.made[0]["rows"] == [sheet.HEAD, ["new", "", "", "", ""]]


async def test_a_full_sheet_is_left_and_the_next_one_goes_on(monkeypatch):
    store = Store(monkeypatch)
    await sheet.add(BOT, [["x", "", "", "", ""]])
    full = [sheet.HEAD] + [["r", "", "", "", ""]] * (sheet.MAX_ROWS - 1)
    store.creation["data"] = {page.EDIT_KEY % 1: json.dumps({"rows": full})}
    await sheet.add(BOT, [["next", "", "", "", ""]])
    assert len(store.made) == 2 and store.made[1]["title"].startswith("Chats with Mia from ")
    assert store.made[1]["rows"] == [sheet.HEAD, ["next", "", "", "", ""]]
    assert store.sheet_id == "c2"


async def test_the_sheet_keeps_what_the_owner_typed_into_it(monkeypatch):
    store = Store(monkeypatch)
    await sheet.add(BOT, [["a", "", "", "", ""]])
    store.sheet_id = "c1"
    store.creation["data"] = {page.EDIT_KEY % 1: json.dumps(
        {"rows": [sheet.HEAD, ["a", "", "", "", "called back"]]}), "other": "kept"}
    await sheet.add(BOT, [["b", "", "", "", ""]])
    assert store.rows()[1][4] == "called back" and store.rows()[2][0] == "b"
    assert store.saved[-1]["other"] == "kept"


async def test_writing_never_raises(monkeypatch):
    async def broken(*a, **k):
        raise RuntimeError("db down")
    monkeypatch.setattr(bots, "_run", broken)
    await sheet.add(BOT, [["a", "", "", "", ""]])            # logged, not raised


@pytest.mark.parametrize("missing", ["user_email", "id"])
async def test_nothing_is_written_without_an_owner_or_a_chatbot(monkeypatch, missing):
    store = Store(monkeypatch)
    await sheet.add({k: v for k, v in BOT.items() if k != missing}, [["a"] * 5])
    assert store.made == []
