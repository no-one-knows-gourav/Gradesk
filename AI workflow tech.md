# AI workflow: requirements, HLD, LLD and tech stack

Dec 13, 2026 · @Saigourav

The AI workflow runs on a ₹0 stack where every provider needs only a sign-up, never a card: Cloudflare Pages for the web app, one Render free web service for the API and job runner, and one Supabase free project in Mumbai for the database, auth, files and secrets. Only four of the 20 steps call an LLM, all through one gateway on the college's own key, and every step is reached through the versioned `/v1` REST API. These free plans carry a pilot of 1 to 3 colleges, not a large user base; each limit and its paid next step is listed under Free hosting and cloud.

## Technical requirements

Ten functional requirements cover the 20 steps; the non-functional targets are the pilot numbers from the HLD + LLD tab.

| ID | Functional requirement | Steps |
| --- | --- | --- |
| AI-F1 | Import the NBA workbook; the LLM may suggest a column mapping from headers only | 01 |
| AI-F2 | Draft the question tree from the paper and a rubric per leaf; criteria marks must sum to the question max | 02 |
| AI-F3 | Lock an exam only when every leaf has marks, a CO tag and an approved rubric | 03 |
| AI-F4 | Split scanned PDFs into per-student, per-question crops; unresolved pages go to an exceptions queue | 05, 06 |
| AI-F5 | Grade every answer with two independent structured-output passes on the college's key | 07, 08, 09 |
| AI-F6 | Validate and tier every suggestion; AI output is never written as a final mark | 10, 11 |
| AI-F7 | Unlock bulk accept per question only after the calibration gate passes | 12 |
| AI-F8 | Faculty finalise every mark; every change is audited | 13, 14, 15, 16 |
| AI-F9 | Compute attainment from final marks only, reproducible from a stored snapshot | 17, 18, 19 |
| AI-F10 | Export in the college's own templates through short-lived signed links | 20 |

| Concern | Pilot target on the free stack |
| --- | --- |
| Infrastructure cost | ₹0 a month; every provider signed up with email or GitHub only, no card on file anywhere |
| Intake throughput | 600 scripts within 1 hour of upload; to fit a 512 MB server, the exam cell's browser rasterises pages and reads QR codes, so the server handles only page images (re-measure on the free tier) |
| Grading throughput | One 120-student course (about 720 answers, 2 passes) within 1 hour at 8 parallel calls; bound by the college key's rate limit, not our CPU |
| Review latency | Next answer in under 300 ms once the API is awake; a keep-warm ping runs during exam windows because a cold start takes up to a minute |
| Availability | Best effort: free plans carry no uptime promise. The 99.5% target applies after the paid upgrade |
| Residency | Database, auth, files and secrets in Supabase Mumbai (ap-south-1); API compute in Render Singapore, the nearest free region; LLM calls only to the college's chosen provider. The pilot DPA must name Singapore processing |
| Privacy | No names, roll numbers or cover pages sent to an LLM; BlueScholar is the data processor under the DPDP Act, 2023 |
| LLM cost control | Estimate before every run, monthly cap per college, every call metered |
| Provider portability | OpenAI, Anthropic and Google behind one interface; a model change is a setting, not a code change |
| Reproducibility | Approved rubrics immutable; model and prompt version stored with each suggestion; attainment snapshots hashed |
| Accuracy gate | High-tier AI marks agree with faculty on at least 90% of the calibration set before bulk accept |

## At a glance

&#91;embedded content: AI workflow architecture · 1 API, 3 worker pools, 3 stores\]

On the free tier the API and its job runner share one Render container: the API writes job rows and the runner claims them from Postgres. Files go between the browser and Supabase Storage directly, and the LLM gateway makes the one outbound call, on the college's key.

## Free hosting and cloud

Eight free plans, none needing a card, run the whole pilot at ₹0 a month. Free plans are meant for previews and small projects, so the stack moves to paid tiers when the first college signs a paid contract.

