import asyncio
import io
import os
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from test_document_extract import _make_docx, _make_pdf


requires_db = pytest.mark.skipif(os.getenv("AIUI_SKIP_DB") == "1", reason="PostgreSQL tier disabled")


@pytest.fixture
async def library(monkeypatch, db_session_nondestructive):
    import routes_agents
    import routes_agent_knowledge

    owner = f"{uuid4()}@example.test"

    async def agents(email):
        return [{"id": "writer"}, {"id": "analyst"}] if email == owner else [{"id": "analyst"}]

    monkeypatch.setattr(routes_agents, "_agents_for", agents)
    app = FastAPI()
    app.include_router(routes_agent_knowledge.router)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test", headers={"X-User-Email": owner}) as client:
            yield client, owner
    finally:
        await db_session_nondestructive.execute(text(
            "DELETE FROM tasks.agent_knowledge_request WHERE user_email=:owner"
        ), {"owner": owner})
        await db_session_nondestructive.execute(text(
            "DELETE FROM tasks.agent_knowledge_source WHERE user_email=:owner"
        ), {"owner": owner})
        await db_session_nondestructive.commit()


URL = "/agents/writer/knowledge"


def _paged_pdf(*pages):
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter()
    for page in pages:
        writer.add_page(PdfReader(io.BytesIO(_make_pdf(page))).pages[0])
    result = io.BytesIO()
    writer.write(result)
    return result.getvalue()


def test_pdf_passages_preserve_physical_page_and_exact_offsets():
    import agent_knowledge as knowledge

    third = "repeated " * 350 + "ending"
    document = knowledge.read_document("guide.pdf", _paged_pdf("", "Introduction", "", third))
    rows = list(knowledge.passage_rows(document.text, document.pages))
    assert [p["page"] for p in rows] == [2, 4, 4, 4]
    for p in rows:
        body = document.text
        assert body[p["start"]:p["start"] + len(p["excerpt"])] == p["excerpt"]
        assert body[p["page_start"]:p["page_end"]] == ("Introduction" if p["page"] == 2 else third)


@requires_db
async def test_passage_and_pdf_routes(library):
    client, owner = library
    import agent_knowledge

    pdf = _paged_pdf("First page", "", "specific phrase " * 100 + "last line")
    source = (await client.post(URL + "/upload", files={"file": ("guide.pdf", pdf)})).json()["source"]
    url = URL + "/" + source["id"]
    hit = next(h for h in await agent_knowledge.search(owner, "writer", "specific")
               if h["location"] == "Passage 2")
    response = await client.get(url + "/passages/2?version=1")
    assert response.is_success
    view = response.json()
    assert (view["title"], view["version"], view["page"], view["excerpt"]) == (
        "guide.pdf", 1, 3, hit["excerpt"])
    assert view["before"] + view["excerpt"] + view["after"] == "specific phrase " * 100 + "last line"
    original = url + "/pdf?version=1"
    assert (await client.get(original)).content == pdf
    for suffix in ("/passages/2?version=1", "/pdf?version=1"):
        assert (await client.get(url.replace("writer", "analyst") + suffix)).status_code == 404
        assert (await client.get(url + suffix, headers={"X-User-Email": "other@example.test"})).status_code == 403
    assert (await client.get(url + "/passages/99?version=1")).status_code == 404
    await client.put(url + "/upload", files={"file": ("new.txt", b"Updated")}, data={"version": "1"})
    assert (await client.get(url + "/passages/2?version=1")).status_code == 409
    assert (await client.get(original)).status_code == 409
    assert (await client.get(url + "/pdf?version=2")).status_code == 404
    await client.delete(url + "?version=2")
    assert (await client.get(url + "/passages/2?version=1")).status_code == 404


@requires_db
async def test_note_view_shows_neighboring_passages(library):
    client, _ = library
    text = "first " * 199 + "\n" + "middle " * 170 + "\n" + "last " * 60
    source = (await client.post(URL, json={"title": "Memo", "text": text})).json()["source"]
    view = (await client.get(f"{URL}/{source['id']}/passages/2?version=1")).json()
    assert view["page"] is None and view["version"] == 1
    assert "first" in view["before"] and "middle" in view["excerpt"] and "last" in view["after"]


