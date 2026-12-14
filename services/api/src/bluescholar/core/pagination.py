"""Opaque keyset cursors: base64(json of the last row's sort values)."""

from __future__ import annotations

import base64
import json
from typing import Any

from bluescholar.core.errors import unprocessable


def encode_cursor(values: list[Any]) -> str:
    return base64.urlsafe_b64encode(json.dumps([str(v) for v in values]).encode()).decode()


def decode_cursor(cursor: str | None) -> list[str] | None:
    if not cursor:
        return None
    try:
        return json.loads(base64.urlsafe_b64decode(cursor.encode()))
    except (ValueError, json.JSONDecodeError) as exc:
        raise unprocessable("invalid cursor") from exc


def page(rows: list[dict], limit: int, key: Any) -> dict:
    """rows were fetched with limit+1; returns {items, next_cursor}."""
    more = len(rows) > limit
    items = rows[:limit]
    return {"items": items, "next_cursor": encode_cursor(key(items[-1])) if more and items else None}
