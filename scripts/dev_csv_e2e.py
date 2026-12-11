"""Exercise CSV attachments, saved Creations, and PPTX downloads on the local dev stack.

    bash scripts/dev_up.sh up
    python scripts/dev_csv_e2e.py
"""
from contextlib import ExitStack
import re
from uuid import uuid4

import httpx
from playwright.sync_api import expect, sync_playwright
from pptx import Presentation

from dev_check import BASE, REPO, read_env, signin


CSV = b'Team,Status\r\nNorth,Open\r\n"West, coast",Done\r\nNorth,Done\r\n'
CREATIONS = "/api/tasks/creations"
ARTIFACT = re.compile(r"\[aiui-artifact\]:\s*#creation/([\da-f-]{36})\.(\d+)")


def run():
    token, status = signin(read_env())
    if not token:
        raise RuntimeError(f"Dev sign-in failed (HTTP {status})")
    tag = uuid4().hex
    name = f"orders-{tag}.csv"
    # The dev stack normally has only a fake model. Register the real pipe
    # under a unique ID and remove it after the run, leaving existing models alone.
    pipe_id = "csv_e2e_" + tag
    with httpx.Client(base_url=BASE, headers={"Authorization": "Bearer " + token},
                      timeout=90) as api, ExitStack() as cleanup:
        def delete(path):
            api.delete(path).raise_for_status()

        fn = "/api/v1/functions/id/" + pipe_id
        pipe = (REPO / "open-webui-functions/auto_router_pipe.py").read_text(encoding="utf-8")
        # These setup responses can contain the full pipe source. Ask for
        # plain bytes on the administrative requests through the dev gateway.
        plain = {"Accept-Encoding": "identity"}
        api.post("/api/v1/functions/create", headers=plain, json={
            "id": pipe_id, "name": "CSV test", "content": pipe, "meta": {},
        }).raise_for_status()
        cleanup.callback(delete, fn + "/delete")
        if not api.get(fn, headers=plain).raise_for_status().json()["is_active"]:
            api.post(fn + "/toggle", headers=plain).raise_for_status()
        model = pipe_id + ".auto"
        # With model access controls enabled, chat also needs an owned model
        # record. Installing the function alone only adds it to the model list.
        api.post("/api/v1/models/create", headers=plain, json={
            "id": model, "name": "CSV test", "base_model_id": None,
            "meta": {}, "params": {}, "access_grants": [], "is_active": True,
        }).raise_for_status()

        def remove_model():
            api.post("/api/v1/models/model/delete", json={"id": model}).raise_for_status()

        cleanup.callback(remove_model)
        models = api.get("/api/models", headers=plain, params={"refresh": "true"}).raise_for_status().json()["data"]
        assert model in {item["id"] for item in models}, "Test pipe was not available to Main Chat"

        upload = api.post("/api/v1/files/", params={"process": "false"},
                          files={"file": (name, CSV, "text/csv")}).raise_for_status().json()
        file_id = upload["id"]
        cleanup.callback(delete, "/api/v1/files/" + file_id)
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            context = browser.new_context(storage_state={"cookies": [], "origins": [
                {"origin": BASE, "localStorage": [{"name": "token", "value": token}]}
            ]})
            viewer = context.new_page()
            for kind, prompt in (("data", "Make a dashboard from this CSV"),
                                 ("slides", "Make a presentation from this CSV")):
                response = api.post("/api/chat/completions", json={
                    "model": model, "stream": False,
                    "messages": [{"role": "user", "content": prompt}],
                    "files": [{"type": "file", "id": file_id, "name": name,
                               "file": {"id": file_id, "filename": name}}],
                })
                assert response.is_success, f"Main Chat HTTP {response.status_code}: {response.text[:300]}"
                content = response.json()["choices"][0]["message"]["content"]
                marker = ARTIFACT.search(content)
                assert marker, f"Main Chat did not return a saved {kind} creation: {content[:300]}"
                cid, version = marker.groups()
                cleanup.callback(delete, f"{CREATIONS}/{cid}")
                stored = api.get(f"{CREATIONS}/{cid}?v={version}").raise_for_status().json()
                assert (stored["kind"], stored["status"]) == (kind, "ready")
                viewer.goto(f"{BASE}/tasks/static/creations.html?id={cid}&v={version}")
                report = viewer.frame_locator("#stage iframe")
                expect(report.get_by_text(name, exact=True)).to_be_visible()
                viewer.reload()
                expect(report.get_by_text("3 Rows", exact=True)).to_be_visible()
                if kind == "slides":
                    report.get_by_role("button", name="Next slide").click()
                table = report.get_by_role("table", name="Team", exact=True)
                expect(table.get_by_role("row", name="North 2", exact=True)).to_be_visible()
                expect(table.get_by_role("row", name="West, coast 1", exact=True)).to_be_visible()
                if kind == "slides":
                    with viewer.expect_download() as pending:
                        viewer.get_by_role("button", name="Download PPTX").click()
                    download = pending.value
                    assert download.suggested_filename.endswith(".pptx")
                    deck = Presentation(str(download.path()))
                    notes = [s.notes_slide.notes_text_frame.text for s in deck.slides]
                    assert name in notes[0] and "3 Rows" in notes[0]
                    chart_notes = next(text for text in notes if "West, coast" in text)
                    assert re.search(r"North\s+2\b", chart_notes)
                    assert re.search(r"West, coast\s+1\b", chart_notes)
                print(f"PASS: saved and reopened CSV {kind}; both category counts matched.")
            context.close()
            browser.close()


if __name__ == "__main__":
    run()