@requires_db
async def test_versioned_note_isolation_and_retrieval(library):
    import agent_knowledge

    client, owner = library
    old = {"title": "Field handbook", "text": "The mileage allowance is 70 cents."}
    source = (await client.post(URL, json=old)).json()["source"]
    url = URL + "/" + source["id"]
    assert source["version"] == 1
    assert (await client.get(url)).json()["source"]["text"] == old["text"]
    assert (await client.get(url.replace("writer", "analyst"))).status_code == 404
    stranger = {"X-User-Email": "another@example.test", "X-User-Admin": "true"}
    assert (await client.get(url, headers=stranger)).status_code == 403
    assert await agent_knowledge.search(owner, "analyst", "mileage") == []
    assert await agent_knowledge.search("another@example.test", "writer", "mileage") == []
    hits = await agent_knowledge.search(owner, "writer", "How much do we reimburse for each mile driven?")
    assert [(h["id"], h["location"], h["excerpt"]) for h in hits] == [
        (source["id"], "Passage 1", old["text"])]
    assert await agent_knowledge.search(owner, "writer", "Sabbatical duration?") == []
    updated = {"title": old["title"], "text": "Train fares are covered.", "version": 1}
    assert (await client.put(url, json=updated)).json()["source"]["version"] == 2
    assert (await client.put(url, json=updated)).status_code == 409
    assert (await client.delete(url + "?version=1")).status_code == 409
    assert await agent_knowledge.search(owner, "writer", "mileage") == []
    assert (await client.delete(url + "?version=2")).is_success
    assert (await client.get(URL)).json() == {"sources": []}
    assert await agent_knowledge.search(owner, "writer", "trains") == []


@requires_db
async def test_failed_replacement_preserves_file(library):
    client, _ = library
    uploaded = await client.post(URL + "/upload", files={"file": ("team.pdf", _make_pdf("Team atlas"))})
    source = uploaded.json()["source"]
    assert source["kind"] == "file" and "Team atlas" in source["text"]
    url = URL + "/" + source["id"]
    replaced = await client.put(url + "/upload", files={"file": ("team.pdf", _make_pdf(""))},
                                data={"version": "1"})
    assert replaced.status_code == 422
    assert (await client.get(url)).json()["source"]["version"] == 1
    success = await client.put(url + "/upload", files={"file": ("team.docx", _make_docx(["Blue team"]))},
                               data={"version": "1"})
    assert success.json()["source"]["text"] == "Blue team"


@pytest.mark.parametrize("filename,data", [("large.txt", b"x" * 8_388_609),
                                         ("binary.md", b"abc\x00def"), ("image.png", b"PNG")],
                         ids=["too-large", "binary", "unsupported"])
def test_reject_invalid_files(filename, data):
    import agent_knowledge
    with pytest.raises(ValueError):
        agent_knowledge.read_file(filename, data)


@requires_db
async def test_correction_replaces_retracts_and_respects_expected_version(library):
    import agent_knowledge
    from db import session

    _, owner = library
    args = (owner, "writer", "reply123", "How much mileage?", "mileage")
    async with session() as s, s.begin():
        first = await agent_knowledge.set_correction(s, *args, "75 cents.", expected_version=0)
    async with session() as s, s.begin():
        edited = await agent_knowledge.set_correction(s, *args, "80 cents.", expected_version=1)
    assert first["id"] == edited["id"]
    hits = await agent_knowledge.search(owner, "writer", "How much?", "mileage")
    assert [(h["kind"], h["version"], h["excerpt"]) for h in hits] == [("correction", 2, "80 cents.")]
    with pytest.raises(agent_knowledge.StaleSource):
        async with session() as s, s.begin():
            await agent_knowledge.set_correction(s, *args, "", expected_version=1)
    async with session() as s, s.begin():
        await agent_knowledge.set_correction(s, *args, "", expected_version=2)
    assert await agent_knowledge.search(owner, "writer", "mileage") == []
    async with session() as s, s.begin():
        assert await agent_knowledge.get_correction(s, *args[:3]) is None
        assert await agent_knowledge.correction_version(s, *args[:3]) == 3
    with pytest.raises(agent_knowledge.StaleSource):
        async with session() as s, s.begin():
            await agent_knowledge.set_correction(s, *args, "75 cents.", expected_version=0)
    async with session() as s, s.begin():
        current = await agent_knowledge.set_correction(s, *args, "95 cents.", expected_version=3)
    assert current["version"] == 4
    client, _ = library
    url = URL + "/" + current["id"]
    # The Knowledge editor and feedback form use the same version check.
    async def edit_feedback():
        try:
            async with session() as s, s.begin():
                await agent_knowledge.set_correction(s, *args, "one euro", expected_version=4)
            return 200
        except agent_knowledge.StaleSource:
            return 409
    edited, status = await asyncio.gather(
        client.put(url, json={"title": "Travel", "text": "one franc", "version": 4}),
        edit_feedback())
    assert sorted([edited.status_code, status]) == [200, 409]
    assert (await client.delete(url + "?version=5")).is_success
    assert (await client.get(url)).status_code == 404
    assert (await client.get(URL)).json() == {"sources": []}
    async with session() as s, s.begin():
        assert await agent_knowledge.correction_version(s, *args[:3]) == 6


