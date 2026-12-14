"""Imports (Module 1/2): upload -> parse job -> preview -> commit."""

from __future__ import annotations

import json
import uuid

from fastapi import APIRouter, File, Form, Request, UploadFile

from bluescholar.api.v1.deps import A, PC, F, require, tx
from bluescholar.core.db import RequestContext
from bluescholar.domain.imports import service

router = APIRouter(tags=["imports"])


@router.post("/imports", status_code=202)
async def create_import(request: Request, kind: str = Form(...), params: str = Form("{}"),
                        profile_id: uuid.UUID | None = Form(None), file: UploadFile = File(...),
                        ctx: RequestContext = require(A, PC, F)) -> dict:
    data = await file.read()
    async with tx(request, ctx) as conn:
        return await service.create(conn, ctx, kind, file.filename or "upload", data, json.loads(params), profile_id)


@router.get("/imports/{import_id:uuid}")
async def get_import(request: Request, import_id: uuid.UUID, ctx: RequestContext = require(A, PC, F)) -> dict:
    async with tx(request, ctx) as conn:
        return await service.get(conn, import_id)


@router.post("/imports/{import_id:uuid}:commit")
async def commit_import(request: Request, import_id: uuid.UUID, body: dict | None = None,
                        ctx: RequestContext = require(A, PC, F)) -> dict:
    async with tx(request, ctx) as conn:
        return await service.commit(conn, ctx, import_id, body or {})
