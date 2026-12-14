"""Users, roles and invitations (Module 0)."""

from __future__ import annotations

import hashlib
import secrets
import uuid

from fastapi import APIRouter, Request

from bluescholar.api.v1.deps import A, ANY, CurrentUser, require, tx
from bluescholar.config import get_settings
from bluescholar.core import email
from bluescholar.core.db import RequestContext, fetch_all, fetch_one, fetch_val

router = APIRouter(tags=["users"])


@router.get("/me")
async def me(request: Request, ctx: RequestContext = CurrentUser) -> dict:
    async with tx(request, ctx) as conn:
        user = await fetch_one(conn, "select id, email::text, full_name, status from core.app_user where id = %s", (ctx.user_id,))
        inst = await fetch_one(conn, "select id, name, short_code::text, settings from core.institution where id = %s",
                               (ctx.institution_id,))
    return {"user": user, "institution": inst, "roles": sorted(r.value for r in ctx.roles)}


@router.get("/users")
async def users(request: Request, ctx: RequestContext = require(*ANY)) -> list[dict]:
    async with tx(request, ctx) as conn:
        return await fetch_all(conn, """select u.id, u.email::text, u.full_name, u.status,
                                               coalesce(array_agg(r.role) filter (where r.role is not null), '{}') as roles
                                          from core.app_user u left join core.user_role r on r.user_id = u.id
                                         where u.archived_at is null group by u.id order by u.full_name""")


@router.post("/invitations", status_code=201)
async def invite(request: Request, body: dict, ctx: RequestContext = require(A)) -> dict:
    token = secrets.token_urlsafe(32)
    async with tx(request, ctx) as conn:
        row = await fetch_one(conn, """insert into core.invitation (institution_id, email, roles, program_id, token_hash)
                                       values (%s, %s, %s::app.app_role[], %s, %s) returning id, email::text, roles, expires_at""",
                              (ctx.institution_id, body["email"], body["roles"], body.get("program_id"),
                               hashlib.sha256(token.encode()).digest()))
        inst = await fetch_val(conn, "select name from core.institution where id = %s", (ctx.institution_id,))
    link = f"{get_settings().public_base_url}/accept-invite?token={token}"
    await email.send(body["email"], f"You're invited to BlueScholar at {inst}",
                     f"Open this link to join (expires in 7 days): {link}")
    return {**row, "token": token if get_settings().env != "prod" else None}


@router.post("/invitations:accept")
async def accept(request: Request, body: dict) -> dict:
    """Called after Supabase sign-in: binds the auth user to a new app_user with the invited roles."""
    import jwt

    from bluescholar.core.errors import ApiError

    settings = get_settings()
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer ") and settings.supabase_jwt_secret:
        try:
            auth_user = uuid.UUID(jwt.decode(header[7:], settings.supabase_jwt_secret, algorithms=["HS256"],
                                             audience="authenticated")["sub"])
        except jwt.PyJWTError as exc:
            raise ApiError(401, "Unauthorized", f"invalid token: {exc}") from exc
    elif settings.dev_auth and body.get("auth_user_id"):
        auth_user = uuid.UUID(body["auth_user_id"])   # dev/CLI only
    else:
        raise ApiError(401, "Unauthorized", "sign in with Supabase first")
    db = request.app.state.db
    async with db.tx(None) as conn:
        uid = await fetch_val(conn, "select core.accept_invitation(%s, %s, %s)",
                              (hashlib.sha256(body["token"].encode()).digest(), auth_user, body["full_name"]))
    return {"user_id": uid}