@requires_db
async def test_conflicting_sources_and_concurrent_edits(library):
    import agent_knowledge

    client, owner = library
    entries = [("Handbook", "Leave is 5 days."), ("Contract", "Leave is 8 days.")]
    sources = [(await client.post(URL, json={"title": title, "text": body})).json()["source"]
               for title, body in entries]
    hits = await agent_knowledge.search(owner, "writer", "Leave days?")
    assert {(h["title"], h["excerpt"]) for h in hits} == set(entries)
    url = URL + "/" + sources[0]["id"]
    responses = await asyncio.gather(*[
        client.put(url, json={"title": "Handbook", "text": value, "version": 1})
        for value in ("Leave is ten days.", "Leave is one day.")])
    assert sorted(r.status_code for r in responses) == [200, 409]
    winner = next(r.json()["source"]["text"] for r in responses if r.is_success)
    hits = await agent_knowledge.search(owner, "writer", "Leave days?")
    assert {(h["version"], h["excerpt"]) for h in hits} == {(2, winner), (1, "Leave is 8 days.")}


@requires_db
async def test_many_handbooks_do_not_hide_applicable_correction(library):
    import agent_knowledge
    from db import session

    _, owner = library
    async with session() as s, s.begin():
        for i in range(12):
            await agent_knowledge.publish(s, owner, "writer", f"Mileage rate per mile reimbursement {i}",
                                          "Mileage reimbursement rate per mile is 43 cents.", "note")
        await agent_knowledge.set_correction(s, owner, "writer", "reply", "What is our mileage rate?",
                                             "Mileage", "Use 63 cents.", expected_version=0)
    hits = await agent_knowledge.search(owner, "writer", "What is our mileage reimbursement rate per mile?")
    assert any(h["kind"] == "correction" and h["excerpt"] == "Use 63 cents." for h in hits)
    assert any(h["kind"] == "note" for h in hits)


@requires_db
async def test_create_retries_preserve_edits_and_deletion(library):
    client, _ = library
    key = {"Idempotency-Key": "draft-key"}
    body = {"title": "Policy", "text": "Written notice."}
    async def create():
        return (await client.post(URL, json=body, headers=key)).json()["source"]
    one, two = await asyncio.gather(create(), create())
    assert one["id"] == two["id"]
    url = URL + "/" + one["id"]
    await client.put(url, json={"title": "Policy", "text": "Email notice.", "version": 1})
    assert (await create())["text"] == "Email notice."
    assert (await client.post(URL, json=dict(body, title="Other"), headers=key)).status_code == 409
    other_agent = URL.replace("writer", "analyst")
    file = {"file": ("memo.md", b"Send by Friday")}
    uploaded = await client.post(other_agent + "/upload", files=file, headers=key)
    replay = await client.post(other_agent + "/upload", files=file, headers=key)
    assert uploaded.json()["source"]["id"] == replay.json()["source"]["id"] != one["id"]
    await client.delete(url + "?version=2")
    assert (await client.post(URL, json=body, headers=key)).status_code == 409
    assert (await client.get(URL)).json() == {"sources": []}
