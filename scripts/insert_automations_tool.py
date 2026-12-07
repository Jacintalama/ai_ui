"""Update the "Automations" tool through Open WebUI's API.

  OPENWEBUI_URL=... OPENWEBUI_API_KEY=sk-... python3 scripts/insert_automations_tool.py

Through the API and never by SQL on `content`: a model is shown only the
row's `specs`, which Open WebUI builds from the code on an update. The update
replaces the row's access grants, so the ones it has are sent back with it.
Afterwards it checks that the specs and the grants are what they should be.
"""
import json
import os
import sys
import urllib.error
import urllib.request

BASE = os.environ.get("OPENWEBUI_URL", "http://localhost:3000")
KEY = os.environ.get("OPENWEBUI_API_KEY", "")
TOOL = "/api/v1/tools/id/automations"
if not KEY:
    sys.exit("OPENWEBUI_API_KEY is required")

SRC = open(os.environ.get("TOOL_FILE") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "open-webui-functions",
    "automations_tool.py"), encoding="utf-8").read()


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


def grants(tool):
    return sorted((g["principal_type"], g["principal_id"], g["permission"])
                  for g in tool.get("access_grants") or [])


status, before = call(TOOL)
if status != 200 or not before:
    sys.exit("could not read the tool (%s)" % status)
if not before.get("access_grants"):
    sys.exit("the tool came back with no access grants; an update would hide "
             "it from everybody, so nothing was changed")

status, out = call(TOOL + "/update", {
    "id": "automations", "name": before["name"], "content": SRC,
    "meta": before.get("meta") or {}, "access_grants": before["access_grants"]})
if status != 200 or not out:
    sys.exit("update failed (%s)" % status)

_, after = call(TOOL)
spec = next(s for s in after["specs"] if s["name"] == "create_automation")
args = set(spec["parameters"]["properties"])
print("updated. methods:", sorted(s["name"] for s in after["specs"]))
print("create_automation takes:", sorted(args))
problems = []
if not {"trigger", "watch", "board"} <= args:
    problems.append("the specs do not have the new arguments")
if grants(after) != grants(before):
    problems.append("the access grants changed: %s" % grants(after))
if problems:
    sys.exit("; ".join(problems))
