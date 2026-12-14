"""College settings: BYOK LLM key, prices, budget (Module 7). Admin only."""

from __future__ import annotations

from fastapi import APIRouter, Request

from bluescholar.ai.gateway import test_key
from bluescholar.api.v1.deps import A, require, tx
from bluescholar.core import vault
from bluescholar.core.db import RequestContext, fetch_all, fetch_one
from bluescholar.core.errors import unprocessable

router = APIRouter(tags=["settings"])
CRED_COLS = "id, provider, default_model, key_last4, status, validated_at, created_at"


@router.get("/settings/llm")
async def get_llm(request: Request, ctx: RequestContext = require(A)) -> list[dict]:
    async with tx(request, ctx) as conn:
        return await fetch_all(conn, f"select {CRED_COLS} from platform.llm_credential order by created_at desc")


@router.post("/settings/llm:test")
async def test(body: dict, ctx: RequestContext = require(A)) -> dict:
    ok, detail = await test_key(body["provider"], body["model"], body["api_key"])
    return {"ok": ok, "detail": detail}


@router.put("/settings/llm")
async def put_llm(request: Request, body: dict, ctx: RequestContext = require(A)) -> dict:
    """Validate the key with one tiny call, then store it envelope-encrypted. The key is never returned."""
    if not body.get("skip_test"):
        ok, detail = await test_key(body["provider"], body["model"], body["api_key"])
        if not ok:
            raise unprocessable(f"key test failed: {detail}")
    ct, dek, last4 = vault.encrypt_api_key(ctx.institution_id, body["api_key"])
    async with tx(request, ctx) as conn:
        await conn.execute("update platform.llm_credential set status = 'revoked' where status = 'active'")
        return await fetch_one(conn, f"""insert into platform.llm_credential (institution_id, provider, default_model,
                                            key_ciphertext, wrapped_dek, key_last4, validated_at)
                                         values (%s, %s, %s, %s, %s, %s, {'null' if body.get('skip_test') else 'now()'})
                                         returning {CRED_COLS}""",
                               (ctx.institution_id, body["provider"], body["model"], ct, dek, last4))


@router.get("/settings/prices")
async def prices(request: Request, ctx: RequestContext = require(A)) -> list[dict]:
    async with tx(request, ctx) as conn:
        return await fetch_all(conn, "select * from platform.llm_price where archived_at is null order by effective_from desc")


@router.post("/settings/prices", status_code=201)
async def add_price(request: Request, body: dict, ctx: RequestContext = require(A)) -> dict:
    async with tx(request, ctx) as conn:
        return await fetch_one(conn, """insert into platform.llm_price (institution_id, provider, model, input_per_mtok_inr,
                                           output_per_mtok_inr, effective_from)
                                        values (%s, %s, %s, %s, %s, coalesce(%s::date, current_date)) returning *""",
                               (ctx.institution_id, body["provider"], body["model"], body["input_per_mtok_inr"],
                                body["output_per_mtok_inr"], body.get("effective_from")))


@router.get("/settings/budget")
async def budget(request: Request, ctx: RequestContext = require(A)) -> dict:
    async with tx(request, ctx) as conn:
        return await fetch_one(conn, "select * from platform.budget_status") or {}


@router.put("/settings/budget")
async def put_budget(request: Request, body: dict, ctx: RequestContext = require(A)) -> dict:
    async with tx(request, ctx) as conn:
        return await fetch_one(conn, """insert into platform.usage_budget (institution_id, monthly_cap_inr, alert_pct)
                                        values (%s, %s, %s) on conflict (institution_id) do update
                                        set monthly_cap_inr = excluded.monthly_cap_inr, alert_pct = excluded.alert_pct returning *""",
                               (ctx.institution_id, body.get("monthly_cap_inr"), body.get("alert_pct", 80)))
