"""Score 20 pre-labelled citations on the local Docker stack with the fake model.

Run after bash scripts/dev_up.sh up. Admin credentials provision disposable
accounts. Every chat, document operation, and source click runs as role=user.
"""
from contextlib import ExitStack
from dataclasses import replace
import re
from uuid import uuid4

import httpx
from playwright.sync_api import expect, sync_playwright

from citation_cases import CASES, facilities_pdf
from dev_check import BASE, read_env, signin
from dev_e2e import send


def client(stack, token):
    return stack.enter_context(httpx.Client(base_url=BASE, timeout=90, headers={
        "Authorization": "Bearer " + token, "Accept-Encoding": "identity",
    }))


def account(stack, admin, name):
    row = admin.post("/api/v1/auths/add", json={
        "email": f"citation-{uuid4().hex}@example.test", "password": "Test!" + uuid4().hex,
        "name": name, "role": "user",
    }).raise_for_status().json()
    stack.callback(lambda: admin.delete("/api/v1/users/" + row["id"]).raise_for_status())
    assert row["role"] == "user"
    return row


def allow_model(stack, admin, owner):
    # Grant the regular tester read access to the disposable backend model.
    model = "fake-agent"
    endpoint = "/api/v1/models/model"
    current = admin.get(endpoint, params={"id": model})
    absent = current.status_code == 404
    grants = [] if absent else current.raise_for_status().json()["access_grants"]

    def update(grants):
        admin.post(endpoint + "/access/update", json={
            "id": model, "name": model, "access_grants": grants,
        }).raise_for_status()

    update([*grants, {"principal_type": "user", "principal_id": owner["id"], "permission": "read"}])
    if absent:
        stack.callback(lambda: admin.post(endpoint + "/delete", json={"id": model}).raise_for_status())
    else:
        stack.callback(update, grants)


def setup_agent(stack, admin, owner, api):
    group = admin.post("/api/v1/groups/create", json={
        "name": "Citation testers " + uuid4().hex[:8], "description": "Disposable local test",
        "permissions": {"workspace": {"models": True}},
    }).raise_for_status().json()
    path = "/api/v1/groups/id/" + group["id"]
    stack.callback(lambda: admin.delete(path + "/delete").raise_for_status())
    admin.post(path + "/users/add", json={"user_ids": [owner["id"]]}).raise_for_status()
    allow_model(stack, admin, owner)
    agent = "agent-citation-" + uuid4().hex[:8]
    api.post("/api/v1/models/create", json={
        "id": agent, "name": "Citation reader", "base_model_id": "fake-agent",
        "meta": {"role": "Researcher", "llm": "fake-agent"}, "params": {"system": "Answer the question."},
        "access_grants": [], "is_active": True,
    }).raise_for_status()
    stack.callback(lambda: api.post("/api/v1/models/model/delete", json={"id": agent}).raise_for_status())
    return agent


def upload(api, url, page, agent):
    pdf = next(case for case in CASES if case.page)
    page.goto(BASE + "/tasks/static/agent-knowledge.html?agent=" + agent)
    page.get_by_role("button", name="Upload document").click()
    page.get_by_label("Document", exact=True).set_input_files({
        "name": "facilities.pdf", "mimeType": "application/pdf", "buffer": facilities_pdf(),
    })
    page.get_by_label("Title", exact=True).fill(pdf.title)
    with page.expect_response(lambda r: r.url == BASE + url + "/upload" and r.request.method == "POST") as upload_result:
        page.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_role("button", name=pdf.title, exact=True)).to_be_visible()
    docs = {pdf.title: upload_result.value.json()["source"]}
    for case in CASES:
        if case.page is None:
            docs[case.title] = api.post(url, json={"title": case.title, "text": case.body()}
                                        ).raise_for_status().json()["source"]
    return docs


def remove_sources(api, url):
    for source in api.get(url).raise_for_status().json()["sources"]:
        api.delete(f"{url}/{source['id']}", params={"version": source["version"]}).raise_for_status()


