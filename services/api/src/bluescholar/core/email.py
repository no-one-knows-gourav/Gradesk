"""Email notices through Resend (free: 100/day). Logs instead when no key is set."""

from __future__ import annotations

import logging

import httpx

from bluescholar.config import get_settings

log = logging.getLogger(__name__)


async def send(to: str, subject: str, text: str) -> None:
    s = get_settings()
    if not s.resend_api_key:
        log.info("email (not sent, no RESEND_API_KEY) to=%s subject=%s", to, subject)
        return
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.post("https://api.resend.com/emails", headers={"Authorization": f"Bearer {s.resend_api_key}"},
                         json={"from": s.email_from, "to": [to], "subject": subject, "text": text})
        if r.status_code >= 400:
            log.warning("resend failed %s: %s", r.status_code, r.text[:200])
