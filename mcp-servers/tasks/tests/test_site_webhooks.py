"""Saved webhooks on a website chatbot (site_webhooks.py, 2026-12-17)."""
from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import routes_site_chatbot
import site_actions as acts
import site_webhooks as hooks
from auth import CurrentUser, current_user

BID = "6f1c2d3e-0000-4000-8000-000000000001"
WID = "6f1c2d3e-0000-4000-8000-0000000000b1"
HOOK = {"id": WID, "name": "Orders (n8n)", "url": "https://hooks.n8n.example/orders",
        "secret": "sbw_s3cret", "used_by": 0}


# --- pure --------------------------------------------------------------------------

def test_a_webhook_needs_a_name_and_an_https_address():
    got = hooks.clean({"name": "  Orders   (n8n) ", "url": " https://a.example/h "})
    assert got == {"name": "Orders (n8n)", "url": "https://a.example/h"}
    with pytest.raises(acts.Invalid, match="name"):
        hooks.clean({"name": " ", "url": "https://a.example/h"})
    with pytest.raises(acts.Invalid, match="https"):
        hooks.clean({"name": "x", "url": "http://a.example/h"})
    with pytest.raises(acts.Invalid, match="https"):
        hooks.clean({"name": "x", "url": ""})


def test_a_rename_alone_is_a_partial_change():
    assert hooks.clean({"name": "CRM"}, partial=True) == {"name": "CRM"}
    assert hooks.clean({}, partial=True) == {}


def test_a_long_name_is_cut_to_60():
    assert len(hooks.clean({"name": "x" * 200, "url": "https://a.example"})["name"]) == 60


# --- with the database faked -------------------------------------------------------

async def test_a_private_address_is_refused_on_save(monkeypatch):
    async def problem(url):
        return "The callback URL must be reachable from the internet."
    ran = []

    async def run(sql, params):
        ran.append(sql)
        return []
    monkeypatch.setattr(acts, "_problem", problem)
    monkeypatch.setattr(hooks.bots, "_run", run)
    with pytest.raises(acts.Invalid, match="webhook address"):
        await hooks.add("owner@example.com", BID, {"name": "x", "url": "https://10.0.0.1/h"})
    assert ran == []


async def test_test_sends_a_signed_sitebot_test_event(monkeypatch):
    async def lst(email, bid):
        return [HOOK]

    async def problem(url):
        return ""
    sent = {}

    async def post(url, body, signature):
        sent.update(url=url, body=body, signature=signature)
        return 200, None
    monkeypatch.setattr(hooks, "list_for", lst)
    monkeypatch.setattr(acts, "_problem", problem)
    monkeypatch.setattr(acts, "_post", post)
    said = await hooks.test("owner@example.com", BID, WID)
    assert said == "Sent. Your server answered 200."
    assert sent["url"] == HOOK["url"]
    assert sent["signature"] == acts.sign("sbw_s3cret", sent["body"])
    assert json.loads(sent["body"])["event"] == "sitebot.test"


async def test_test_says_what_went_wrong(monkeypatch):
    async def lst(email, bid):
        return [HOOK]

    async def problem(url):
        return ""

    async def post(url, body, signature):
        return 500, None
    monkeypatch.setattr(hooks, "list_for", lst)
    monkeypatch.setattr(acts, "_problem", problem)
    monkeypatch.setattr(acts, "_post", post)
    assert await hooks.test("owner@example.com", BID, WID) == (
        "Sent, but your server answered 500.")


async def test_test_of_an_unknown_webhook_is_not_found(monkeypatch):
    async def lst(email, bid):
        return []
    monkeypatch.setattr(hooks, "list_for", lst)
    with pytest.raises(LookupError):
        await hooks.test("owner@example.com", BID, WID)


# --- routes ------------------------------------------------------------------------

@pytest.fixture
def client(monkeypatch):
    app = FastAPI()
    app.include_router(routes_site_chatbot.router)
    app.dependency_overrides[current_user] = lambda: CurrentUser(email="owner@example.com")

    async def get(email, bid):
        return {"id": bid, "user_email": email} if email == "owner@example.com" else None
    monkeypatch.setattr(routes_site_chatbot.bots, "get", get)
    return TestClient(app)


def test_webhook_routes_are_the_owners(client, monkeypatch):
    seen = []

    async def lst(email, bid):
        seen.append(("list", email, bid))
        return [HOOK]

    async def add(email, bid, body):
        seen.append(("add", email, body["name"]))
        return HOOK

    async def update(email, bid, wid, body):
        seen.append(("update", email, wid, body["name"]))
        return dict(HOOK, name=body["name"])

    async def delete(email, bid, wid):
        seen.append(("delete", email, wid))
        return 2

    async def test(email, bid, wid):
        return "Sent. Your server answered 200."
    for name, fn in (("list_for", lst), ("add", add), ("update", update),
                     ("delete", delete), ("test", test)):
        monkeypatch.setattr(hooks, name, fn)
    assert client.get(f"/sitebots/{BID}/webhooks").json() == {"webhooks": [HOOK]}
    assert client.post(f"/sitebots/{BID}/webhooks", json={"name": "Orders"}).json() == HOOK
    assert client.patch(f"/sitebots/{BID}/webhooks/{WID}", json={"name": "CRM"}).json()["name"] == "CRM"
    assert client.delete(f"/sitebots/{BID}/webhooks/{WID}").json() == {"deleted": True, "used_by": 2}
    assert client.post(f"/sitebots/{BID}/webhooks/{WID}/test").json() == {
        "said": "Sent. Your server answered 200."}
    assert all(s[1] == "owner@example.com" for s in seen)


def test_a_bad_id_is_404(client):
    assert client.patch(f"/sitebots/{BID}/webhooks/nope", json={"name": "x"}).status_code == 404
    assert client.delete(f"/sitebots/{BID}/webhooks/nope").status_code == 404
    assert client.post(f"/sitebots/nope/webhooks/{WID}/test").status_code == 404


def test_a_refused_address_is_a_400_with_the_sentence(client, monkeypatch):
    async def add(email, bid, body):
        raise acts.Invalid("The webhook address must start with https://.")
    monkeypatch.setattr(hooks, "add", add)
    r = client.post(f"/sitebots/{BID}/webhooks", json={"name": "x", "url": "http://a"})
    assert r.status_code == 400 and "https" in r.json()["detail"]
