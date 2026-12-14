"""`bluescholar` command line: run the API / worker, manage the database, call
the API in-process, and run an offline end-to-end demo.

    bluescholar db migrate && bluescholar db seed
    bluescholar serve                      # API + in-process job runner
    bluescholar worker                     # job runner only
    bluescholar call GET /v1/me --as 00000000-0000-7000-8000-00000000a003
    bluescholar demo                       # whole pipeline with the fake LLM and synthetic scans
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import typer

from bluescholar.config import REPO_ROOT, get_settings, reset_settings

app = typer.Typer(help="BlueScholar backend CLI", no_args_is_help=True)
db_app = typer.Typer(help="Database: migrations, seed, tests", no_args_is_help=True)
jobs_app = typer.Typer(help="Background jobs", no_args_is_help=True)
app.add_typer(db_app, name="db")
app.add_typer(jobs_app, name="jobs")

SUPA = REPO_ROOT / "supabase"
SEED_USERS = {
    "admin": "00000000-0000-7000-8000-00000000a001",
    "hod": "00000000-0000-7000-8000-00000000a002",
    "faculty": "00000000-0000-7000-8000-00000000a003",
    "examcell": "00000000-0000-7000-8000-00000000a004",
}
SEED_OFFERING = "00000000-0000-7000-8000-0000000000ab"


def _echo(obj: Any) -> None:
    typer.echo(json.dumps(obj, indent=2, default=str))


# ============================================================================ servers
@app.command()
def serve(host: str = "127.0.0.1", port: int = 8000, reload: bool = False, jobs: bool = True) -> None:
    """Run the API (and, by default, the job runner in the same process)."""
    import uvicorn

    os.environ["RUN_JOBS_IN_API"] = "true" if jobs else "false"
    reset_settings()
    uvicorn.run("bluescholar.main:app_factory", factory=True, host=host, port=port, reload=reload)


@app.command()
def api(host: str = "127.0.0.1", port: int = 8000) -> None:
    """Run the API without the job runner."""
    serve(host, port, False, jobs=False)


@app.command()
def worker(types: str = typer.Option("", help="Comma-separated job types (default: all)"),
           concurrency: int = 0) -> None:
    """Run only the job runner (separate process / container)."""
    from bluescholar.core import logging as app_logging

    app_logging.configure(json_logs=get_settings().env == "prod")

    async def main() -> None:
        import bluescholar.jobs.handlers  # noqa: F401
        from bluescholar.ai.gateway import slots
        from bluescholar.jobs.runner import JobRunner
        from bluescholar.main import make_db

        s = get_settings()
        db = make_db(s)
        await db.open()
        runner = JobRunner(db, concurrency=concurrency or s.job_concurrency,
                           types=[t for t in types.split(",") if t] or None)
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, runner.stop)
        try:
            await runner.run()
        finally:
            await slots.close()
            await db.close()

    asyncio.run(main())


# ============================================================================ database
def _owner_conn():  # noqa: ANN202
    import psycopg

    return psycopg.connect(get_settings().owner_dsn, autocommit=True)


SUPABASE_STUBS = """
do $$ begin
  if not exists (select 1 from pg_roles where rolname = 'anon') then create role anon nologin; end if;
  if not exists (select 1 from pg_roles where rolname = 'authenticated') then create role authenticated nologin; end if;
  if not exists (select 1 from pg_roles where rolname = 'service_role') then create role service_role nologin; end if;
