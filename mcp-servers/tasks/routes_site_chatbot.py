"""Website chatbots (site_chatbot.py).

The owner, signed in:
    GET    /api/tasks/sitebots               yours
    POST   /api/tasks/sitebots               {url, name?} read the site, write the facts
    GET    /api/tasks/sitebots/{id}
    PATCH  /api/tasks/sitebots/{id}          facts, name, greeting, colour, domains, daily_cap, enabled
    POST   /api/tasks/sitebots/{id}/reread   fresh facts from the site, not saved
    POST   /api/tasks/sitebots/{id}/ask      the preview, on or off
    DELETE /api/tasks/sitebots/{id}
    GET    /api/tasks/sitebots/{id}/chats             visitors' chats, the last 30 days
    GET    /api/tasks/sitebots/{id}/chats/{chat_id}
    DELETE /api/tasks/sitebots/{id}/chats/{chat_id}
    GET    /api/tasks/sitebots/{id}/leads             what visitors left in the form
    POST   /api/tasks/sitebots/{id}/leads/seen        the owner looked
    GET    /api/tasks/sitebots/{id}/leads.csv
    DELETE /api/tasks/sitebots/{id}/leads/{lead_id}
    GET    /api/tasks/sitebots/{id}/days              answers per day, last 30 days

A visitor, from the owner's site (public; the key only names the chatbot):
    GET     /api/tasks/sitebot/{key}/config  name, greeting, colour
    POST    /api/tasks/sitebot/{key}/ask     {messages, chat?} -> {answer, offer_contact}
    POST    /api/tasks/sitebot/{key}/lead    {name, email, phone, message, chat?}
    OPTIONS the same three, for the browser's cross-site check

`chat` is a random token the bubble makes for the browser tab. With it, each
answered question is kept for the owner (site_chatbot_leads.py); without it
the visitor is still answered and nothing is kept.

Another server (public; the hook key IS the secret):
    POST    /api/tasks/sitebot/hook/{hook_key}  {message} or {messages}

Answered only when the chatbot is on, and in a browser only when the page's
Origin is one of its domains. Off, unknown and a wrong site all read the
same: 404, so a key says nothing about whether it exists.
"""
from __future__ import annotations

import re

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

import site_chatbot as bots
import site_chatbot_leads as leads
from auth import CurrentUser, current_user

router = APIRouter()


class MakeBody(BaseModel):
    url: str = Field(..., max_length=500)
    name: str = Field("", max_length=80)


class AskBody(BaseModel):
    messages: list = Field(default_factory=list, max_length=60)
    chat: str = Field("", max_length=80)


class LeadBody(BaseModel):
    name: str = Field("", max_length=200)
    email: str = Field("", max_length=400)
    phone: str = Field("", max_length=100)
    message: str = Field("", max_length=leads.MAX_LEAD_MESSAGE * 2)
    chat: str = Field("", max_length=80)
    #: A field people never see. A bot that fills in every box fills it in.
    website: str = Field("", max_length=400)


class HookBody(BaseModel):
    message: str = Field("", max_length=bots.MAX_MESSAGE * 2)
    messages: list = Field(default_factory=list, max_length=60)


def _shown(bot: dict) -> dict:
    out = {k: v for k, v in bot.items() if k != "user_email"}
    out["domains"] = list(out.get("domains") or [])
    return out


def _refused(exc: bots.Refused) -> HTTPException:
    return HTTPException(status_code=400, detail=str(exc))


# --- the owner ---------------------------------------------------------------------

@router.get("/sitebots")
async def list_mine(user: CurrentUser = Depends(current_user)):
    return {"bots": [_shown(b) for b in await bots.list_for(user.email)]}


@router.post("/sitebots")
async def make(body: MakeBody, user: CurrentUser = Depends(current_user)):
    try:
        return _shown(await bots.make(user.email, body.url, body.name))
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
    got = await bots.reply(bot, body.messages)      # the preview keeps no chat
    return {"answer": got["answer"], "offer_contact": got["offer_contact"]}


@router.delete("/sitebots/{bid}")
async def remove(bid: str, user: CurrentUser = Depends(current_user)):
    if not await bots.delete(user.email, bid):
        raise HTTPException(status_code=404, detail="That chatbot was not found.")
    return {"deleted": bid}


_NOT_FOUND = "That chatbot was not found."


