"""Authenticated raw CSV upload from the Creations gallery."""
from typing import Literal
from urllib.parse import unquote

from fastapi import APIRouter, Depends, HTTPException, Request
from starlette.concurrency import run_in_threadpool

import creations
from auth import CurrentUser, current_user
from creation_reports import save_report
from csv_report import MAX_BYTES, build_csv_report

router = APIRouter(prefix="/creations", tags=["creations"])


@router.post("/from-csv")
async def upload_csv(request: Request, kind: Literal["data", "slides"],
                     user: CurrentUser = Depends(current_user)) -> dict:
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "text/csv":
        raise HTTPException(415, "Send the CSV file with the text/csv content type.")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > MAX_BYTES:
            raise HTTPException(413, "Choose a CSV file of 2 MiB or less.")
        raw.extend(chunk)
    filename = unquote(request.headers.get("x-csv-filename", "Uploaded CSV"))
    try:
        report = await run_in_threadpool(build_csv_report, bytes(raw), filename)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    try:
        return await save_report(user.email, kind, report)
    except creations.Refused as exc:
        raise HTTPException(409, str(exc)) from exc
