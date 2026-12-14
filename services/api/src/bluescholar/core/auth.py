"""Authentication: verify the Supabase JWT, map it to a RequestContext.

* Prod: ``Authorization: Bearer <supabase access token>`` (HS256, aud=authenticated).
  ``core.resolve_caller`` maps ``sub`` to ``core.app_user`` and returns roles.
* Dev/CLI: with DEV_AUTH=true, ``X-Dev-User: <app_user_id>`` is accepted instead.
* ``X-Acting-Role`` picks which of the user's roles is written on audit rows.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable

import jwt
from fastapi import Depends, Request

from bluescholar.config import get_settings
from bluescholar.core.db import AppRole, Database, RequestContext
from bluescholar.core.errors import ApiError


async def authenticate(request: Request) -> RequestContext:
    cached = getattr(request.state, "ctx", None)
    if cached is not None:
        return cached
    settings = get_settings()
    db: Database = request.app.state.db
    rid = getattr(request.state, "request_id", None)
    ip = request.client.host if request.client else None

    ctx: RequestContext | None = None
    dev_user = request.headers.get("x-dev-user")
    if dev_user and settings.dev_auth:
        try:
            ctx = await db.resolve_user(uuid.UUID(dev_user), rid, ip)
        except ValueError as exc:
            raise ApiError(401, "Unauthorized", "X-Dev-User must be an app_user id") from exc
    else:
        header = request.headers.get("authorization", "")
        if not header.lower().startswith("bearer "):
            raise ApiError(401, "Unauthorized", "missing bearer token", headers={"WWW-Authenticate": "Bearer"})
        if not settings.supabase_jwt_secret:
            raise ApiError(500, "Auth not configured", "SUPABASE_JWT_SECRET is not set")
        try:
            claims = jwt.decode(header[7:], settings.supabase_jwt_secret, algorithms=["HS256"],
                                audience="authenticated")
        except jwt.PyJWTError as exc:
            raise ApiError(401, "Unauthorized", f"invalid token: {exc}") from exc
        ctx = await db.resolve_caller(uuid.UUID(claims["sub"]), claims.get("email", ""), rid, ip)

    if ctx is None:
        raise ApiError(403, "Forbidden", "no active BlueScholar account for this sign-in")

    acting = request.headers.get("x-acting-role")
    if acting:
        try:
            role = AppRole(acting)
        except ValueError as exc:
            raise ApiError(422, "Invalid X-Acting-Role", acting) from exc
        if role not in ctx.roles:
            raise ApiError(403, "Forbidden", f"you do not hold the role {acting}")
        ctx = RequestContext(ctx.institution_id, ctx.user_id, ctx.roles, ctx.request_id, ctx.ip, role)
    request.state.ctx = ctx
    return ctx


CurrentUser = Depends(authenticate)


def require(*roles: AppRole) -> Callable:
    """Route guard. RLS re-checks every row; this gives a clean 403 up front."""

    async def _check(ctx: RequestContext = CurrentUser) -> RequestContext:
        if not ctx.has(*roles):
            raise ApiError(403, "Forbidden", f"requires one of: {', '.join(r.value for r in roles)}")
        return ctx

    return Depends(_check)