async def _mine(email: str, bid: str) -> dict:
    bot = await bots.get(email, bid)
    if not bot:
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    return bot


@router.get("/sitebots/{bid}/chats")
async def chats(bid: str, user: CurrentUser = Depends(current_user)):
    await _mine(user.email, bid)
    return {"chats": await leads.chats(user.email, bid), "days_kept": leads.CHAT_DAYS}


@router.get("/sitebots/{bid}/chats/{cid}")
async def one_chat(bid: str, cid: str, user: CurrentUser = Depends(current_user)):
    got = await leads.chat(user.email, bid, cid)
    if not got:
        raise HTTPException(status_code=404, detail="That chat was not found. Chats are kept "
                            f"{leads.CHAT_DAYS} days.")
    return got


@router.delete("/sitebots/{bid}/chats/{cid}")
async def remove_chat(bid: str, cid: str, user: CurrentUser = Depends(current_user)):
    if not await leads.delete_chat(user.email, bid, cid):
        raise HTTPException(status_code=404, detail="That chat was not found.")
    return {"deleted": cid}


@router.get("/sitebots/{bid}/leads")
async def list_leads(bid: str, user: CurrentUser = Depends(current_user)):
    await _mine(user.email, bid)
    return {"leads": await leads.leads(user.email, bid)}


@router.post("/sitebots/{bid}/leads/seen")
async def leads_seen(bid: str, user: CurrentUser = Depends(current_user)):
    await _mine(user.email, bid)
    return {"seen": await leads.mark_seen(user.email, bid)}


@router.get("/sitebots/{bid}/leads.csv")
async def leads_csv(bid: str, user: CurrentUser = Depends(current_user)):
    bot = await _mine(user.email, bid)
    name = re.sub(r"[^A-Za-z0-9]+", "-", bot["name"]).strip("-").lower() or "chatbot"
    return Response(leads.leads_csv(await leads.leads(user.email, bid)),
                    media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}-leads.csv"',
                             "Cache-Control": "no-store"})


@router.delete("/sitebots/{bid}/leads/{lid}")
async def remove_lead(bid: str, lid: str, user: CurrentUser = Depends(current_user)):
    if not await leads.delete_lead(user.email, bid, lid):
        raise HTTPException(status_code=404, detail="That lead was not found.")
    return {"deleted": lid}


@router.get("/sitebots/{bid}/days")
async def days(bid: str, user: CurrentUser = Depends(current_user)):
    await _mine(user.email, bid)
    return {"days": await leads.days(user.email, bid)}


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
async def preflight(key: str, request: Request):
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
                         "colour": bot["colour"]}, headers=_cors(origin))


@router.post("/sitebot/{key}/ask")
async def ask(key: str, body: AskBody, request: Request):
    bot, origin = await _for_visitor(key, request)
    if not bot:
        return JSONResponse(_GONE, status_code=404)
    got = await bots.reply(bot, body.messages)
    if got["spent"] and body.chat:
        question = bots.clean_chat(body.messages)[-1]["content"]
        await leads.save_turn(bot["id"], body.chat, question, got["answer"])
    return JSONResponse({"answer": got["answer"], "offer_contact": got["offer_contact"]},
                        headers=_cors(origin))


@router.post("/sitebot/{key}/lead")
async def lead(key: str, body: LeadBody, request: Request):
    bot, origin = await _for_visitor(key, request)
    if not bot:
        return JSONResponse(_GONE, status_code=404)
    thanks = {"message": f"Thanks! {bot['name']} will get back to you."}
    if body.website.strip():
        return JSONResponse(thanks, headers=_cors(origin))     # a bot: say thanks, keep nothing
    try:
        await leads.add_lead(bot, body.model_dump(exclude={"website", "chat"}), body.chat)
    except bots.Refused as exc:
        return JSONResponse({"detail": str(exc)}, status_code=400, headers=_cors(origin))
    return JSONResponse(thanks, headers=_cors(origin))


@router.post("/sitebot/hook/{hook_key}")
async def hook(hook_key: str, body: HookBody):
    bot = await bots.by_hook_key(hook_key)
    if not bot or not bot["enabled"]:
        return JSONResponse(_GONE, status_code=404)
    messages = body.messages or ([{"role": "user", "content": body.message}]
                                 if body.message.strip() else [])
    return {"answer": await bots.answer(bot, messages)}
