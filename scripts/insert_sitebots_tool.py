"""Create or update the "Website chatbots" tool through Open WebUI's API.

  OPENWEBUI_URL=... OPENWEBUI_API_KEY=sk-... python3 scripts/insert_sitebots_tool.py

Through the API and never by SQL on `content`: a model sees only the row's
`specs`, which Open WebUI builds from the code. A new row gets the same
access grants as the Automations tool, so the same people can use it; an
update sends the row's own grants back, because an update replaces them.
"""
import json
import os
import sys
import urllib.error
import urllib.request

BASE = os.environ.get("OPENWEBUI_URL", "http://localhost:3000")
KEY = os.environ.get("OPENWEBUI_API_KEY", "")
ID = "sitebots"
METHODS = {"list_my_website_chatbots", "show_my_website_chats", "put_agent_on_my_website",
           "create_website_chatbot_test_page", "enable_website_chatbot",
           "disable_website_chatbot", "update_website_chatbot"}
if not KEY:
    sys.exit("OPENWEBUI_API_KEY is required")
SRC = open(os.environ.get("TOOL_FILE") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "open-webui-functions",
    "sitebots_tool.py"), encoding="utf-8").read()


def call(path, payload=None):
    req = urllib.request.Request(
        BASE + path, data=json.dumps(payload).encode() if payload is not None else None,
        headers={"Authorization": "Bearer " + KEY, "Content-Type": "application/json"},
        method="GET" if payload is None else "POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read() or "null")
    except urllib.error.HTTPError as e:
        return e.code, {}


status, before = call("/api/v1/tools/id/" + ID)
if status == 200 and before:
    grants, meta, name = before.get("access_grants") or [], before.get("meta") or {}, before["name"]
    if not grants:
        sys.exit("the tool has no access grants; nothing was changed")
    status, out = call("/api/v1/tools/id/%s/update" % ID, {
        "id": ID, "name": name, "content": SRC, "meta": meta, "access_grants": grants})
else:
    st, model = call("/api/v1/tools/id/automations")
    grants = (model or {}).get("access_grants") or []
    if st != 200 or not grants:
        sys.exit("could not read the Automations tool's grants (%s)" % st)
    meta = {"description": "Your website chatbots from the chat: see them, make a test page, "
                           "switch them on or off, change them, and see their chats and leads."}
    status, out = call("/api/v1/tools/create", {
        "id": ID, "name": "Website chatbots", "content": SRC, "meta": meta,
        "access_grants": grants})
if status != 200 or not out:
    sys.exit("save failed (%s)" % status)
_, after = call("/api/v1/tools/id/" + ID)
got = {s["name"] for s in after.get("specs") or []}
print("saved. methods:", sorted(got))
if not METHODS <= got:
    sys.exit("missing from specs: %s" % sorted(METHODS - got))
