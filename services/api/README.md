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

LangSmith region: set `LANGSMITH_ENDPOINT` to match your account. For example, APAC accounts use
`https://apac.api.smith.langchain.com`; the default is US. A key from another region is refused with 403.

## LangSmith Studio

See and run the agents as graphs in LangSmith Studio. Studio is a web page that connects to a
local agent server (`langgraph dev`, configured by `langgraph.json`) on your machine.

```bash
.venv/bin/pip install -e '.[studio]'             # one time
.venv/bin/bluescholar studio --fake-llm          # local agent server on http://127.0.0.1:2024
.venv/bin/bluescholar studio-input bluescholar   # a ready input + configurable from the demo data
```

| What | Where |
|---|---|
| Local agent server | `http://127.0.0.1:2024` (health: `/ok`, API docs: `/docs`) |
| Studio (APAC) | https://apac.smith.langchain.com/studio/?baseUrl=http://127.0.0.1:2024 |
| Studio (US) | https://smith.langchain.com/studio/?baseUrl=http://127.0.0.1:2024 |
| Studio (EU) | https://eu.smith.langchain.com/studio/?baseUrl=http://127.0.0.1:2024 |
| Traces | LangSmith → Tracing → project `LANGSMITH_PROJECT` (default `bluescholar`) |

`bluescholar studio` prints the link for the region in `LANGSMITH_ENDPOINT`; `--port` changes the port.

Graphs (`langgraph.json`):

| Graph | What it does | `studio-input` |
|---|---|---|
| `bluescholar` | The whole board workflow N01-N20, ingestion to attainment outputs (below) | yes |
| `paper_extract` | Question paper → question tree | yes |
| `rubric_draft` | Question → rubric whose marks sum to the max (one retry) | yes |
| `page_classify` | Unlabelled script page → question label, or exception | no |
| `grading` | Answer crops → two grading passes → verdict and confidence tier | yes |
| `mapping_suggest` | Spreadsheet headers → column mapping | no |

The `bluescholar` workflow follows the board "BlueScholar AI workflow: ingestion to attainment
outputs", one node per card (N01-N20), left to right:

```mermaid
graph LR
  start([start]) --> N01[N01 outcome map import<br/>AI: mapping_suggest]
  start --> N04[N04 roster import]
  N01 --> N02[N02 paper structuring, CO tags, rubric drafts<br/>AI: paper_extract, rubric_draft]
  N02 --> N03{{N03 rubric approval and lock<br/>faculty gate}}
  N03 --> N05[N05 booklets and cover sheets]
  N04 --> N05
  N05 --> N06[N06 script intake and segmentation]
  N05 --> N15[N15 external marks import]
  N06 --> N07[N07-N11 AI grading<br/>AI: grading, 2 passes, tiers]
  N07 --> N12{{N12 calibration gate}}
  N12 --> N13{{N13 review queue}}
  N13 --> N14[N14 final marks]
  N14 --> N16{{N16 publish and lock<br/>HoD gate}}
  N15 --> N16
  N16 --> N17[N17 attainment engine]
  N17 --> N18{{N18 gap review}}
  N17 --> N19[N19 student skill record<br/>preview, after MVP]
  N18 --> N20[N20 reports, exports, dashboards]
  N20 --> e([end])
  N19 --> e
```

Each node drives the real system: it calls the API in-process as a seed user and runs the
background jobs it queued, like `bluescholar demo`. So every AI step runs its agent
(`mapping_suggest`, `paper_extract`, `rubric_draft`, `grading`) on the college key. Each agent run
is traced in LangSmith as a separate trace.

