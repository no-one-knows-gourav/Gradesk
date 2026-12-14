"""Monthly LLM spend cap per college (platform.usage_budget)."""

from __future__ import annotations

import uuid
from decimal import Decimal

from bluescholar.ai.gateway.errors import BudgetExceeded
from bluescholar.core.db import Conn, fetch_one


async def month_spend(conn: Conn, institution_id: uuid.UUID) -> Decimal:
    row = await fetch_one(conn, """select coalesce(sum(cost_inr), 0) as spent from platform.llm_usage
                                    where institution_id = %s and created_at >= date_trunc('month', now())""",
                          (institution_id,))
    return row["spent"]


async def check(conn: Conn, institution_id: uuid.UUID) -> None:
    row = await fetch_one(conn, "select monthly_cap_inr from platform.usage_budget where institution_id = %s",
                          (institution_id,))
    if row is None or row["monthly_cap_inr"] is None:
        return
    spent = await month_spend(conn, institution_id)
    if spent >= row["monthly_cap_inr"]:
        raise BudgetExceeded(f"monthly LLM budget of ₹{row['monthly_cap_inr']} reached (spent ₹{spent})")