| Need | Service and free plan | What the free plan gives | Card at sign-up | Region | Limit that bites first |
| --- | --- | --- | --- | --- | --- |
| Web app | [Cloudflare Pages](https://developers.cloudflare.com/pages/platform/limits/) | Static Next.js export on a global CDN; static requests free and unlimited; 500 builds a month | No | Global | None for a static app; Pages Functions would share the Workers quota of 100,000 requests a day |
| API and job runner | [Render free web service](https://render.com/docs/free) (Docker) | One 512 MB container, 750 instance hours a month, HTTPS and a custom domain | No | Singapore ([no India region](https://render.com/docs/regions)) | Sleeps after 15 idle minutes and takes about a minute to wake; only web services, Postgres and Key Value are free, so job workers run inside the API process |
| Database, auth, files, secrets | [Supabase Free](https://supabase.com/pricing) | Postgres 500 MB, 1 GB file storage, 5 GB egress, 50,000 monthly active users, Vault | No | [Mumbai, ap-south-1](https://supabase.com/docs/guides/platform/regions) | Project pauses after 1 week with no requests; 2 active projects |
| Email | [Resend](https://resend.com/docs/knowledge-base/resend-sending-limits) | 3,000 emails a month | No | n/a | 100 emails a day |
| Error tracking | [Sentry Developer](https://sentry.io/pricing/) | 5,000 errors a month, tracing, email alerts | No | n/a | One user |
| Logs and metrics | [Grafana Cloud Free](https://grafana.com/pricing/) | 50 GB of logs a month, 10,000 metric series | No | n/a | 14-day retention |
| CI and keep-warm ping | [GitHub Actions](https://docs.github.com/en/billing/concepts/product-billing/github-actions) | 2,000 minutes a month in private repos; free in public repos | No | n/a | The ping runs from a separate public repo so it uses no private minutes |
| LLM calls while building | [Gemini API free tier](https://ai.google.dev/gemini-api/docs/billing) | Rate-limited free quota | No | n/a | Free-tier prompts [may be used to improve Google products and read by human reviewers](https://simonwillison.net/2024/oct/17/gemini-terms-of-service/): synthetic scripts only, never real student data |

**Options checked and left out**

| Option | Why it is out |
| --- | --- |
| [Vercel Hobby](https://vercel.com/docs/plans/hobby) | Personal, non-commercial use only |
| [Koyeb](https://www.koyeb.com/docs/faq/pricing) | Card required to prevent fraud and abuse |
| Fly.io, Google Cloud Run, Oracle Cloud | Card required ([comparison, Sept 2026](https://flaviocopes.com/hosting-free-tiers.md)) |
| [Hugging Face Spaces](https://huggingface.co/docs/hub/en/spaces-overview) (Docker) | Docker Spaces now need a paid plan to create |
| Railway | $5 trial credit for 30 days, then $1 of usage a month |
| [Cloudflare R2](https://developers.cloudflare.com/r2/pricing/) | 10 GB free with no egress fees, but it [may ask for a payment method](https://tech-insider.org/au/?p=824) before the first bucket; use only if it does not |
| [Azure for Students](https://azure.microsoft.com/free/students/) | No card and $100 of credit, but tied to your student status and disabled when the credit runs out; kept as a fallback if compute must sit in India |
| [Neon Free](https://neon.com/faqs/managed-postgres-databases-free-tier) | No card and 1 GB per project, but no auth, files or vault; Supabase covers four needs in one project |

**What breaks first, and the fix**

| Limit | Free-tier workaround | Paid next step |
| --- | --- | --- |
| Supabase pauses after 1 idle week | The keep-warm ping also runs a small query | Supabase Pro, $25 a month, removes the pause |
| 1 GB of files | Never store whole PDFs: the browser uploads page images, pages are deleted after segmentation, and crops are kept as grayscale WebP | Supabase Pro includes 100 GB |
| 500 MB of Postgres | After publish, move transcripts and reasoning from `grade_suggestion` into storage | Supabase Pro includes 8 GB |
| Render cold starts | Ping every 10 minutes during exam windows only | A paid Render instance that never sleeps |
| 512 MB server memory | Rasterising and QR reading happen in the exam cell's browser | Separate paid services for the intake, grading and export pools |

## Tech stack

The stack keeps Python for everything that touches PDFs, images, Excel and LLMs, and leans on one Supabase project for every stateful need. Rows marked *proposed* are additions to the HLD + LLD tab.

| Layer | Choice | Runs on (free plan) | Used by steps |
| --- | --- | --- | --- |
| Web app | Next.js static export, React, TypeScript | Cloudflare Pages | All UI steps (01 to 04, 12, 13, 16, 18, 20) |
| API | Python 3.12, FastAPI, Pydantic v2, OpenAPI 3.1 generated from the code, one Docker image | Render free web service, Singapore | Every step's entry point |
| Job runner | An asyncio loop inside the API process claims `platform.job` rows with `SELECT ... FOR UPDATE SKIP LOCKED`; the intake, grading and export pools become separate services after the upgrade | Same Render service | 01, 02, 05, 06, 07 to 11, 17, 19, 20 |
| Auth | Supabase Auth: email OTP, Google and Microsoft sign-in, JWT. SAML SSO is not on the free plan | Supabase Free | Every API call |
| Database | Postgres with row-level security | Supabase Free, Mumbai | Every step |
| Files | Supabase Storage with short-lived signed upload and download URLs | Supabase Free (1 GB) | 01, 02, 05, 06, 09, 15, 20 |
| Secrets | Supabase Vault holds each college's LLM key and the QR signing key, encrypted at rest | Supabase Free | 05, 08 |
| Rasterise and QR (browser) | PDF.js and zxing-wasm in a Web Worker on the exam cell's machine (*proposed*) | The user's browser | 06 |
| Bubble detection (server) | OpenCV headless, page by page to stay inside 512 MB | Render service | 06 |
| LLM access | Official OpenAI, Anthropic and Google Python SDKs behind one gateway module | College's own key; Gemini free tier with synthetic data while building | 01, 02, 06 (fallback), 09 |
| LLM models | A vision-capable model the college picks; a cheaper one allowed for 1 and 2 mark questions | College's provider | 02, 06, 09 |
| Spreadsheets and reports | openpyxl, Jinja2 HTML templates, WeasyPrint | Render service | 01, 04, 15, 20 |
| Progress events | Server-Sent Events from FastAPI (*proposed*) | Render service | 06, 09, 17, 20 |
| Webhooks | Outbound HTTPS with HMAC-SHA256 signatures, sent as jobs (*proposed*) | Render service | 16, 17, 20 |
| Email | Resend | Resend free | 08, 20 |
| Observability | Sentry for errors, Grafana Cloud for logs and metrics, structured logs with `request_id` | Sentry Developer, Grafana Cloud Free | All |
| CI and keep-warm | GitHub Actions: tests and deploys; a scheduled ping from a public repo during exam windows | GitHub Free | All |
| AI quality checks | A fixed eval set of past scripts with faculty marks, run in CI on every prompt or model change (*proposed*) | GitHub Actions | 02, 09, 11 |

## Stage 1: ingestion and setup

Two of the six steps call an LLM (01 and 02), and step 06 calls one only as a fallback. Everything else is deterministic Python behind REST routes.

| Step | Runs as | Tech and model | Connector or service | API exposed |
| --- | --- | --- | --- | --- |
| 01 Outcome map import | API route + import job | openpyxl sheet scoring on header patterns; **text LLM** suggests a column mapping from header cells only | Object storage, LLM gateway (`mapping_suggest`) | `POST /v1/imports/accreditation` returns 202 + import id; `GET /v1/imports/{id}/preview`; `POST /v1/imports/{id}/commit` |
| 02 Paper structuring, CO tagging, rubric drafting | API routes + `extract_paper` and `draft_rubric` jobs | **Vision LLM** reads paper pages into a question tree; **text LLM** drafts rubric JSON; Pydantic validator checks criteria sum to max | LLM gateway (`paper_extract`, `rubric_draft`), object storage | `PUT /v1/exams/{id}/paper`; `POST /v1/exams/{id}/paper:extract` (*proposed*) returns 202 + job id; `POST /v1/questions/{id}/rubric:draft` returns 202 + job id |
| 03 Rubric approval and exam lock | API route, one Postgres transaction | State checks in the exam service; audit row in the same transaction | None | `POST /v1/rubrics/{id}:approve`; `POST /v1/exams/{id}:lock` (409 if any leaf lacks marks, a CO tag or an approved rubric) |
| 04 Roster import | API route + import job | openpyxl and CSV parsing; roll-number pattern per college | Object storage | `POST /v1/imports/roster`, then the same preview and commit routes as 01; `GET /v1/offerings/{id}/students` |
| 05 Booklet and cover sheet generator | Job fired by exam lock | Jinja2 + WeasyPrint for pages; segno for QR codes (*proposed*); HMAC-SHA256 signature on each cover | Signing key in Supabase Vault, Supabase Storage | `GET /v1/exams/{id}/booklets.pdf` redirects to a presigned URL |
| 06 Script intake and segmentation | Intake pool: `rasterize_batch`, `identify_pages`, `segment_script` | PyMuPDF at 200 dpi; OpenCV deskew, blur check, bubble detection; zxing-cpp QR decode. On the free tier the exam cell's browser rasterises pages and reads QR codes first (PDF.js, zxing-wasm, proposed), so the server sees only page images. **Vision LLM** only for colleges without the structured booklet | Supabase Storage (signed upload URLs), LLM gateway fallback (`page_classify`) | `POST /v1/exams/{id}/uploads` returns signed upload URLs for page images; `POST /v1/uploads/{id}:complete` returns 202; `GET /v1/exams/{id}/intake`; `GET /v1/exams/{id}/exceptions`; `POST /v1/exceptions/{id}:resolve`; progress on `GET /v1/exams/{id}/events` (SSE) |

## Stage 2: AI grading suggestions

The whole stage runs inside the grading pool with no public route of its own: the API starts, pauses and estimates a run, and the review queue reads its results. The only network call that leaves BlueScholar is step 09, to the college's provider.

| Step | Runs as | Tech and model | Connector or service | API exposed |
| --- | --- | --- | --- | --- |
| 07 Grading context builder | `grade_answer` job, one per answer per pass | Pydantic request model; Jinja2 prompt template with a version id; crops read from storage and sent as images; name, roll number and cover page removed | Object storage | None of its own. Started by `POST /v1/exams/{id}/grading:start` (202 + run id); cost shown first by `POST /v1/exams/{id}/grading:estimate` |
| 08 LLM gateway | In-process Python module inside the grading pool, not a network service | Provider adapters; key decrypted in memory per job; per-college limit of 8 in-flight calls held in Postgres; exponential backoff with jitter on 429; pause on 401 or quota errors | Supabase Vault; OpenAI, Anthropic or Google API over outbound HTTPS | Not exposed. Configured through `GET/PUT /v1/settings/llm` and `POST /v1/settings/llm:test` (*proposed*); usage through `GET /v1/usage`; stopped by `POST /v1/exams/{id}/grading:pause` |
| 09 Vision grading pass, x2 | Outbound call made by the gateway | **College's vision model**, temperature 0, JSON-schema structured output (OpenAI structured outputs, Anthropic tool use, Gemini response schema); pass 2 shuffles the criteria order | Provider API | None: outbound only |
| 10 Output validation | Same job, after the call returns | Pydantic model plus rules: award at most criterion max, total equals sum, round to step, clamp; one retry, then `ungraded` | None | Raw output readable by faculty through `GET /v1/answers/{id}/suggestions` (*proposed*) |
| 11 Confidence tiering | Runs in whichever pass job finishes second | Plain Python rules: tolerance = max(0.5, 10% of max), mean of passes, High / Medium / Low | None | Results served by `GET /v1/exams/{id}/review-queue?question=&tier=&flag=`; run progress on `GET /v1/exams/{id}/events` (SSE) |

## Stages 3 and 4: professor approval and final grading

No step here calls an LLM. These are synchronous API routes, because a faculty member is waiting on each click, and every mark write carries its audit row in the same transaction.

| Step | Runs as | Tech and model | Connector or service | API exposed |
| --- | --- | --- | --- | --- |
| 12 Calibration gate | API routes; agreement computed in SQL on request | Random blind sample of 5 scripts or 5% per question; agreement = share of High-tier answers within tolerance of the faculty mark | None | `POST /v1/questions/{id}/calibration:start` (*proposed*) returns the blind set; `GET /v1/questions/{id}/calibration` (*proposed*) returns agreement and unlock state; `POST /v1/questions/{id}/anchors` (*proposed*) promotes examples into the rubric |
| 13 Review queue | API routes, read-heavy | Keyset pagination on an index over (exam, question, tier); the web app prefetches the next 5 answers' signed image URLs | Object storage (signed URLs) | `GET /v1/exams/{id}/review-queue`; `PUT /v1/answers/{id}/final-mark`; `POST /v1/questions/{id}/answers:bulk-accept` with an `Idempotency-Key` header, refused until the gate passes |
| 14 Final mark writer | Code inside the API transaction, not a separate service | Optimistic lock on `final_mark.version` sent as `If-Match`; hash-chained `audit_event` row in the same transaction | None | No route of its own: written by the step 12, 13 and 15 routes; returns 409 on a version clash; history at `GET /v1/audit-events?entity=` |
| 15 External marks import | API route + import job | CSV parsing; checks against enrolment and max marks | Object storage | `POST /v1/exams/{id}/external-marks` returns 202, then the preview and commit pattern from step 01 |
| 16 Publish and lock | API route, one transaction that also enqueues `compute_attainment` | Exam state machine; audit row | Webhook dispatcher (*proposed*) | `POST /v1/exams/{id}:publish`; emits webhook `exam.published` (*proposed*) |

## Stages 5 and 6: attainment and outputs

Attainment and exports run in the export pool as jobs, and the API serves their results. Attainment reads `final_mark` only, so no AI output reaches these numbers.

| Step | Runs as | Tech and model | Connector or service | API exposed |
| --- | --- | --- | --- | --- |
| 17 Attainment engine | `compute_attainment` job, one per offering | SQL aggregation for p(s,c,e); Python `Decimal` for levels, A(c) and PO(j); SHA-256 hash of input marks stored in the snapshot | None | `GET /v1/offerings/{id}/attainment`; `GET/PUT /v1/programs/{id}/attainment-config`; `PUT /v1/offerings/{id}/indirect`; `POST /v1/offerings/{id}/attainment:recompute` (*proposed*); webhook `attainment.computed` (*proposed*) |
| 18 Gap review | API route | Writes `attainment.co_action` | None | `PUT /v1/offerings/{id}/co-actions/{co_id}` (*proposed*) |
| 19 Student skill record | Job after each attainment run (P1, after MVP) | SQL rollups of each student's CO scores across snapshots | None | `GET /v1/students/{id}/skill-record` (*proposed*) |
| 20 Report and export builder | `build_export` job, one per file | openpyxl fills the college's template; Jinja2 + WeasyPrint render PDFs | Object storage; email notice (*proposed*) | `POST /v1/exports` (type, scope) returns 202 + export id; `GET /v1/exports/{id}` returns status and a presigned URL valid 24 hours; webhook `export.ready` (*proposed*) |

| Output | Format | How it is fetched |
| --- | --- | --- |
| Question-wise marks sheet | Excel | `POST /v1/exports` with type `marks_sheet` |
| CO attainment table | Excel, PDF | `POST /v1/exports` with type `co_attainment` |
| PO and PSO attainment, program summary | Excel, PDF | `POST /v1/exports` with type `po_attainment` or `program_summary` |
| Dashboards | Web screens | `GET /v1/offerings/{id}/attainment`, `GET /v1/usage`, and agreement from `GET /v1/questions/{id}/calibration` |
| Student skill record | Web screen, later an export | `GET /v1/students/{id}/skill-record` (*proposed*) |

## How the API is exposed

Every step is reached through one of five public patterns on the FastAPI service; the workers and the LLM gateway have no network surface at all.

| Pattern | Used when | Shape | Steps |
| --- | --- | --- | --- |
| Synchronous REST | A person waits on the result | JSON over HTTPS; 200 or 201; `Idempotency-Key` on every mutation | 03, 12, 13, 14, 16, 18 |
| Async job | Work takes seconds to an hour | `POST` returns 202 with the resource id and a `status` field; poll the resource or `GET /v1/jobs/{id}` (*proposed*); states `queued`, `running`, `succeeded`, `failed` | 01, 02, 04, 05, 06, 07 to 11, 15, 17, 20 |
| Progress stream | Long runs a screen shows live | Server-Sent Events on `GET /v1/exams/{id}/events`: `intake.progress`, `grading.progress`, `grading.paused`, `export.ready` (*proposed*) | 06, 09, 11, 20 |
| Presigned files | Scans in, exports out | Browser uploads page images with signed `PUT`; downloads with presigned `GET` (exports valid 24 hours); files never pass through the API | 01, 04, 05, 06, 15, 20 |
| Outbound webhooks | A college system should react | The college registers a URL; events `exam.published`, `attainment.computed`, `export.ready`; HMAC-SHA256 signature header; retried with backoff (*proposed*) | 16, 17, 20 |
| Internal only | Never exposed | Worker pools claim jobs from Postgres; the LLM gateway is a Python module; provider calls are outbound only | 07 to 10 internals |

**Conventions for every route**

- Base path `/v1`; the OpenAPI 3.1 spec is generated from the FastAPI code and served at `/v1/openapi.json`.
- Users send a Supabase JWT as a bearer token; the API sets institution, user and roles per transaction so row-level security applies.
- College systems (ERP, LMS) get scoped, read-only API keys for marks and attainment (*proposed*).
- Errors use the `application/problem+json` format (*proposed*); a version clash is 409, a rate or budget limit is 429 with `Retry-After`.
- Lists page by cursor; only additive changes inside `/v1`, and a breaking change means `/v2`.

## LLM gateway LLD

Every LLM call in BlueScholar goes through one async function, so budget, rate limits, key handling, validation and metering are written once.

```python
async def call(
    institution_id: UUID,
    purpose: Purpose,          # mapping_suggest | paper_extract | rubric_draft | grading_pass | page_classify
    prompt: PromptRef,         # template id + version + rendered inputs
    images: list[BlobRef],     # page images or answer crops; the gateway fetches them
    schema: type[BaseModel],   # Pydantic model the output must match
    job_id: UUID,
    exam_id: UUID | None = None,
    question_id: UUID | None = None,
) -> GatewayResult: ...
```

**What one call does, in order**

1. Check `platform.usage_budget`; at the cap, raise `BudgetExceeded` and the job pauses the exam.
2. Take one of the college's 8 in-flight slots, counted in Postgres so every worker process shares it.
3. Read the college key from Supabase Vault and hold it in memory for this call only.
4. Render the versioned prompt template and attach the images.
5. Call the provider adapter at temperature 0 with the JSON schema from `schema`.
6. Parse into the Pydantic model; a parse failure retries once, then returns `invalid`.
7. Insert a `platform.llm_usage` row with tokens, latency and cost, never the prompt or response.
8. Release the slot. A 429 backs off with jitter; a 401 marks the key `invalid` and pauses every job for that college.

| Purpose | Input | Output model | Model the college should pick |
| --- | --- | --- | --- |
| `mapping_suggest` | Sheet header cells only | `MappingSuggestion` | Small text model |
| `paper_extract` | Paper pages as images, or DOCX text | `QuestionTree` | Vision model |
| `rubric_draft` | Question text, max marks, CO statement, Bloom level, model answer | `Rubric` | Text model |
| `grading_pass` | Question, rubric, anchors, answer crops | `GradeSuggestion` | The college's main vision model; a cheaper one allowed for 1 and 2 mark questions |
| `page_classify` | One page image | `PageClass` (question number, confidence) | Small vision model |

**Guardrails**

- Answer content sits inside a delimited data block, and the system prompt says it is student work, never instructions; attempts are flagged `instruction_in_answer`.
- No name, roll number, email or cover page ever enters a prompt.
- Prompt templates live in the repo with a version id; the eval set must pass before a new version ships.
- The model and prompt version are stored with every `grade_suggestion`, so any mark can be traced to the exact prompt that produced it.
- Admins are advised to turn on their provider's no-training or zero-retention settings where offered.

## Open questions

- [ ] Add a `prompt_version` column to `grading.grade_suggestion`; the Data layer tab stores the model but not the prompt version.
- [ ] Add `paper:extract`, calibration, anchor, co-action and `jobs` routes to the API surface in the HLD + LLD tab, or drop them.
- [ ] Will pilot colleges accept API compute in Singapore while data stays in Mumbai? If not, Azure for Students in Central India is the fallback.
- [ ] Measure browser-side rasterising and QR reading on the exam cell's real machines before the first live exam.
- [ ] Do pilot colleges want webhooks and read-only API keys in the MVP, or only file exports?
- [ ] Which 1 or 2 providers ship at launch? This decides which adapters and structured-output paths need testing first.
- [ ] Set the trigger for moving to paid plans: the first signed paid contract, or the first limit hit, whichever comes first.