def view(page, bubble, path):
    with page.expect_response(lambda r: path + "/passages/" in r.url) as request:
        bubble.get_by_role("button", name="View source", exact=True).click()
    return request.value, page.get_by_role("dialog").filter(visible=True)


def inspect(page, case, path, version):
    send(page, "scene:citation " + case.question)
    bubble = page.locator("#agent-thread .am.agent").filter(has_text=case.quote).last
    expect(bubble.locator(".atext")).to_contain_text(case.quote, timeout=60000)
    response, dialog = view(page, bubble, path)
    assert response.status == 200, response.status
    data = response.json()
    assert (data["title"], data["version"], data["page"]) == (case.title, version, case.page)
    expect(dialog).to_contain_text(case.title)
    if case.page:
        expect(dialog.get_by_role("status")).to_contain_text(re.compile(rf"\bpage\s+{case.page}\b", re.I))
        canvas = dialog.get_by_role("img", name=f"Original PDF page {case.page}", exact=True)
        expect(canvas).to_be_visible(timeout=20000)
        highlight = dialog.locator("[data-citation-highlight]").first
        expect(highlight).to_be_visible()
        box, rect = canvas.bounding_box(), highlight.bounding_box()
        assert box["x"] <= rect["x"] < rect["x"] + rect["width"] <= box["x"] + box["width"] + 1
        assert box["y"] <= rect["y"] < rect["y"] + rect["height"] <= box["y"] + box["height"] + 1
        # The PDF oracle places three lines 18 points apart. Check the marked
        # sentence itself, including its horizontal extent, in PDF coordinates.
        from reportlab.lib.pagesizes import A4
        from reportlab.pdfbase.pdfmetrics import stringWidth
        left = (rect["x"] - box["x"]) / box["width"] * A4[0]
        width = rect["width"] / box["width"] * A4[0]
        center_from_bottom = (1 - (rect["y"] + rect["height"] / 2 - box["y"]) / box["height"]) * A4[1]
        assert abs(center_from_bottom - 726) < 7, (case.label, center_from_bottom)
        assert abs(left - 54) < 4 and abs(width - stringWidth(case.quote, "Helvetica", 12)) < 5, (left, width)
    expect(dialog.locator("mark")).to_have_text(case.quote)
    text = " ".join(dialog.inner_text().split())
    assert text.index(case.before) < text.index(case.quote) < text.index(case.after), text
    dialog.get_by_role("button", name="Close", exact=True).click()
    expect(dialog).to_be_hidden()
    return bubble, response.url


def check_unavailable(page, bubble, path, expected, quote):
    response, dialog = view(page, bubble, path)
    assert response.status == expected, response.status
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text(re.compile("changed|updated|replaced|unavailable|deleted|removed|no longer|not found", re.I))
    expect(dialog.locator("mark")).to_have_count(0)
    expect(dialog).not_to_contain_text(quote)
    dialog.get_by_role("button", name="Close", exact=True).click()


