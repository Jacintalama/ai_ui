"""Creations over HTTP (creations.py). Signed in, and only ever your own.

    GET    /api/tasks/creations               yours, newest first
    POST   /api/tasks/creations               make one
    POST   /api/tasks/creations/change        change one, by id, name or the newest
    GET    /api/tasks/creations/{id}?v=       one, with the page for the frame
    GET    /api/tasks/creations/{id}/download?v=    PowerPoint or Excel file
    POST   /api/tasks/creations/{id}/use      put a version back
    PUT    /api/tasks/creations/{id}/data     what it remembers
    DELETE /api/tasks/creations/{id}
"""
from __future__ import annotations

import asyncio
import logging
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

import creation_page as page
import creation_office
import creations
import github_pr_reports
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


class GitHubReportIn(BaseModel):
    repository: str = Field(min_length=1, max_length=140)
    kind: str = Field(default=page.DATA, max_length=20)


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
        source = github_pr_reports.from_ask(what, kind, body.title)
        if source:
            return await github_pr_reports.make(user.email, *source, title=body.title)
        return await creations.start(user.email, kind, body.title, what)
    except creations.Refused as no:
        raise HTTPException(status_code=409, detail=str(no))


@router.post("/github-pull-requests")
async def github_report(body: GitHubReportIn, user: CurrentUser = Depends(current_user)) -> dict:
    try:
        return await github_pr_reports.make(user.email, body.repository, body.kind)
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


@router.get("/{cid}/download")
async def download_one(cid: str, v: int = 0, user: CurrentUser = Depends(current_user)) -> Response:
    row = await _mine(user, cid)
    kind, title = row["kind"], row["title"]
    if kind not in creation_office.FORMATS:
        raise HTTPException(422, "Downloads are available for slides and sheets.")
    n = v or row["live_version"]
    version = next((entry for entry in await creations.versions(cid) if entry["n"] == n), None)
    if not version:
        raise HTTPException(404, NO_SUCH)
    if version["status"] != creations.READY:
        raise HTTPException(409, "This version is not ready to download.")
    html = page.with_edits(kind, await creations.html_of(cid, n), n, row["data"])
    try:
        if kind == page.SLIDES:
            payload = await asyncio.wait_for(creation_office.presentation(html, title), timeout=90)
        else:
            payload = await run_in_threadpool(creation_office.workbook, html, title)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except Exception as exc:
        logging.getLogger(__name__).warning("Could not export creation %s v%d", cid, n, exc_info=True)
        raise HTTPException(503, "This file could not be prepared. Try downloading it again.") from exc
    extension, mime = creation_office.FORMATS[kind]
    filename = quote(f"{title or 'Creation'}.{extension}", safe="")
    return Response(payload, media_type=mime, headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{filename}", "Cache-Control": "no-store"})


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
