"""Programs, outcomes, matrix versions, terms and offerings (Module 1)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Request

from bluescholar.api.v1.deps import A, ACADEMIC, ANY, PC, require, tx
from bluescholar.core.db import RequestContext, fetch_all, fetch_one
from bluescholar.core.errors import not_found
from bluescholar.domain.accreditation import service

router = APIRouter(tags=["accreditation"])


@router.get("/programs")
async def programs(request: Request, ctx: RequestContext = require(*ANY)) -> list[dict]:
    async with tx(request, ctx) as conn:
        return await fetch_all(conn, "select id, code::text, name, level, duration_years from academic.program "
                                     "where archived_at is null order by code")


@router.post("/programs", status_code=201)
async def create_program(request: Request, body: dict, ctx: RequestContext = require(A)) -> dict:
    async with tx(request, ctx) as conn:
        return await fetch_one(conn, """insert into academic.program (institution_id, code, name, level, duration_years)
                                        values (%s, %s, %s, %s, %s) returning *""",
                               (ctx.institution_id, body["code"], body["name"], body.get("level", "ug"),
                                body.get("duration_years", 4)))


@router.get("/programs/{program_id:uuid}/outcomes")
async def outcomes(request: Request, program_id: uuid.UUID, ctx: RequestContext = require(*ACADEMIC)) -> list[dict]:
    async with tx(request, ctx) as conn:
        return await fetch_all(conn, "select id, kind, code, statement from academic.outcome where program_id = %s "
                                     "order by sort_order, code", (program_id,))


@router.get("/programs/{program_id:uuid}/courses")
async def courses(request: Request, program_id: uuid.UUID, ctx: RequestContext = require(*ANY)) -> list[dict]:
    async with tx(request, ctx) as conn:
        return await fetch_all(conn, """select c.id, c.code::text, c.name, c.semester,
                                               coalesce(json_agg(json_build_object('id', co.id, 'code', co.code, 'statement', co.statement)
                                                        order by co.sort_order, co.code) filter (where co.id is not null), '[]') as cos
                                          from academic.course c left join academic.course_outcome co
                                            on co.course_id = c.id and co.archived_at is null
                                         where c.program_id = %s group by c.id order by c.code""", (program_id,))


@router.get("/programs/{program_id:uuid}/matrix")
async def matrix(request: Request, program_id: uuid.UUID, version: int | None = None,
                 ctx: RequestContext = require(*ACADEMIC)) -> dict:
    async with tx(request, ctx) as conn:
        return await service.matrix(conn, program_id, version)


@router.post("/programs/{program_id:uuid}/matrix/{version_no}:activate")
async def activate_matrix(request: Request, program_id: uuid.UUID, version_no: int,
                          ctx: RequestContext = require(A, PC)) -> dict:
    async with tx(request, ctx) as conn:
        await conn.execute("update academic.matrix_version set status = 'superseded' where program_id = %s "
                           "and status = 'active'", (program_id,))
        row = await fetch_one(conn, """update academic.matrix_version set status = 'active', activated_at = now(),
                                              activated_by = %s where program_id = %s and version_no = %s returning *""",
                              (ctx.user_id, program_id, version_no))
        if row is None:
            raise not_found("matrix version")
        return row


@router.get("/terms")
async def terms(request: Request, ctx: RequestContext = require(*ANY)) -> list[dict]:
    async with tx(request, ctx) as conn:
        return await fetch_all(conn, "select * from academic.academic_term where archived_at is null order by starts_on desc")


@router.post("/terms", status_code=201)
async def create_term(request: Request, body: dict, ctx: RequestContext = require(A)) -> dict:
    async with tx(request, ctx) as conn:
        return await fetch_one(conn, "insert into academic.academic_term (institution_id, name, starts_on, ends_on) "
                                     "values (%s, %s, %s, %s) returning *",
                               (ctx.institution_id, body["name"], body["starts_on"], body["ends_on"]))


@router.get("/offerings")
async def offerings(request: Request, term_id: uuid.UUID | None = None, ctx: RequestContext = require(*ANY)) -> list[dict]:
    async with tx(request, ctx) as conn:
        return await fetch_all(conn, """select o.id, o.section, o.status, o.term_id, c.code::text as course_code, c.name as course_name,
                                               c.program_id, (select count(*) from academic.enrolment e where e.offering_id = o.id) as students
                                          from academic.offering o join academic.course c on c.id = o.course_id
                                         where %s::uuid is null or o.term_id = %s order by c.code, o.section""",
                               (term_id, term_id))


@router.post("/offerings/{offering_id:uuid}/faculty", status_code=201)
async def assign_faculty(request: Request, offering_id: uuid.UUID, body: dict, ctx: RequestContext = require(A, PC)) -> dict:
    async with tx(request, ctx) as conn:
        return await fetch_one(conn, """insert into academic.offering_faculty (institution_id, offering_id, user_id, is_course_lead)
                                        values (%s, %s, %s, %s) on conflict (offering_id, user_id)
                                        do update set is_course_lead = excluded.is_course_lead returning *""",
                               (ctx.institution_id, offering_id, body["user_id"], body.get("is_course_lead", False)))
