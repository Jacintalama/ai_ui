"""Creations over HTTP (creations.py). Signed in, and only ever your own.

    GET    /api/tasks/creations               yours, newest first
    POST   /api/tasks/creations               make one
    POST   /api/tasks/creations/change        change one, by id, name or the newest
    GET    /api/tasks/creations/{id}?v=       one, with the page for the frame
    POST   /api/tasks/creations/{id}/use      put a version back
    PUT    /api/tasks/creations/{id}/data     what it remembers
    DELETE /api/tasks/creations/{id}
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

import creation_page as page
import creations
from auth import CurrentUser, current_user

router = APIRouter(prefix="/creations", tags=["creations"])

NONE_YET = "You have not made anything yet."
NO_SUCH = "There is no creation like that."


class MakeIn(BaseModel):
    what: str = Field(default="", max_length=creations.MAX_ASK)
    kind: str = Field(default=page.PAGE, max_length=20)
    title: str = Field(default="", max_length=200)


class ChangeIn(BaseModel):
    change: str = Field(min_length=1, max_length=creations.MAX_ASK)
    which: str = Field(default="", max_length=200)


class UseIn(BaseModel):
    version: int = Field(ge=1, le=100_000)


class DataIn(BaseModel):
    data: dict


async def _mine(user: CurrentUser, cid: str) -> dict:
    row = await creations.get(user.email, cid)
    if row is None:
        raise HTTPException(status_code=404, detail=NO_SUCH)
    return row


@router.get("")
async def list_mine(user: CurrentUser = Depends(current_user)) -> dict:
    return {"creations": await creations.list_for(user.email)}


@router.post("")
async def make_one(body: MakeIn, user: CurrentUser = Depends(current_user)) -> dict:
    kind, what = body.kind.strip().lower(), body.what.strip()
    if not what and kind not in page.EDITED:
        raise HTTPException(status_code=422, detail="Say what to make.")
    try:
        return await creations.start(user.email, kind, body.title, what)
    except creations.Refused as no:
        raise HTTPException(status_code=409, detail=str(no))


@router.post("/change")
async def change_one(body: ChangeIn, user: CurrentUser = Depends(current_user)) -> dict:
    rows = await creations.list_for(user.email)
    row = creations.pick(rows, body.which)
    if row is None:
        names = ", ".join(r["title"] for r in rows[:8])
        raise HTTPException(status_code=404, detail=(
            "%s They have: %s." % (NO_SUCH, names) if names else NONE_YET))
    try:
        return await creations.change(user.email, row, body.change)
    except creations.Refused as no:
        raise HTTPException(status_code=409, detail=str(no))


@router.get("/{cid}")
async def read_one(cid: str, v: int = 0,
                   user: CurrentUser = Depends(current_user)) -> dict:
    row = await _mine(user, cid)
    known = await creations.versions(cid)
    n = v or row["live_version"]
    this = next((x for x in known if x["n"] == n), None)
    if this is None:
        raise HTTPException(status_code=404, detail=NO_SUCH)
    failed = this["status"] == creations.FAILED
    html = ""
    if this["status"] == creations.READY:
        html = page.wrap(row["kind"], await creations.html_of(cid, n), row["data"], n)
    return {"id": row["id"], "title": row["title"], "kind": row["kind"],
            "version": n, "live_version": row["live_version"],
            "status": this["status"],
            "error": (this["error"] or creations.LOST) if failed else "",
            "versions": [{"n": x["n"], "ask": x["ask"][:120], "status": x["status"],
                          "created_at": x["created_at"]} for x in known],
            "progress": (creations.progress(cid, n)
                         if this["status"] == creations.MAKING else None),
            "html": html}


@router.post("/{cid}/use")
async def use_one(cid: str, body: UseIn,
                  user: CurrentUser = Depends(current_user)) -> dict:
    await _mine(user, cid)
    if not await creations.use_version(cid, body.version):
        raise HTTPException(status_code=404, detail="That version is not there.")
    return {"live_version": body.version}


@router.put("/{cid}/data")
async def save_one(cid: str, body: DataIn,
                   user: CurrentUser = Depends(current_user)) -> dict:
    await _mine(user, cid)
    try:
        await creations.save_data(cid, body.data)
    except creations.Refused as no:
        raise HTTPException(status_code=413, detail=str(no))
    return {"saved": True}


@router.delete("/{cid}")
async def delete_one(cid: str, user: CurrentUser = Depends(current_user)) -> dict:
    await _mine(user, cid)
    await creations.delete(cid)
    return {"deleted": True}
