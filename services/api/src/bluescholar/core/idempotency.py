"""Idempotency-Key middleware for mutations (POST/PUT/PATCH/DELETE).

First request with a key: reserve it, run the handler, store the response.
A retry with the same key and body replays the stored response; the same key
with a different body is rejected (422); a retry while the first is still
running gets 409. Keys are namespaced per user and expire after 24 hours.
"""

from __future__ import annotations

import hashlib
import json

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse, Response

from bluescholar.core.db import fetch_one, jsonb

MUTATIONS = {"POST", "PUT", "PATCH", "DELETE"}


class IdempotencyMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):  # noqa: ANN001, ANN201
        header = request.headers.get("idempotency-key")
        if request.method not in MUTATIONS or not header:
            return await call_next(request)

        from bluescholar.core.auth import authenticate
        from bluescholar.core.errors import ApiError

        try:
            ctx = await authenticate(request)
        except ApiError as exc:
            return JSONResponse({"title": exc.title, "detail": exc.detail, "status": exc.status},
                                status_code=exc.status, media_type="application/problem+json")

        body = await request.body()
        req_hash = hashlib.sha256(request.method.encode() + request.url.path.encode() + body).digest()
        key = f"{ctx.user_id}:{header}"
        db = request.app.state.db

        async with db.tx(ctx) as conn:
            row = await fetch_one(conn, "select request_hash, response, status_code from platform.idempotency_key "
                                        "where key = %s and expires_at > now()", (key,))
            if row is None:
                await conn.execute("delete from platform.idempotency_key where key = %s", (key,))
                await conn.execute("insert into platform.idempotency_key (key, institution_id, user_id, request_hash) "
                                   "values (%s, %s, %s, %s)", (key, ctx.institution_id, ctx.user_id, req_hash))
        if row is not None:
            if bytes(row["request_hash"]) != req_hash:
                return JSONResponse({"title": "Idempotency-Key reused", "status": 422,
                                     "detail": "this key was used with a different request"}, status_code=422,
                                    media_type="application/problem+json")
            if row["status_code"] is None:
                return JSONResponse({"title": "In progress", "status": 409,
                                     "detail": "a request with this key is still running"}, status_code=409,
                                    media_type="application/problem+json")
            return Response(json.dumps(row["response"]), status_code=row["status_code"],
                            media_type="application/json", headers={"Idempotent-Replayed": "true"})

        async def receive():  # replay the consumed body to the handler
            return {"type": "http.request", "body": body, "more_body": False}

        request._receive = receive  # noqa: SLF001
        response = await call_next(request)
        chunks = [c async for c in response.body_iterator]
        raw = b"".join(chunks)

        async with db.tx(ctx) as conn:
            if response.status_code < 500 and response.headers.get("content-type", "").startswith("application/json"):
                try:
                    payload = json.loads(raw or b"null")
                except json.JSONDecodeError:
                    payload = None
                await conn.execute("update platform.idempotency_key set response = %s, status_code = %s where key = %s",
                                   (jsonb(payload), response.status_code, key))
            else:
                await conn.execute("delete from platform.idempotency_key where key = %s", (key,))
        return Response(raw, status_code=response.status_code, headers=dict(response.headers),
                        media_type=response.media_type)