end $$;
create schema if not exists auth;
create table if not exists auth.users (id uuid primary key, email text);
"""


@db_app.command("migrate")
def db_migrate() -> None:
    """Apply pending supabase/migrations/*.sql (tracked in supabase_migrations.schema_migrations)."""
    with _owner_conn() as conn:
        if conn.execute("select to_regclass('auth.users') is null").fetchone()[0]:
            typer.echo("plain Postgres detected: creating Supabase stubs (auth.users, anon/authenticated/service_role)")
            conn.execute(SUPABASE_STUBS)
        conn.execute("create schema if not exists supabase_migrations; create table if not exists "
                     "supabase_migrations.schema_migrations (version text primary key, name text, statements text[])")
        done = {r[0] for r in conn.execute("select version from supabase_migrations.schema_migrations")}
        n = 0
        for f in sorted((SUPA / "migrations").glob("*.sql")):
            version = f.name.split("_", 1)[0]
            if version in done:
                continue
            typer.echo(f"apply {f.name}")
            with conn.transaction():
                conn.execute(f.read_text())
                conn.execute("insert into supabase_migrations.schema_migrations (version, name) values (%s, %s)",
                             (version, f.stem.split("_", 1)[1]))
            n += 1
        typer.echo(f"{n} migration(s) applied" if n else "database is up to date")


@db_app.command("seed")
def db_seed() -> None:
    """Load supabase/seed.sql (two demo colleges)."""
    with _owner_conn() as conn:
        conn.execute((SUPA / "seed.sql").read_text())
    typer.echo("seeded. Dev users: " + ", ".join(f"{k}={v}" for k, v in SEED_USERS.items()))


@db_app.command("reset")
def db_reset(yes: bool = typer.Option(False, "--yes", help="Confirm dropping every BlueScholar schema")) -> None:
    """Drop all app schemas and re-apply migrations + seed. Dev only."""
    if get_settings().env == "prod":
        raise typer.BadParameter("refusing to reset a prod database")
    if not yes:
        typer.confirm("Drop all BlueScholar schemas and data?", abort=True)
    with _owner_conn() as conn:
        conn.execute("drop schema if exists app, core, academic, assessment, intake, grading, attainment, platform, "
                     "supabase_migrations cascade")
    db_migrate()
    db_seed()


@db_app.command("test")
def db_test() -> None:
    """Run the SQL test suite (needs psql and an EMPTY database in DATABASE_URL_OWNER)."""
    env = {**os.environ, "DATABASE_URL": get_settings().owner_dsn}
    raise typer.Exit(subprocess.call([str(SUPA / "scripts" / "db_test.sh")], env=env))


@db_app.command("create-login-roles")
def db_create_login_roles(password: str = typer.Option("", help="Password for all three logins (default: random)")) -> None:
    """Create bs_api_login / bs_worker_login / bs_reporting_login (dev) and print the DSNs to put in .env."""
    from psycopg import sql
    import secrets

    from psycopg.conninfo import conninfo_to_dict

    password = password or secrets.token_urlsafe(18)

    with _owner_conn() as conn:
        for login, role in (("bs_api_login", "bs_api"), ("bs_worker_login", "bs_worker"),
                            ("bs_reporting_login", "bs_reporting")):
            exists = conn.execute("select 1 from pg_roles where rolname = %s", (login,)).fetchone()
            verb = "alter" if exists else "create"
            conn.execute(sql.SQL(f"{verb} role {{}} login password {{}} nobypassrls").format(
                sql.Identifier(login), sql.Literal(password)))
            conn.execute(sql.SQL("grant {} to {}").format(sql.Identifier(role), sql.Identifier(login)))
    base = conninfo_to_dict(get_settings().owner_dsn)
    for env, login in (("DATABASE_URL_API", "bs_api_login"), ("DATABASE_URL_WORKER", "bs_worker_login"),
                       ("DATABASE_URL_REPORTING", "bs_reporting_login")):
        info = {**base, "user": login, "password": password}
        dsn = f"postgresql://{info['user']}:{password}@{info.get('host', 'localhost')}:{info.get('port', 5432)}/{info['dbname']}"
        typer.echo(f"{env}={dsn}")


# ============================================================================ jobs
@jobs_app.command("list")
def jobs_list(status: str = "", limit: int = 30) -> None:
    """Recent jobs (owner connection, all colleges)."""
    with _owner_conn() as conn:
        rows = conn.execute("""select id, type, status, attempts, left(coalesce(last_error, ''), 120), created_at
                                 from platform.job where %s = '' or status::text = %s
                                order by created_at desc limit %s""", (status, status, limit)).fetchall()
    for r in rows:
        typer.echo("  ".join(str(x) for x in r))


@jobs_app.command("drain")
def jobs_drain() -> None:
    """Run queued jobs inline until the queue is empty, then exit."""
    async def main() -> None:
        async with _app_ctx(run_jobs=False) as (_, a):
            n = await _drain(a)
            typer.echo(f"{n} job(s) executed")

    asyncio.run(main())


# ============================================================================ LangSmith Studio
API_DIR = Path(__file__).resolve().parents[2]


@app.command()
def studio(port: int = 2024, fake_llm: bool = typer.Option(False, "--fake-llm", help="Use the offline fake provider")) -> None:
    """Serve the five agents for LangSmith Studio (`langgraph dev`). Needs `pip install -e '.[studio]'`."""
    import shutil

    exe = shutil.which("langgraph") or str(Path(sys.executable).parent / "langgraph")
    if not Path(exe).exists():
        raise typer.BadParameter("langgraph-cli is not installed: pip install -e '.[studio]'")
    env = {**os.environ, **({"LLM_FAKE": "true"} if fake_llm else {})}
    host = get_settings().langsmith_endpoint.replace("://api.", "://").replace("://eu.api.", "://eu.").replace(
        "://apac.api.", "://apac.")
    typer.echo(f"Studio: {host}/studio/?baseUrl=http://127.0.0.1:{port}")
    raise typer.Exit(subprocess.call([exe, "dev", "--port", str(port), "--no-browser"], cwd=API_DIR, env=env))


@app.command("studio-input")
def studio_input(graph: str = typer.Argument("grading", help="bluescholar | grading | rubric_draft | paper_extract"),
                 answer_id: str = typer.Option("", help="grading: answer to load (default: latest graded one)")) -> None:
    """Print a ready-to-paste Studio input (and configurable) built from the dev database.
    Student names and roll numbers are never included."""
    if graph == "rubric_draft":
        _echo({"input": {"question": {"label": "Q1", "body": "Explain a stack and its two main operations.",
                                      "max_marks": 5, "bloom_level": 2}, "cos": [], "model_answer": "",
                         "step": 0.5, "attempts": 0}})
        return
    if graph == "paper_extract":
        _echo({"input": {"text": "Q1. Define a stack. [4]\nQ2. Explain binary search. [6]", "page_blob_ids": []}})
        return
    if graph == "bluescholar":
        with _owner_conn() as conn:
            rows = conn.execute("""
                select a.crop_blob_ids, s.exam_id, a.institution_id from intake.answer a
                  join intake.script s on s.id = a.script_id
                 where cardinality(a.crop_blob_ids) > 0 order by a.created_at desc limit 4""").fetchall()
        answers = [{"answer_id": None, "question_label": "Q1" if i % 2 == 0 else "Q2",
                    "crop_blob_ids": [str(c) for c in dict.fromkeys(r[0])]} for i, r in enumerate(rows)]
        answers.append({"answer_id": None, "question_label": "Q2", "crop_blob_ids": []})   # a blank answer
        out: dict = {"input": {
            "paper_text": "Q1. Define a stack and give its two main operations. [4]\n"
                          "Q2. Explain binary search and state its time complexity. [6]",
            "model_answers": {"Q1": "A LIFO structure; push adds to the top, pop removes from the top.",
                              "Q2": "Repeatedly halve a sorted range by comparing with the middle; O(log n)."},
            "cos": [], "step": 0.5, "pages": [], "answers": answers, "review": False, "forbidden_terms": []}}
        if rows:
            out["configurable"] = {"institution_id": str(rows[0][2]), "exam_id": str(rows[0][1])}
        _echo(out)
        return
    with _owner_conn() as conn:
        row = conn.execute("""
            select a.id, a.crop_blob_ids, q.id as question_id, q.label, q.body, q.max_marks, r.body as rubric,
                   s.exam_id, a.institution_id
              from intake.answer a join intake.script s on s.id = a.script_id
              join assessment.question q on q.id = a.question_id
              join assessment.rubric r on r.question_id = q.id and r.status = 'approved'
             where cardinality(a.crop_blob_ids) > 0 and (%s = '' or a.id::text = %s)
             order by a.created_at desc limit 1""", (answer_id, answer_id)).fetchone()
    if row is None:
        raise typer.BadParameter("no answer with crops and an approved rubric; run `bluescholar demo` first")
    aid, crops, qid, label, body, mx, rubric, exam, inst = row
    _echo({"input": {"answer_id": str(aid), "question": {"label": label, "body": body or "", "max_marks": float(mx)},
                     "graded_label": None, "rubric": rubric, "anchors": [],
                     "crop_blob_ids": [str(c) for c in dict.fromkeys(crops)], "dual_pass": True,
                     "forbidden_terms": [], "passes": []},
           "configurable": {"institution_id": str(inst), "exam_id": str(exam), "question_id": str(qid)}})


# ============================================================================ in-process API client
@asynccontextmanager
async def _app_ctx(run_jobs: bool = False):  # noqa: ANN202
    import httpx

    from bluescholar.main import create_app

    a = create_app(run_jobs=run_jobs)
    async with a.router.lifespan_context(a):
        transport = httpx.ASGITransport(app=a)
        async with httpx.AsyncClient(transport=transport, base_url="http://bluescholar.local", timeout=600) as client:
            yield client, a


async def _drain(a) -> int:  # noqa: ANN001
    import bluescholar.jobs.handlers  # noqa: F401
    from bluescholar.jobs.runner import JobRunner

    return await JobRunner(a.state.db, concurrency=4).drain()


def _user(name_or_id: str) -> str:
    return SEED_USERS.get(name_or_id, name_or_id)


@app.command()
def call(method: str, path: str, as_user: str = typer.Option("faculty", "--as", help="app_user id or seed alias"),
         data: str = typer.Option(None, help="JSON body"), file: Path = typer.Option(None, help="multipart file"),
         form: list[str] = typer.Option([], help="multipart form field k=v"), drain: bool = False) -> None:
    """Call the API in-process with dev auth, e.g. `bluescholar call GET /v1/me --as hod`."""
    os.environ["DEV_AUTH"] = "true"
    reset_settings()

    async def main() -> None:
        async with _app_ctx() as (client, a):
            kw: dict[str, Any] = {"headers": {"X-Dev-User": _user(as_user)}}
            if file:
                kw["files"] = {"file": (file.name, file.read_bytes())}
                kw["data"] = dict(f.split("=", 1) for f in form)
            elif data:
                kw["json"] = json.loads(data)
            r = await client.request(method.upper(), path, **kw)
            typer.echo(f"HTTP {r.status_code}", err=True)
            try:
                _echo(r.json())
            except ValueError:
                typer.echo(r.text[:2000])
            if drain:
                typer.echo(f"drained {await _drain(a)} job(s)", err=True)

    asyncio.run(main())


@app.command()
def demo(students: int = typer.Option(3, help="seeded students to write scripts for (max 3)"),
         out: Path = typer.Option(REPO_ROOT / ".data" / "demo", help="where to write the booklet and exports")) -> None:
    """End-to-end on the seed data with the offline fake LLM: paper -> rubrics -> lock -> booklets ->
    synthetic scans -> intake -> AI grading -> review -> publish -> attainment -> exports."""
    os.environ.update(DEV_AUTH="true", LLM_FAKE="true")
    reset_settings()
    from bluescholar.demo import run

    asyncio.run(run(_app_ctx, _drain, SEED_USERS, SEED_OFFERING, students, out))


def main() -> None:
    try:
        app()
    except KeyboardInterrupt:
        sys.exit(130)


