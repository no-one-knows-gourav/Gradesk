# BlueScholar API (FastAPI + job runner + LangGraph)

Everything runs from the `bluescholar` CLI.

## Quick start (local Postgres 16)

```bash
cd services/api
python3.12 -m venv .venv && .venv/bin/pip install -e '.[dev]'   # or: pip install -e .
cp ../../.env.example ../../.env        # set DATABASE_URL_OWNER to a superuser DSN on an empty database

.venv/bin/bluescholar db migrate        # applies supabase/migrations (tracked)
.venv/bin/bluescholar db seed           # two demo colleges
.venv/bin/bluescholar db create-login-roles   # prints DATABASE_URL_API / _WORKER / _REPORTING -> put in .env
.venv/bin/bluescholar demo              # full pipeline, offline (fake LLM, synthetic scans)
```

`demo` drives the real API in-process: exam + CO-tagged paper -> AI rubric drafts ->
lock -> booklets (PDF with QR codes) -> synthetic scans with shaded bubbles -> intake
(rasterise, QR identify, segment) -> two-pass AI grading + tiering -> review/final marks ->
publish -> CO/PO attainment -> xlsx/pdf exports. Files land in `.data/demo/`.

Use the login-role DSNs, not a superuser: superusers bypass row-level security.

## Commands

| Command | What it does |
|---|---|
| `bluescholar serve [--port 8000]` | API + in-process job runner (free-tier layout). Docs at `/v1/docs` |
| `bluescholar api` / `bluescholar worker [--types a,b]` | API only / job runner only |
| `bluescholar call GET /v1/me --as hod` | call any route in-process with dev auth (`--data JSON`, `--file`, `--form k=v`, `--drain`) |
| `bluescholar jobs list [--status failed]` / `jobs drain` | inspect / run queued jobs |
| `bluescholar db migrate|seed|reset|test|create-login-roles` | database management |

Seed aliases for `--as`: `admin`, `hod` (coordinator), `faculty`, `examcell`, or any app_user id.

## Tracing (LangSmith)

Set `LANGSMITH_TRACING=true` and `LANGSMITH_API_KEY` (and optionally `LANGSMITH_PROJECT`). Then:

- each agent run (`grading`, `rubric_draft`, `paper_extract`, `page_classify`, `mapping_suggest`) is one trace
  with a span per node, tagged `institution:<id>` and carrying job / exam / question ids as metadata;
- every provider call is an `llm` span (`<provider>:<purpose>`) under the node that made it, with model,
  prompt version and token usage; the key test and `evals/run_evals.py` are traced too.

Never sent: the student's name and roll number (`forbidden_terms`), API keys, raw bytes or answer images
(shown as `<image … bytes>`). `LANGSMITH_HIDE_CONTENT=true` also drops prompts, transcripts and outputs.
If LangSmith is down or the key is wrong, runs are dropped with a warning; grading is unaffected.

## LangSmith Studio

See and run the five agents (`grading`, `rubric_draft`, `paper_extract`, `page_classify`,
`mapping_suggest`) as graphs in LangSmith Studio:

```bash
.venv/bin/pip install -e '.[studio]'
.venv/bin/bluescholar studio --fake-llm      # prints the Studio URL for your LangSmith region
.venv/bin/bluescholar studio-input grading   # a ready input + configurable from the demo data
```

Open the printed URL (`…/studio/?baseUrl=http://127.0.0.1:2024`), pick a graph, paste the `input`,
and put the `configurable` fields in the run's configuration. Studio runs have no job, so each agent
builds its own database connection; it uses the college in `configurable.institution_id`
(default `STUDIO_INSTITUTION_ID`, the seed college) for its LLM key, budget and metering.
Needs the database settings in `.env` and, without `--fake-llm`, a valid key on that college.

Studio's own trace of a run is sent by the dev server, not through BlueScholar's scrubbing client
(model calls inside it still are). Use synthetic data in Studio; `studio-input` never includes
names or roll numbers.

## Tests

```bash
.venv/bin/pytest                         # unit + graph tests
BS_INTEGRATION=1 .venv/bin/pytest        # + API access tests against the seeded database in .env
DATABASE_URL_OWNER=<empty db> .venv/bin/bluescholar db test   # SQL suite (RLS, lifecycle, tenancy)
python ../../evals/run_evals.py          # grading eval
```

## Layout

- `api/v1/*` routes (problem+json errors, Idempotency-Key, If-Match on final marks)
- `domain/*` services: imports, accreditation, roster, exams, intake, grading, review, attainment, exports
- `ai/` gateway (BYOK keys, budget, metering, concurrency slots, provider adapters), prompts, schemas, LangGraph graphs
- `intake/` booklet geometry, OpenCV/zxing vision, intake pipeline
- `jobs/` runner (`platform.claim_jobs`, leases, retries) and one handler per job type