def saved_pdf_workflow(page, agent, doc, other):
    original = next(case for case in CASES if case.page == 1)
    path = f"/api/tasks/agents/{agent}/knowledge/{doc['id']}"
    page.reload(wait_until="domcontentloaded")
    roster_row = page.locator(f'.roster-row[data-agent-id="{agent}"]')
    expect(roster_row).to_be_visible()
    if page.locator("#ap-agent").input_value() != agent:
        roster_row.click()
    saved = page.locator("#agent-thread .am.agent").filter(has_text=original.quote).last
    response, dialog = view(page, saved, path)
    assert response.status == 200
    expect(dialog.get_by_role("img", name="Original PDF page 1")).to_be_visible(timeout=20000)
    expect(dialog.locator("mark")).to_have_text(original.quote)
    dialog.get_by_role("button", name="Close", exact=True).click()
    assert other.get(path + "/pdf", params={"version": doc["version"]}).status_code == 403

    knowledge = page.context.new_page()
    try:
        knowledge.goto(BASE + "/tasks/static/agent-knowledge.html?agent=" + agent)
        source = knowledge.get_by_role("button", name=doc["title"], exact=True)
        source.click()
        editor = knowledge.get_by_role("dialog", name="Edit source")
        expect(editor).to_be_visible()
        revised = replace(original, quote="The archives close at seven.")
        editor.get_by_label("Document", exact=True).set_input_files({
            "name": "updated-facilities.pdf", "mimeType": "application/pdf",
            "buffer": facilities_pdf([revised]),
        })
        editor.get_by_role("button", name="Save", exact=True).click()
        expect(knowledge.get_by_role("status")).to_have_text("Source saved.")
        check_unavailable(page, saved, path, 409, original.quote)
        fresh, _ = inspect(page, revised, path, doc["version"] + 1)

        source.click()
        knowledge.once("dialog", lambda confirmation: confirmation.accept())
        knowledge.get_by_role("button", name="Delete source", exact=True).click()
        expect(source).to_have_count(0)
        check_unavailable(page, saved, path, 404, original.quote)
        check_unavailable(page, fresh, path, 404, revised.quote)
        print("PASS reopened chat, private PDF, revised PDF answer and deletion of both citations", flush=True)
    finally:
        knowledge.close()


def run():
    env = read_env()
    assert env.get("LOCAL_MODEL", "fake") == "fake", "Run on the disposable fake-model stack"
    token, status = signin(env)
    assert token, f"Dev sign-in returned {status}"
    with ExitStack() as stack:
        admin = client(stack, token)
        owner = account(stack, admin, "Citation owner")
        stranger = account(stack, admin, "Other reader")
        api = client(stack, owner["token"])
        other = client(stack, stranger["token"])
        agent = setup_agent(stack, admin, owner, api)
        url = f"/api/tasks/agents/{agent}/knowledge"
        stack.callback(remove_sources, api, url)
        pw = stack.enter_context(sync_playwright())
        browser = pw.chromium.launch()
        stack.callback(browser.close)
        context = browser.new_context(storage_state={"cookies": [], "origins": [{
            "origin": BASE, "localStorage": [{"name": "token", "value": owner["token"]}],
        }]})
        context.add_cookies([{"name": "token", "value": owner["token"], "url": BASE}])
        page = context.new_page()
        docs = upload(api, url, page, agent)
        page.goto(BASE + "/tasks/agents", wait_until="domcontentloaded")
        with page.expect_response(lambda r: "/tasks/agents/chat/thread?agent=" + agent in r.url):
            page.locator(f'.roster-row[data-agent-id="{agent}"]').click()
        expect(page.locator("#ap-who")).to_have_text("Citation reader")
        passed = 0
        archived = None
        for case in CASES:
            doc = docs[case.title]
            path = f"{url}/{doc['id']}"
            try:
                bubble, address = inspect(page, case, path, doc["version"])
                archived = case, doc, path, bubble, address
                passed += 1
                print(f"PASS {case.label} ({case.page or 'note'})", flush=True)
            except Exception as error:
                print(f"FAIL {case.label}: {error}", flush=True)
                close = page.get_by_role("dialog").get_by_role("button", name="Close", exact=True)
                if close.is_visible():
                    close.click()
        print(f"One-click citations, deterministic model: {passed}/{len(CASES)}", flush=True)
        if archived:
            case, doc, path, bubble, address = archived
            assert other.get(address).status_code == 403, "non-owner passage access"
            if case.page is None:
                updated = api.put(path, json={"version": doc["version"], "title": doc["title"],
                    "text": "Replacement copy for verification."}).raise_for_status().json()["source"]
                check_unavailable(page, bubble, path, 409, case.quote)
                api.delete(path, params={"version": updated["version"]}).raise_for_status()
                check_unavailable(page, bubble, path, 404, case.quote)
                print("PASS non-owner, replacement and deletion", flush=True)
        assert passed == len(CASES)
        saved_pdf_workflow(page, agent, docs[CASES[0].title], other)


if __name__ == "__main__":
    run()
