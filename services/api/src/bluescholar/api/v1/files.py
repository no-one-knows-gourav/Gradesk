"""Signed local file URLs (STORAGE_BACKEND=local): the dev stand-in for Supabase Storage signed URLs."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import Response

from bluescholar.core.errors import ApiError
from bluescholar.core.storage import LocalStorage, get_storage

router = APIRouter(tags=["files"])


def _local() -> LocalStorage:
    s = get_storage()
    if not isinstance(s, LocalStorage):
        raise ApiError(404, "Not found", "local file URLs are disabled")
    return s


@router.get("/files/{token}")
async def get_file(token: str) -> Response:
    s = _local()
    key = s.verify(token, "GET")
    if key is None:
        raise ApiError(403, "Forbidden", "link expired or invalid")
    try:
        data = await s.get(key)
    except FileNotFoundError as exc:
        raise ApiError(404, "Not found", "file missing") from exc
    ct = {"pdf": "application/pdf", "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
          "webp": "image/webp", "png": "image/png", "jpg": "image/jpeg"}.get(key.rsplit(".", 1)[-1], "application/octet-stream")
    return Response(data, media_type=ct, headers={"Cache-Control": "private, max-age=300"})


@router.put("/files/{token}", status_code=204)
async def put_file(token: str, request: Request) -> Response:
    s = _local()
    key = s.verify(token, "PUT")
    if key is None:
        raise ApiError(403, "Forbidden", "link expired or invalid")
    await s.put(key, await request.body(), request.headers.get("content-type", "application/octet-stream"))
    return Response(status_code=204)
