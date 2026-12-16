"""Exercise agent knowledge on a disposable local Docker stack with the fake model."""
from uuid import uuid4

from bs4 import BeautifulSoup
import httpx
from playwright.sync_api import expect, sync_playwright

from dev_check import BASE, read_env, signin


def ask(api, agent):
    chat = "/tasks/agents/chat/"
    query = {"agent": agent}
    api.post(chat + "send", data={**query, "message": "scene:knowledge What is our badge phrase?"}
             ).raise_for_status()
    api.get(chat + "stream", params=query).raise_for_status()
    thread = api.get(chat + "thread", params=query).raise_for_status()
    messages = BeautifulSoup(thread.text, "html.parser").select(".am.agent")
    assert messages, "Agent chat finished without a saved answer"
    bubble = messages[-1]
    feedback = bubble.select_one(".reply-feedback")
    assert feedback, "Completed answer is missing its feedback control"
    path = f"{chat}{feedback['data-chat-id']}/replies/{feedback['data-reply-id']}/feedback"
    return bubble.select_one(".atext").get_text(), path


def run():
    env = read_env()
    assert env.get("LOCAL_MODEL", "fake") == "fake", "Run on the isolated fake-model stack"
    token, status = signin(env)
    assert token, f"Dev sign-in returned {status}"
    run_id = uuid4().hex[:12]
    agent = "agent-knowledge-" + run_id
    title = "Badge instructions " + run_id
    url = "/api/tasks/agents/" + agent + "/knowledge"
    old, updated, corrected = [f"Our badge phrase is {word}-{run_id}." for word in ("cedar","pine","birch")]
    with httpx.Client(base_url=BASE, timeout=100, headers={
        "Authorization": "Bearer " + token, "Accept-Encoding": "identity",
    }) as api, sync_playwright() as pw:
        api.post("/api/v1/models/create", json={
            "id": agent, "name": "Knowledge tester", "base_model_id": "fake-agent",
            "meta": {"role": "Researcher", "agent_instructions": "Answer the question."},
            "params": {"system": "You are Knowledge tester."}, "access_grants": [], "is_active": True,
        }).raise_for_status()
        stranger = api.post("/api/v1/auths/add", json={
            "email": f"kb-{run_id}@example.test", "password": "Test!" + uuid4().hex,
            "name": "Other user", "role": "user",
        }).raise_for_status().json()
        other = {"Authorization": "Bearer " + stranger["token"]}
        browser = pw.chromium.launch()
        context = browser.new_context(storage_state={"cookies": [], "origins": [{
            "origin": BASE, "localStorage": [{"name":"token","value":token}]
        }]})
        page = context.new_page()
        try:
            page.goto(BASE + "/tasks/static/agent-knowledge.html?agent=" + agent)
            page.get_by_role("button", name="Upload document").click()
            page.get_by_label("Document", exact=True).set_input_files({
                "name":"badge.txt","mimeType":"text/plain","buffer":old.encode()})
            page.get_by_label("Title", exact=True).fill(title)
            page.get_by_role("button", name="Save", exact=True).click()
            expect(page.get_by_role("button", name=title)).to_be_visible()
            assert api.get(url, headers=other).status_code == 403
            answer, feedback_url = ask(api, agent)
            assert old in answer and title in answer, answer
            assert api.get(feedback_url, headers=other).status_code in (403,404)
            api.post(feedback_url, json={"rating":"unhelpful"}).raise_for_status()
            api.post(feedback_url, json={"scope":"badge phrase","correction":corrected,
                                         "expected_version":0}).raise_for_status()
            assert api.get(feedback_url).raise_for_status().json()["rating"] == "unhelpful"
            api.post("/tasks/agents/chat/clear", data={"agent":agent}).raise_for_status()
            answer, _ = ask(api, agent)
            assert corrected in answer and old not in answer, answer
            sources = api.get(url).raise_for_status().json()["sources"]
            correction = next(s for s in sources if s["kind"] == "correction")
            api.delete(f"{url}/{correction['id']}", params={"version":correction["version"]}).raise_for_status()
            page.get_by_role("button", name=title).click()
            expect(page.get_by_label("Source text")).to_have_value(old)
            page.get_by_label("Document", exact=True).set_input_files({
                "name":"badge.txt","mimeType":"text/plain","buffer":updated.encode()})
            page.get_by_role("button",name="Save",exact=True).click()
            expect(page.get_by_role("dialog")).to_be_hidden()
            answer, _ = ask(api, agent)
            assert updated in answer and old not in answer, answer
            page.get_by_role("button", name=title).click()
            page.once("dialog", lambda d: d.accept())
            page.get_by_role("button", name="Delete source").click()
            expect(page.get_by_role("button", name=title)).to_have_count(0)
            answer, _ = ask(api, agent)
            assert "couldn't verify" in answer.lower() and run_id not in answer, answer
            print("PASS upload, owner isolation, answer citation, rating, correction in a new chat, replacement and deletion")
        finally:
            browser.close()
            api.post("/api/v1/models/model/delete", json={"id":agent}).raise_for_status()
            api.delete("/api/v1/users/" + stranger["id"]).raise_for_status()


if __name__ == "__main__":
    run()
