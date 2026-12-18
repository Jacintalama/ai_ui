"""Authenticated owner controls for agent knowledge."""
from contextlib import asynccontextmanager
import hashlib
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Path, Query, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy.exc import SQLAlchemyError

import agent_knowledge as knowledge
from auth import CurrentUser, current_user
from db import session
from routes_agents import _own_agent_or_403


async def owner(agent_id: str, user: CurrentUser = Depends(current_user)):
    await _own_agent_or_403(user.email, agent_id)
    return user.email


router = APIRouter(prefix="/agents/{agent_id}/knowledge")


@asynccontextmanager
async def transaction():
    try:
        async with session() as db, db.begin():
            yield db
    except knowledge.MissingSource:
        raise HTTPException(404, "Source not found.")
    except knowledge.StaleSource:
        raise HTTPException(409, "The source changed. Reopen it to load the current version.")
    except knowledge.RequestConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(503, "The knowledge store is unavailable.") from exc


class Note(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=knowledge.MAX_CHARS)


class NoteEdit(Note):
    version: int = Field(ge=1)


@router.get("")
async def listing(agent_id: str, email: str = Depends(owner)):
    async with transaction() as db:
        return {"sources": await knowledge.list_sources(db, email, agent_id)}


@router.post("")
async def add(agent_id: str, body: Note, email: str = Depends(owner),
              idempotency_key: str | None = Header(None, min_length=1, max_length=128)):
    async with transaction() as db:
        return {"source": await knowledge.create(db, email, agent_id, body.title, body.text, "note",
                                                 idempotency_key)}


async def publish_file(email, agent_id, file, title, source_id=None, version=None, request_key=None):
    data = await file.read(knowledge.MAX_BYTES + 1)
    if len(data) > knowledge.MAX_BYTES:
        raise HTTPException(413, "Choose a file of 8 MB or less.")
    filename = file.filename or ""
    async with transaction() as db:
        body = await run_in_threadpool(knowledge.read_document, filename, data)
        if source_id is None:
            identity = [filename, hashlib.sha256(data).hexdigest()] if request_key else None
            return {"source": await knowledge.create(db, email, agent_id, title or filename,
                                                     body, "file", request_key, identity)}
        return {"source": await knowledge.publish(db, email, agent_id, title or filename, body,
                                                  "file", source_id, version)}


@router.post("/upload")
async def upload(agent_id: str, file: UploadFile = File(...), title: str = Form(""),
                 email: str = Depends(owner),
                 idempotency_key: str | None = Header(None, min_length=1, max_length=128)):
    return await publish_file(email, agent_id, file, title, request_key=idempotency_key)


@router.put("/{source_id}/upload")
async def replace(agent_id: str, source_id: UUID, file: UploadFile = File(...),
                  version: int = Form(..., ge=1), title: str = Form(""), email: str = Depends(owner)):
    return await publish_file(email, agent_id, file, title, source_id, version)


@router.get("/{source_id}")
async def inspect_source(agent_id: str, source_id: UUID, email: str = Depends(owner)):
    async with transaction() as db:
        return {"source": await knowledge.source(db, email, agent_id, source_id)}


@router.get("/{source_id}/passages/{ordinal}")
async def inspect_passage(agent_id: str, source_id: UUID, response: Response,
                          ordinal: int = Path(..., ge=1, le=2147483647),
                          version: int = Query(..., ge=1), email: str = Depends(owner)):
    response.headers["Cache-Control"] = "private, no-store"
    async with transaction() as db:
        return await knowledge.cited_passage(db, email, agent_id, source_id, ordinal, version)


@router.get("/{source_id}/pdf")
async def original_pdf(agent_id: str, source_id: UUID, version: int = Query(..., ge=1),
                       email: str = Depends(owner)):
    async with transaction() as db:
        data = await knowledge.cited_pdf(db, email, agent_id, source_id, version)
        return Response(data, media_type="application/pdf", headers={
            "Cache-Control": "private, no-store",
            "Content-Disposition": 'inline; filename="source.pdf"',
            "Content-Security-Policy": "sandbox",
            "X-Content-Type-Options": "nosniff",
        })


@router.put("/{source_id}")
async def edit(agent_id: str, source_id: UUID, body: NoteEdit, email: str = Depends(owner)):
    async with transaction() as db:
        prior = await knowledge.source(db, email, agent_id, source_id)
        if prior["kind"] == "file":
            raise ValueError("Choose a replacement document.")
        return {"source": await knowledge.publish(db, email, agent_id, body.title, body.text,
                                                  prior["kind"], source_id, body.version,
                                                  scope=prior["scope"], question=prior["question"])}


@router.delete("/{source_id}")
async def delete(agent_id: str, source_id: UUID, version: int = Query(..., ge=1),
                 email: str = Depends(owner)):
    async with transaction() as db:
        await knowledge.remove(db, email, agent_id, source_id, version)
        return {"deleted": True}
