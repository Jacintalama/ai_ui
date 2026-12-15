"""Website chatbots (site_chatbot.py).

The owner, signed in:
    GET    /api/tasks/sitebots               yours
    POST   /api/tasks/sitebots               {url, name?} read the site, write the facts
    GET    /api/tasks/sitebots/{id}
    PATCH  /api/tasks/sitebots/{id}          facts, name, greeting, colour, domains, daily_cap, enabled
    POST   /api/tasks/sitebots/{id}/reread   fresh facts from the site, not saved
    POST   /api/tasks/sitebots/{id}/ask      the preview, on or off, with its own
                                             daily limit apart from the visitors'
    DELETE /api/tasks/sitebots/{id}

A visitor, from the owner's site (public; the key only names the chatbot):
    GET     /api/tasks/sitebot/{key}/config  name, greeting, colour
    POST    /api/tasks/sitebot/{key}/ask     {messages}
    OPTIONS the same two, for the browser's cross-site check

Another server (public; the hook key IS the secret):
    POST    /api/tasks/sitebot/hook/{hook_key}  {message} or {messages}

A visitor has VISITOR_HOURLY answers an hour on each chatbot, counted by
their address (site_chatbot.visitor_address), on top of the daily cap.

Answered only when the chatbot is on, and in a browser only when the page's
Origin is one of its domains. Off, unknown and a wrong site all read the
same: 404, so a key says nothing about whether it exists.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

import site_chatbot as bots
from auth import CurrentUser, current_user

router = APIRouter()


class MakeBody(BaseModel):
    url: str = Field(..., max_length=500)
    name: str = Field("", max_length=80)


class AskBody(BaseModel):
    messages: list = Field(default_factory=list, max_length=60)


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
    return {"answer": await bots.answer(bot, body.messages, preview=True)}


@router.delete("/sitebots/{bid}")
async def remove(bid: str, user: CurrentUser = Depends(current_user)):
    if not await bots.delete(user.email, bid):
        raise HTTPException(status_code=404, detail="That chatbot was not found.")
    return {"deleted": bid}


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
    who = bots.visitor_key(bot["id"], bots.visitor_address(
        request.headers, request.client.host if request.client else ""))
    return JSONResponse({"answer": await bots.answer(bot, body.messages, visitor=who)},
                        headers=_cors(origin))


@router.post("/sitebot/hook/{hook_key}")
async def hook(hook_key: str, body: HookBody):
    bot = await bots.by_hook_key(hook_key)
    if not bot or not bot["enabled"]:
        return JSONResponse(_GONE, status_code=404)
    messages = body.messages or ([{"role": "user", "content": body.message}]
                                 if body.message.strip() else [])
    return {"answer": await bots.answer(bot, messages)}