| Node | Board card | What runs |
|---|---|---|
| `n01_outcome_map_import` | 01 + input NBA workbook | accreditation import: detect sheets, AI mapping if needed, preview, commit |
| `n04_roster_import` | 04 + input roster | roster import with diff, commit |
| `n02_paper_structuring_and_rubric_drafts` | 02 + input paper, model answers | `paper:extract`, CO tags, `rubrics:draft` per leaf |
| `n03_rubric_approval_and_lock` | 03 (faculty gate) | approve rubrics, lock exam (pins the matrix) |
| `n05_booklets` | 05 | `generate_booklets` job |
| `n06_script_intake` | 06 + input scans | synthetic scans, rasterise, identify, segment, exceptions |
| `n07_n11_ai_grading` | 07-11 + input college key | estimate, `grade_answer` jobs: context, gateway, 2 passes, validation, tiers |
| `n12_calibration_gate` | 12 (faculty gate) | blind sample, agreement, bulk-accept unlock |
| `n13_review_queue` | 13 (faculty gate) | pending queue by tier |
| `n14_final_marks` | 14 | accept or override into `final_mark` |
| `n15_external_marks_import` | 15 + input external marks | external exam, marks CSV import, publish |
| `n16_publish_and_lock` | 16 (HoD gate) | publish, which fires `compute_attainment` |
| `n17_attainment_engine` | 17 + input config, indirect | indirect values, recompute, snapshot, CO and PO values |
| `n18_gap_review` | 18 (faculty) | "action taken" for COs below target |
| `n19_student_skill_record` | 19 (PRD P1, after MVP) | per-student CO % from final marks; read-only preview, not stored |
| `n20_reports_and_exports` | 20 + outputs O1-O5 | marks sheet, CO table (xlsx, pdf), PO table, program summary, dashboard numbers |

Input (`bluescholar studio-input bluescholar`): `paper_text`, `model_answers`, `students` (1-3),
`external_marks`, `indirect` (CO code: 0-3), `gates`. With `"gates": "auto"`, the gates approve
rubrics and accept every AI mark, and the AI mark stands in for the faculty blind grade. With
`"gates": "pause"`, the run stops at N03, N12, N13, N16 and N18; resume each to continue:
- N03: `{"reject": ["Q2"]}` stops the lock.
- N12: `{answer_id: marks}` gives the faculty blind grades.
- N13: `{answer_id: marks}` overrides AI marks.
- N18: `{CO code: action}` records the action taken.

The output gives ids, counts and attainment numbers only, never student names or roll numbers.

Unlike the other graphs, this one **writes to the database** it points at, as the demo does. Use
the dev database with the seed data (`bluescholar db reset` cleans it). Each run adds an exam,
an external exam and a draft CO-PO matrix version from the outcome import. `bluescholar studio`
sets `DEV_AUTH=true` for this; the dev server listens on 127.0.0.1 only.

Open the Studio link, pick a graph, paste the `input`,
and put the `configurable` fields in the run's configuration. Studio runs have no job, so each agent
builds its own database connection; it uses the college in `configurable.institution_id`
(default `STUDIO_INSTITUTION_ID`, the seed college) for its LLM key, budget and metering.
Needs the database settings in `.env` and, without `--fake-llm`, a valid key on that college.

Studio's own trace of a run is sent by the dev server, not through BlueScholar's scrubbing client
(model calls inside it still are). Use synthetic data in Studio; `studio-input` never includes
names or roll numbers.

If Studio says "Studio not available for this agent":
- Check the local server is running: `curl http://127.0.0.1:2024/ok`.
- Open the full link with `?baseUrl=…`. Opening Studio from the LangSmith menu drops it.
- Safari and Brave block an `https` page from calling `http://127.0.0.1`. Use Chrome (allow local
  network access), or run `.venv/bin/langgraph dev --tunnel` and put the printed `https://` address
  in `baseUrl`.

Studio always draws graphs top to bottom. For a left-to-right picture, export the graph as Mermaid:
`.venv/bin/python -c "from bluescholar.ai.graphs.workflow.graph import graph; print(graph.get_graph().draw_mermaid().replace('graph TD;', 'graph LR;'))"`.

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
