"""The Download link under a main chat reply (made_files, 2026-12-10). Owner only:
anybody else, or an id that does not exist, gets the same 404."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response

import made_files
from auth import CurrentUser, current_user

router = APIRouter(prefix="/made-files", tags=["made-files"])


@router.get("/{file_id}")
async def download(file_id: str, user: CurrentUser = Depends(current_user)) -> Response:
    row = await made_files.get(user.email, file_id)
    if row is None:
        raise HTTPException(status_code=404, detail="There is no file like that.")
    name = made_files.safe_name(row["filename"])
    return Response(
        content=bytes(row["data"]),
        media_type=row["mime"],
        headers={"Content-Disposition": 'attachment; filename="%s"' % name,
                 "X-Content-Type-Options": "nosniff",
                 "Cache-Control": "private, no-store"})
