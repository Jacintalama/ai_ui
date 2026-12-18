"""Website chatbots (site_chatbot.py).

The owner, signed in:
    GET    /api/tasks/sitebots               yours
    POST   /api/tasks/sitebots               {url, name?} read the site, write the facts
    GET    /api/tasks/sitebots/{id}
    GET    /api/tasks/sitebots?agent=<id>    the ones that agent looks after
    PATCH  /api/tasks/sitebots/{id}          facts (+ pages), name, greeting, colour,
                                             domains, daily_cap, enabled, agent_id
    POST   /api/tasks/sitebots/{id}/reread   fresh facts from the site, not saved
    POST   /api/tasks/sitebots/{id}/ask      the preview, on or off, with its own
                                             daily limit apart from the visitors'
    POST   /api/tasks/sitebots/{id}/lead/try the preview's form: checked, never kept
    DELETE /api/tasks/sitebots/{id}
    GET    /api/tasks/sitebots/{id}/chats             kept visitor chats, newest first
    GET    /api/tasks/sitebots/{id}/chats/{cid}       one, every turn
    DELETE /api/tasks/sitebots/{id}/chats[/{cid}]     all of them, or one
    GET    /api/tasks/sitebots/{id}/leads[?new=1]     what visitors left in the form
    GET    /api/tasks/sitebots/{id}/leads.csv         the same, for a spreadsheet
    PATCH  /api/tasks/sitebots/{id}/leads/{lid}       {status: new|done}
    DELETE /api/tasks/sitebots/{id}/leads/{lid}
    GET    /api/tasks/sitebots/{id}/activity          30 days in numbers, what it was unsure of
    GET    /api/tasks/sitebots/{id}/actions           what it can do for a visitor (site_actions)
    POST   /api/tasks/sitebots/{id}/actions           {kind, name, use_when, rows?, url?,
                                                       webhook_id?, instruction?}
    PATCH  /api/tasks/sitebots/{id}/actions/{aid}     name, use_when, rows, url, enabled,
                                                      webhook_id, instruction
    DELETE /api/tasks/sitebots/{id}/actions/{aid}
    POST   /api/tasks/sitebots/{id}/actions/{aid}/try a webhook action's form in the preview:
                                                      checked, never sent
    GET    /api/tasks/sitebots/{id}/webhooks          saved outgoing webhooks (site_webhooks)
    POST   /api/tasks/sitebots/{id}/webhooks          {name, url}
    PATCH  /api/tasks/sitebots/{id}/webhooks/{wid}    name, url (the secret never changes)
    DELETE /api/tasks/sitebots/{id}/webhooks/{wid}    {deleted, used_by}; its send actions go off
    GET    /api/tasks/sitebots/{id}/action-tools      the apps an action may use (site_action_tool)
    POST   /api/tasks/sitebots/{id}/actions/{aid}/try-fill  what a form would become; runs nothing
    POST   /api/tasks/sitebots/{id}/webhooks/{wid}/test  a signed sitebot.test event

A visitor, from the owner's site (public; the key only names the chatbot):
    GET     /api/tasks/sitebot/{key}/config  name, greeting, colour, leads, notice
    POST    /api/tasks/sitebot/{key}/ask     {messages, chat?, page?}
    POST    /api/tasks/sitebot/{key}/lead    {name, email?, phone?, message?, chat?, page?}
    POST    /api/tasks/sitebot/{key}/action/{aid}  the same form, for a webhook action
    OPTIONS the same four, for the browser's cross-site check

Another server (public; the hook key IS the secret):
    POST    /api/tasks/sitebot/hook/{hook_key}  {message} or {messages}

A visitor has VISITOR_HOURLY answers an hour on each chatbot, counted by
their address (site_chatbot.visitor_address), on top of the daily cap.

Answered only when the chatbot is on, and in a browser only when the page's
Origin is one of its domains. Off, unknown and a wrong site all read the
same: 404, so a key says nothing about whether it exists.
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

import site_actions
import site_webhooks
import site_chatbot as bots
import site_leads
from auth import CurrentUser, current_user

logger = logging.getLogger(__name__)

router = APIRouter()


class MakeBody(BaseModel):
    url: str = Field(..., max_length=500)
    name: str = Field("", max_length=80)
    agent_id: str = Field("", max_length=120)


class AskBody(BaseModel):
    messages: list = Field(default_factory=list, max_length=60)
    #: The bubble's random id for this browser tab, so its turns are kept as one chat.
    chat: str = Field("", max_length=80)
    page: str = Field("", max_length=2000)


class LeadBody(BaseModel):
    name: str = Field("", max_length=400)
    email: str = Field("", max_length=600)
    phone: str = Field("", max_length=200)
    message: str = Field("", max_length=4000)
    chat: str = Field("", max_length=80)
    page: str = Field("", max_length=2000)
    #: Hidden in the form: people leave it empty, scripts fill it.
    company_site: str = Field("", max_length=400)


class LeadMark(BaseModel):
    status: str = Field(..., max_length=10)


class HookBody(BaseModel):
    message: str = Field("", max_length=bots.MAX_MESSAGE * 2)
    messages: list = Field(default_factory=list, max_length=60)


def _shown(bot: dict) -> dict:
    out = {k: v for k, v in bot.items() if k != "user_email"}
    out["domains"] = list(out.get("domains") or [])
    out["pages"] = list(out.get("pages") or [])
    return out


def _refused(exc: bots.Refused) -> HTTPException:
    return HTTPException(status_code=400, detail=str(exc))


# --- the owner ---------------------------------------------------------------------

@router.get("/sitebots")
async def list_mine(agent: str = "", user: CurrentUser = Depends(current_user)):
    return {"bots": [_shown(b) for b in await bots.list_for(user.email, agent[:120])]}


@router.post("/sitebots")
async def make(body: MakeBody, user: CurrentUser = Depends(current_user)):
    try:
        return _shown(await bots.make(user.email, body.url, body.name, body.agent_id))
    except bots.Refused as exc:
        raise _refused(exc) from None


@router.get("/sitebots/{bid}")
async def one(bid: str, user: CurrentUser = Depends(current_user)):
    bot = await bots.get(user.email, bid)
    if not bot:
        raise HTTPException(status_code=404, detail="That chatbot was not found.")
    return _shown(bot)


@router.patch("/sitebots/{bid}")
async def change(bid: str, body: dict, user: CurrentUser = Depends(current_user)):
    try:
        return _shown(await bots.update(user.email, bid, body or {}))
    except bots.Refused as exc:
        raise _refused(exc) from None


@router.post("/sitebots/{bid}/test-page")
async def test_page(bid: str, user: CurrentUser = Depends(current_user)):
    """A page with the chatbot on it, to try it as a visitor (site_test_page.py)."""
    import site_test_page
    try:
        return await site_test_page.make(user.email, bid)
    except bots.Refused as exc:
        raise _refused(exc) from None


@router.post("/sitebots/{bid}/reread")
async def reread(bid: str, user: CurrentUser = Depends(current_user)):
    try:
        return await bots.reread(user.email, bid)
    except bots.Refused as exc:
        raise _refused(exc) from None


@router.post("/sitebots/{bid}/ask")
async def preview(bid: str, body: AskBody, user: CurrentUser = Depends(current_user)):
    bot = await bots.get(user.email, bid)
    if not bot:
        raise HTTPException(status_code=404, detail="That chatbot was not found.")
    bot["user_email"] = user.email
    return await bots.reply(bot, body.messages, preview=True)


@router.post("/sitebots/{bid}/lead/try")
async def preview_lead(bid: str, body: LeadBody, user: CurrentUser = Depends(current_user)):
    """The preview's form: checked as a visitor's would be, kept nowhere and
    sent to nobody, so the owner can try it without making a lead."""
    bot = await bots.get(user.email, bid)
    if not bot:
        raise HTTPException(status_code=404, detail="That chatbot was not found.")
    try:
        lead = site_leads.clean_lead(body.model_dump())
    except site_leads.Invalid as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return {"thanks": site_leads.thanks(bot["name"], lead["name"]) +
            " (Preview: nothing was kept.)"}


@router.delete("/sitebots/{bid}")
async def remove(bid: str, user: CurrentUser = Depends(current_user)):
    if not await bots.delete(user.email, bid):
        raise HTTPException(status_code=404, detail="That chatbot was not found.")
    return {"deleted": bid}


# --- what it can do for a visitor (site_actions) -----------------------------------

def _action_error(exc: Exception) -> HTTPException:
    if isinstance(exc, LookupError):
        return HTTPException(status_code=404, detail=str(exc))
    return HTTPException(status_code=400, detail=str(exc))


@router.get("/sitebots/{bid}/actions")
async def list_actions(bid: str, user: CurrentUser = Depends(current_user)):
    await _mine(user.email, bid)
    return {"actions": await site_actions.list_for(user.email, bid)}


@router.post("/sitebots/{bid}/actions")
async def add_action(bid: str, body: dict, user: CurrentUser = Depends(current_user)):
    await _mine(user.email, bid)
    try:
        return await site_actions.add(user.email, bid, body)
    except (site_actions.Invalid, LookupError) as exc:
        raise _action_error(exc) from None


@router.patch("/sitebots/{bid}/actions/{aid}")
async def change_action(bid: str, aid: str, body: dict,
                        user: CurrentUser = Depends(current_user)):
    if not bots.is_id(aid):
        raise HTTPException(status_code=404, detail="That action was not found.")
    await _mine(user.email, bid)
    try:
        return await site_actions.update(user.email, bid, aid, body)
    except (site_actions.Invalid, LookupError) as exc:
        raise _action_error(exc) from None


@router.delete("/sitebots/{bid}/actions/{aid}")
async def remove_action(bid: str, aid: str, user: CurrentUser = Depends(current_user)):
    if not bots.is_id(aid) or not await site_actions.delete(user.email, bid, aid):
        raise HTTPException(status_code=404, detail="That action was not found.")
    return {"deleted": aid}


@router.post("/sitebots/{bid}/actions/{aid}/try")
async def try_action(bid: str, aid: str, body: LeadBody,
                     user: CurrentUser = Depends(current_user)):
    """The preview's form for a webhook action: checked as a visitor's would
    be, sent nowhere."""
    if not bots.is_id(aid):
        raise HTTPException(status_code=404, detail="That action was not found.")
    bot = await _mine(user.email, bid)
    try:
        return {"thanks": await site_actions.send(bot, aid, body.model_dump(), preview=True)}
    except site_actions.Invalid as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


# --- an action that uses one of the owner's apps (site_action_tool, 2026-12-17) ----

async def _connected(email: str) -> set:
    import routes_agents
    return await routes_agents._connected_providers(email)


@router.get("/sitebots/{bid}/action-tools")
async def action_tools(bid: str, user: CurrentUser = Depends(current_user)):
    """The apps an action may use for this owner, and the ones to connect first."""
    import site_action_tool
    await _mine(user.email, bid)
    connected = await _connected(user.email)
    return {"apps": site_action_tool.choices(connected),
            "not_connected": [a for a in site_action_tool.apps() if a not in connected]}


@router.post("/sitebots/{bid}/actions/{aid}/try-fill")
async def try_fill(bid: str, aid: str, body: LeadBody,
                   user: CurrentUser = Depends(current_user)):
    """What a visitor's form would become, for the editor's Try it. Runs nothing."""
    import site_action_tool
    if not bots.is_id(aid):
        raise HTTPException(status_code=404, detail="That action was not found.")
    bot = await _mine(user.email, bid)
    found = [a for a in await site_actions.list_for(user.email, bid) if a["id"] == aid]
    if not found:
        raise HTTPException(status_code=404, detail="That action was not found.")
    if found[0]["kind"] != "tool":
        raise HTTPException(status_code=400, detail="Only an action that uses one of your apps can be tried this way.")
    try:
        # bots.get does not select user_email: the owner is the signed-in person.
        return {"args": await site_action_tool.fill(dict(bot, user_email=user.email), found[0],
                                                    body.model_dump())}
    except site_actions.Invalid as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except Exception as exc:                                # noqa: BLE001
        # The type only: a message can carry a token. 503, not 502, which
        # Cloudflare swaps for its own page, losing the sentence.
        logger.warning("site chatbot %s: try-fill failed (%s)", bid, type(exc).__name__)
        raise HTTPException(status_code=503, detail="The fill did not work just now. Try again in a minute.") from None


# --- saved webhooks (site_webhooks, 2026-12-17) ------------------------------------

def _hook_id(wid: str) -> None:
    if not bots.is_id(wid):
        raise HTTPException(status_code=404, detail="That webhook was not found.")


@router.get("/sitebots/{bid}/webhooks")
async def list_webhooks(bid: str, user: CurrentUser = Depends(current_user)):
    await _mine(user.email, bid)
    return {"webhooks": await site_webhooks.list_for(user.email, bid)}


@router.post("/sitebots/{bid}/webhooks")
async def add_webhook(bid: str, body: dict, user: CurrentUser = Depends(current_user)):
    await _mine(user.email, bid)
    try:
        return await site_webhooks.add(user.email, bid, body)
    except (site_actions.Invalid, LookupError) as exc:
        raise _action_error(exc) from None


@router.patch("/sitebots/{bid}/webhooks/{wid}")
async def change_webhook(bid: str, wid: str, body: dict,
                         user: CurrentUser = Depends(current_user)):
    _hook_id(wid)
    await _mine(user.email, bid)
    try:
        return await site_webhooks.update(user.email, bid, wid, body)
    except (site_actions.Invalid, LookupError) as exc:
        raise _action_error(exc) from None


@router.delete("/sitebots/{bid}/webhooks/{wid}")
async def remove_webhook(bid: str, wid: str, user: CurrentUser = Depends(current_user)):
    _hook_id(wid)
    await _mine(user.email, bid)
    try:
        used = await site_webhooks.delete(user.email, bid, wid)
    except LookupError as exc:
        raise _action_error(exc) from None
    return {"deleted": True, "used_by": used}


@router.post("/sitebots/{bid}/webhooks/{wid}/test")
async def test_webhook(bid: str, wid: str, user: CurrentUser = Depends(current_user)):
    _hook_id(wid)
    if not bots.is_id(bid):
        raise HTTPException(status_code=404, detail="That chatbot was not found.")
    await _mine(user.email, bid)
    try:
        return {"said": await site_webhooks.test(user.email, bid, wid)}
    except LookupError as exc:
        raise _action_error(exc) from None


# --- what visitors left, for the owner ---------------------------------------------

async def _mine(email: str, bid: str) -> dict:
    bot = await bots.get(email, bid)
    if not bot:
        raise HTTPException(status_code=404, detail="That chatbot was not found.")
    return bot


@router.get("/sitebots/{bid}/chats")
async def list_chats(bid: str, user: CurrentUser = Depends(current_user)):
    await _mine(user.email, bid)
    return {"chats": await site_leads.chats(user.email, bid), "kept_days": site_leads.CHAT_DAYS}


@router.get("/sitebots/{bid}/chats/{cid}")
async def one_chat(bid: str, cid: str, user: CurrentUser = Depends(current_user)):
    await _mine(user.email, bid)
    got = await site_leads.chat(user.email, bid, cid)
    if not got:
        raise HTTPException(status_code=404, detail="That chat was not found. Chats are kept "
                            f"{site_leads.CHAT_DAYS} days.")
    return got


@router.delete("/sitebots/{bid}/chats")
async def remove_chats(bid: str, user: CurrentUser = Depends(current_user)):
    await _mine(user.email, bid)
    return {"deleted": await site_leads.delete_chats(user.email, bid)}


@router.delete("/sitebots/{bid}/chats/{cid}")
async def remove_chat(bid: str, cid: str, user: CurrentUser = Depends(current_user)):
    await _mine(user.email, bid)
    if not await site_leads.delete_chats(user.email, bid, cid):
        raise HTTPException(status_code=404, detail="That chat was not found.")
    return {"deleted": 1}


def _lead_shown(lead: dict) -> dict:
    return {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in lead.items()}


@router.get("/sitebots/{bid}/leads")
async def list_leads(bid: str, new: int = 0, user: CurrentUser = Depends(current_user)):
    await _mine(user.email, bid)
    return {"leads": [_lead_shown(x) for x in await site_leads.leads(user.email, bid, bool(new))]}


@router.get("/sitebots/{bid}/leads.csv")
async def leads_csv(bid: str, user: CurrentUser = Depends(current_user)):
    bot = await _mine(user.email, bid)
    stem = "".join(c if c.isalnum() else "-" for c in bot["name"].lower()).strip("-")[:40] or "chatbot"
    return Response(site_leads.leads_csv(await site_leads.leads(user.email, bid)),
                    media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{stem}-leads.csv"',
                             "Cache-Control": "no-store"})


@router.patch("/sitebots/{bid}/leads/{lid}")
async def mark_lead(bid: str, lid: str, body: LeadMark, user: CurrentUser = Depends(current_user)):
    if body.status not in ("new", "done"):
        raise HTTPException(status_code=400, detail="A lead is new or done.")
    if not await site_leads.mark_lead(user.email, bid, lid, body.status):
        raise HTTPException(status_code=404, detail="That lead was not found.")
    return {"id": lid, "status": body.status}


@router.delete("/sitebots/{bid}/leads/{lid}")
async def remove_lead(bid: str, lid: str, user: CurrentUser = Depends(current_user)):
    if not await site_leads.delete_lead(user.email, bid, lid):
        raise HTTPException(status_code=404, detail="That lead was not found.")
    return {"deleted": lid}


@router.get("/sitebots/{bid}/activity")
async def activity(bid: str, user: CurrentUser = Depends(current_user)):
    await _mine(user.email, bid)
    return await site_leads.activity(user.email, bid)


# --- a visitor ---------------------------------------------------------------------

_GONE = {"detail": "Not found"}


def _cors(origin: str) -> dict:
    return {"Access-Control-Allow-Origin": origin, "Vary": "Origin",
            "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type",
            "Access-Control-Max-Age": "600"}


async def _for_visitor(key: str, request: Request) -> tuple[dict | None, str]:
    origin = request.headers.get("origin") or ""
    bot = await bots.by_public_key(key)
    if not bot or not bot["enabled"] or not bots.origin_ok(origin, bot["domains"]):
        return None, origin
    return bot, origin


@router.options("/sitebot/{key}/config")
@router.options("/sitebot/{key}/ask")
@router.options("/sitebot/{key}/lead")
@router.options("/sitebot/{key}/action/{aid}")
async def preflight(key: str, request: Request, aid: str = ""):
    bot, origin = await _for_visitor(key, request)
    if not bot:
        return Response(status_code=404)
    return Response(status_code=204, headers=_cors(origin))


@router.get("/sitebot/{key}/config")
async def config(key: str, request: Request):
    bot, origin = await _for_visitor(key, request)
    if not bot:
        return JSONResponse(_GONE, status_code=404)
    return JSONResponse({"name": bot["name"], "greeting": bot["greeting"],
                         "colour": bot["colour"], "leads": bool(bot.get("collect_leads", True)),
                         "notice": notice(bot)}, headers=_cors(origin))


def notice(bot: dict) -> str:
    """The line under the visitor's box, so they are told before they type
    anything of their own. Empty when nothing of the chat is kept."""
    if bot.get("keep_chats", True):
        return f"This chat is shared with {bot['name']}."
    return ""


@router.post("/sitebot/{key}/ask")
async def ask(key: str, body: AskBody, request: Request):
    bot, origin = await _for_visitor(key, request)
    if not bot:
        return JSONResponse(_GONE, status_code=404)
    page = site_leads.clean_page(body.page, bot["domains"])
    who = bots.address_key(bot["id"], bots.visitor_address(
        request.headers, request.client.host if request.client else ""))
    got = await bots.reply(bot, body.messages, site_leads.visitor_key(body.chat), page,
                           visitor=who)
    return JSONResponse(got, headers=_cors(origin))


@router.post("/sitebot/{key}/lead")
async def lead(key: str, body: LeadBody, request: Request):
    bot, origin = await _for_visitor(key, request)
    if not bot:
        return JSONResponse(_GONE, status_code=404)
    try:
        said = await site_leads.take_lead(bot, body.model_dump())
    except site_leads.Invalid as exc:
        return JSONResponse({"detail": str(exc)}, status_code=400, headers=_cors(origin))
    return JSONResponse({"thanks": said}, headers=_cors(origin))


@router.post("/sitebot/{key}/action/{aid}")
async def act(key: str, aid: str, body: LeadBody, request: Request):
    """A visitor's form for one of the owner's webhook actions."""
    bot, origin = await _for_visitor(key, request)
    if not bot or not bots.is_id(aid):
        return JSONResponse(_GONE, status_code=404)
    who = bots.address_key(bot["id"], bots.visitor_address(
        request.headers, request.client.host if request.client else ""))
    if who and not await bots._spend_visitor(bot["id"], who):
        return JSONResponse({"detail": bots.VISITOR_RESTING}, status_code=400,
                            headers=_cors(origin))
    try:
        said = await site_actions.send(bot, aid, body.model_dump())
    except site_actions.Invalid as exc:
        return JSONResponse({"detail": str(exc)}, status_code=400, headers=_cors(origin))
    return JSONResponse({"thanks": said}, headers=_cors(origin))


@router.post("/sitebot/hook/{hook_key}")
async def hook(hook_key: str, body: HookBody):
    bot = await bots.by_hook_key(hook_key)
    if not bot or not bot["enabled"]:
        return JSONResponse(_GONE, status_code=404)
    messages = body.messages or ([{"role": "user", "content": body.message}]
                                 if body.message.strip() else [])
    return {"answer": await bots.answer(bot, messages)}
