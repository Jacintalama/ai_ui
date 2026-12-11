"""Install or update the "Creations" tool through Open WebUI's API.

  OPENWEBUI_URL=... OPENWEBUI_API_KEY=sk-... python3 scripts/insert_creations_tool.py

Through the API and never by SQL: a model is shown only the row's `specs`,
which Open WebUI builds from the code. A new tool is readable by everybody; an
update sends the grants it has back, because an update replaces them.
"""
import json
import os
import sys
import urllib.error
import urllib.request

BASE = os.environ.get("OPENWEBUI_URL", "http://localhost:3000")
KEY = os.environ.get("OPENWEBUI_API_KEY", "")
TOOL = "/api/v1/tools/id/creations"
if not KEY:
    sys.exit("OPENWEBUI_API_KEY is required")

SRC = open(os.environ.get("TOOL_FILE") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "open-webui-functions",
    "creations_tool.py"), encoding="utf-8").read()


def call(path, payload=None):
    req = urllib.request.Request(
        BASE + path, data=json.dumps(payload).encode() if payload is not None else None,
        headers={"Authorization": "Bearer " + KEY, "Content-Type": "application/json"},
        method="GET" if payload is None else "POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read() or "null")
    except urllib.error.HTTPError as e:
        return e.code, {}


status, before = call(TOOL)
there = status == 200 and before
grants = (before.get("access_grants") if there else None) or [
    {"principal_type": "user", "principal_id": "*", "permission": "read"}]
status, out = call(TOOL + "/update" if there else "/api/v1/tools/create", {
    "id": "creations", "name": "Creations", "content": SRC,
    "meta": {"description": "Make presentations, pages and small tools in the chat"},
    "access_grants": grants})
if status != 200 or not out:
    sys.exit("failed (%s)" % status)

_, after = call(TOOL)
names = sorted(s["name"] for s in after["specs"])
print("updated" if there else "created", names)
print("grants:", [(g["principal_type"], g["principal_id"], g["permission"])
                  for g in after.get("access_grants") or []])
if not {"make_creation", "make_github_pr_report", "change_creation", "list_my_creations"} <= set(names):
    sys.exit("the specs do not have every method")
if not after.get("access_grants"):
    sys.exit("nobody can read it: the grants were not kept")
