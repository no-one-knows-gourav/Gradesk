# BlueScholar MVP: High-level and low-level design

Dec 12, 2026 · @Saigourav

## Overview

The MVP takes one college from its NBA setup to signed-off CO and PO attainment tables for a real exam cycle, with AI suggesting marks and faculty finalising every mark. It is a multi-tenant web app, built as a modular monolith with background workers and sized for a pilot of 1 to 3 colleges. Modules 1 to 8 below follow the MVP scope list.

**Pilot goals**

- Setup (program, outcomes, courses, CO-PO matrix, roster) done in one afternoon from the college's existing Excel files.
- Faculty grading time per script cut by at least half compared with their current paper workflow.
- High-confidence AI marks agree with faculty within tolerance on at least 90% of answers.
- Attainment tables the IQAC can drop into the NBA or NAAC file without retyping.

**Out of scope**

- LMS integration (roster comes from CSV or Excel).
- Free-form answer booklets (the pilot requires the structured booklet).
- Student logins, online exams, plagiarism checks.
- Indirect attainment surveys (a manual per-CO entry field covers the indirect component).
- NAAC criteria beyond the attainment tables.

**Assumptions**

- The college's exam cell scans scripts as PDFs at 200 dpi or higher.
- Each college brings its own key for a vision-capable LLM (BYOK), so BlueScholar never pays for inference.
- Answers are mostly handwritten English, with diagrams and equations.
- All BlueScholar data stays in an Indian cloud region.

## Architecture

&#91;embedded content: system architecture · web, API, stores, workers, external LLM\]

The browser only talks to the API, which owns every write and its audit entry. Slow work (splitting PDFs, grading, exports) runs as jobs in worker pools that share the API's code and database. Only grading and rubric jobs leave BlueScholar, carrying answer crops to the college's chosen provider.

## Exam lifecycle

One exam moves through ten steps, and every step after setup has a named owner.

1. **College admin** creates users and roles and saves the college's LLM key.
2. **IQAC or HoD** imports the NBA workbook: program, POs and PSOs, courses, COs, CO-PO matrix.
3. **Admin or exam cell** imports students and course enrolments from CSV or Excel.
4. **Faculty** build the question paper, tag each question to COs (and Bloom's level), and approve the AI-drafted rubrics. The exam is then locked.
5. **Exam cell** prints the structured booklets with one QR cover sheet per enrolled student.
6. **Exam cell** scans the written scripts and bulk-uploads the PDFs.
7. **System** splits scripts by student and by question; the exam cell clears any exceptions.
8. **System** grades every answer; **faculty** run calibration, work the review queue and finalise marks.
9. **HoD** publishes the exam, and the attainment engine recomputes CO and PO attainment.
10. **IQAC** downloads the marks sheet and attainment tables for the NBA or NAAC file.

## Tech stack

| Layer | Choice | Why |
| --- | --- | --- |
| Web app | Next.js, React, TypeScript | One codebase for all roles; fast review-queue screens |
| API and domain logic | Python, FastAPI, modular monolith | PDF, image, Excel and LLM tooling is strongest in Python; one deployable for a small team |
| Database | PostgreSQL 16, managed (Supabase or RDS) in Mumbai, ap-south-1 | Relational core, JSONB for rubrics, row-level security for tenants |
| Auth | Supabase Auth or a managed equivalent | Email OTP plus Google and Microsoft SSO without building auth |
| Object storage | S3-compatible bucket in ap-south-1 | Scans, page images, crops, exports; presigned URLs only |
| Job queue | Postgres `job` table with `SELECT ... FOR UPDATE SKIP LOCKED` | No extra infra at pilot volume; move to SQS later |
| Workers | Same Python codebase, separate pools: intake, grading, export | Grading scales on its own; heavy PDF work is isolated |
| PDF and vision | PyMuPDF, OpenCV, zxing-cpp | Rasterising, deskew, QR and bubble detection |
| Excel and PDF output | openpyxl, WeasyPrint | Fill college templates with their styling; HTML to PDF reports |
| LLM access | One gateway module with adapters for OpenAI, Anthropic and Google | BYOK per college, structured outputs, metering |
| Secrets | Cloud KMS envelope encryption | BYOK keys never stored in plaintext |
| Observability | Sentry, structured logs, job dashboard | Debugging during exam season |

## Data model

Every table carries `institution_id` for tenant isolation. The core chain is program, course offering, exam, question, answer, final mark, with outcomes attached at the CO level and the CO-PO matrix versioned.

&#91;embedded content: core entities · indented boxes are children of the box above\]

A course is taught as an offering, an exam's scripts split into answers, and question\_co ties each question back to a CO. Attainment reads final\_mark only, so raw AI output can never leak into accreditation numbers.

| Table | Key columns | Notes |
| --- | --- | --- |
| `institution` | id, name, settings JSONB | Tenant |
| `app_user` | id, institution\_id, email, name, roles\[\] | Roles per institution |
| `program` | id, code, name, department, nba\_tier |  |
| `outcome` | id, program\_id, kind (PO, PSO), code, statement |  |
| `course` | id, program\_id, code, name, semester |  |
| `course_outcome` | id, course\_id, code, statement, bloom\_level | The COs |
| `matrix_version`, `co_po_map` | version id; (co\_id, outcome\_id, strength 1 to 3) | Versioned matrix |
| `offering` | id, course\_id, academic\_year, section, matrix\_version\_id | A course as taught in one term |
| `offering_faculty` | offering\_id, user\_id | Scopes faculty access |
| `student`, `enrolment` | roll\_no, name, batch; (student\_id, offering\_id) | Unique on (institution, roll\_no) |
| `exam` | id, offering\_id, name, kind (internal, external), max\_marks, weight, state |  |
| `question`, `choice_group` | parent\_id, label, max\_marks, bloom\_level, sort\_order; pick\_n | Question tree |
| `question_co` | question\_id, co\_id, weight |  |
| `rubric` | question\_id, version, body JSONB, status, approved\_by | Immutable once approved |
| `upload_batch`, `script`, `page` | file\_key, status; exam\_id, student\_id, state; page\_no, image\_key, qr\_payload, bubbles | Intake |
| `answer` | script\_id, question\_id, page\_ids\[\], crop\_keys\[\], state | One per student per leaf question |
| `grade_suggestion` | answer\_id, pass\_no, model, total, criteria JSONB, reasoning, transcript, flags\[\], self\_confidence (tier lives on the combined verdict) | Raw AI output, never edited |
| `final_mark` | answer\_id, marks, criteria JSONB, source (accepted\_ai, overridden, manual, imported), finalised\_by, version | The only marks that count |
| `attainment_config`, `attainment_snapshot` | scope (program or offering); config, matrix\_version\_id, inputs\_hash, results JSONB | Reproducible results |
| `audit_event`, `llm_usage`, `job`, `import_profile`, `export_file` | See modules 7 and 8 and the jobs table | Platform tables |

Full table definitions, keys, permissions and security rules: Data layer

## Module 1: Accreditation setup

Setup is import-first: upload the college's existing NBA workbook, map it once, preview, commit. Manual editing exists for fixes, not as the main path.

**What gets created**: a program with its POs and PSOs, courses with their COs, and the CO-PO matrix (strength 1, 2 or 3 per cell). Standard PO statements are pre-seeded for the college's NBA tier and stay editable.

**Import pipeline**

1. Upload an `.xlsx`, or download BlueScholar's canonical template and fill it.
2. Sheet detection scores each sheet on header patterns: `PO1`, `PSO1`, CO codes such as `CO1` or `C301.1`, and cells holding blank, `-`, 1, 2 or 3.
3. A mapping wizard asks the user to confirm which sheet and columns hold POs, COs, statements and the matrix. The LLM may suggest a mapping from headers only; no cell data is sent.
4. The confirmed mapping is saved as an `import_profile`, so next semester's file imports in one click.
5. Validation flags duplicate codes, COs without statements, matrix values outside the allowed set, COs mapped to no PO, and POs with no CO.
6. A preview lists creates, updates and errors. Commit runs in one transaction, upserting on (program, code).

**Matrix versioning**: a course offering pins the matrix version that was current when its first exam was locked. A later edit creates a new version and flags affected offerings for recompute, so published attainment never changes silently.

## Module 2: Roster import

Students and enrolments come from a CSV or Excel upload, the default path for colleges without a clean LMS.

- Two accepted shapes: one row per enrolment (roll number, name, course code, section), or one row per student with a column per course.
- Column mapping with saved profiles, as in module 1.
- Roll numbers are checked against a per-college pattern. Duplicates and unknown course codes block the commit.
- Students upsert on (institution, roll number). Enrolment changes show as a diff (added, removed, moved section) before commit.
- Students have no login in the MVP. Stored personal data is limited to roll number, name, program, batch, section and an optional email.

## Module 3: Exam setup

An exam is a tree of questions where every leaf has marks, at least one CO tag and an approved rubric. The exam cannot be locked for grading until all three are in place.

**Paper structure**

- Questions nest to any depth (Q2, 2a, 2a(i)). Only leaves carry marks and get graded.
- Choice groups model "answer any N of M" (`choice_group` with member questions and `pick_n`). The max-marks check counts only N members.
- Optional: upload the question paper (DOCX or PDF) and let the LLM draft the tree for faculty to correct.

**Outcome tags**

- Each leaf gets one or more COs. With several, marks split by weights that sum to 1 (equal by default). For the pilot, recommend one primary CO per leaf.
- Bloom's level (L1 to L6) is an optional field, shown only when the college turns it on.

**Rubric**, stored as versioned JSON per leaf:

```json
{
  "model_answer": "...",
  "criteria": [
    {"id": "c1", "description": "States Bernoulli's equation", "marks": 1, "partial": "0.5 if a term is missing"},
    {"id": "c2", "description": "Applies it to the given pipe", "marks": 2, "partial": "1 for correct setup only"}
  ],
  "deductions": [{"description": "Missing or wrong units", "marks": -0.5}],
  "step": 0.5,
  "anchors": []
}
```

- **AI drafting**: input is the question text, marks, CO statement, Bloom's level and any model answer the faculty member pastes. Output is criteria whose marks sum to the question's max; a validator rejects drafts that don't.
- Faculty edit and approve. Approved versions are immutable. A new version after grading has started marks the affected answers for regrade.
- `anchors` hold faculty-graded example answers from calibration (module 5), used as few-shot examples in grading.

**Externally graded exams**: for exams marked outside BlueScholar (for example, university end-semester exams at affiliated colleges), faculty upload question-wise or total marks by CSV. Total-only marks count toward all of the course's COs. Without this, attainment covers internal exams only.

**Booklets and cover sheets**: locking the exam generates a print-ready PDF.

- One cover per enrolled student: QR with exam id, student id and a short HMAC signature, plus the printed roll number and name.
- Inner pages: a corner QR (exam id, page number) and a row of question bubbles the student shades for the question on that page.

**Exam states**: `draft`, `rubric_review`, `locked`, `intake`, `grading`, `review`, `finalised`, `published`. Moving backwards from `locked` needs the HoD and is audited.

## Module 4: Script intake

Uploaded PDFs become one script per student and one answer per leaf question in five steps. Anything the machine cannot resolve goes to an exceptions queue instead of being guessed.

1. **Upload**: the exam cell drops in one PDF per bundle or a zip of per-student PDFs. Files go straight to object storage through presigned multipart URLs, since bundles can pass 300 MB.
2. **Rasterise**: PyMuPDF renders each page at 200 dpi, then deskews it and checks blur and contrast. Pages below the quality bar are flagged for rescan.
3. **Identify**: QR decoding finds cover pages (student id) and inner pages (page number). Pages from another exam, or covers with a bad signature, are rejected.
4. **Assemble**: pages between two covers form one script. Checks cover duplicate students, page gaps, and enrolled students with no script (faculty mark them absent, or the exam cell finds the missing scan).
5. **Segment**: bubble detection assigns each page to questions. A page with no shaded bubble continues the previous question. A page with two bubbles attaches to both answers, and the grader is told which question to grade. Crops are cut per answer.

**Exceptions queue** (exam cell role): unreadable QR, unknown or duplicate student, ambiguous bubbles, quality flags. The screen shows page thumbnails and lets the operator drag a page onto a student or question. Resolving an exception re-runs only the affected script.

**Fallback for colleges that keep their own booklets**: a vision LLM reads the question number written at the top of each page, and any page classified below 0.9 confidence goes to exceptions. Expect a much larger queue, which is why the pilot requires the structured booklet.

&#91;embedded content: script and answer states · intake through publish\]

Scripts move left to right; any failed check parks the script with the exam cell, and resolving it re-runs that script only. Each answer then forks on its confidence tier, but every path ends with a faculty member finalising the mark.

## Module 5: AI grading copilot

Every answer gets suggested marks, a criterion-by-criterion breakdown, a short reasoning and a confidence tier. Nothing becomes a mark until a faculty member accepts or overrides it.

**Grading call**

- Input: question text, max marks, the approved rubric, its anchors, and the answer's page crops as images. Student name, roll number and the cover page are never sent.
- One structured-output call per answer per pass:

```json
{
  "transcript": "...",
  "criteria": [{"id": "c1", "awarded": 1, "evidence": "writes P + 0.5 rho v^2 + rho g h = const"}],
  "deductions": [],
  "total": 2.5,
  "reasoning": "Correct equation, setup right, arithmetic slip in final step.",
  "flags": [],
  "self_confidence": 0.8
}
```

- Post-validation: each award is at most its criterion max, the total equals the sum, values round to the rubric step and clamp to the question's range. Invalid output retries once, then lands in the queue as `ungraded`.
- Flags: `illegible`, `blank`, `wrong_question`, `diagram_heavy`, `instruction_in_answer`. The last catches text that tries to steer the grader; answer text is always treated as data, never as instructions.

**Dual pass and confidence tiers**

Two independent passes run per answer, the second with the criteria order shuffled. Tolerance is the larger of 0.5 marks and 10% of the question's max. The suggested mark is the mean of both passes, rounded to the step.

| Tier | Rule | Default action |
| --- | --- | --- |
| High | Passes within tolerance, no flags, self\_confidence at least 0.7 | Eligible for bulk accept |
| Medium | Passes within 2x tolerance, or one non-blocking flag | Reviewed one by one |
| Low | Larger gap, a blocking flag, or failed validation | Faculty grade it themselves |

Colleges can switch the second pass off for 1 and 2 mark questions to save cost.

**Calibration gate**

1. Faculty grade a calibration set blind: 5 scripts or 5% of scripts per question, whichever is larger.
2. The system reports AI agreement per question and offers the instructive disagreements as rubric anchors.
3. Bulk accept unlocks for a question only when High-tier agreement on the calibration set reaches 90%. Below that, the High rule tightens automatically.

**Review queue**

- The default view is question-wise (every student's Q3 in a row), matching how faculty mark by hand. A script-wise view is also available.
- Layout: answer images on the left; rubric, AI breakdown, reasoning and transcript on the right. Keyboard shortcuts cover accept, edit criterion marks, next and flag.
- Filters by tier and flag. "Accept all High" writes final marks for one question in a single transaction, each recorded as `accepted_ai`, and first asks the faculty member to confirm a random sample of 5.
- Overrides record criterion-level marks and an optional reason. Large overrides become anchor candidates.
- A `version` column on `final_mark` gives optimistic locking, so two reviewers can't overwrite each other silently.
- Publishing locks marks. Later changes need a reason, are audited and trigger an attainment recompute.

**Throughput and failures**

- A per-college concurrency cap (default 8 parallel calls) keeps within the college key's rate limits; 429 responses back off exponentially.
- A 401 or quota error pauses the exam's grading jobs and alerts the admin. Jobs resume where they stopped.

## Module 6: Attainment engine

The engine turns finalised question-wise marks into a CO level per exam, combines exams and the indirect input into final CO attainment, then maps that through the CO-PO matrix to PO attainment. Every result is reproducible from a stored snapshot.

**Configuration** (per program, overridable per course; defaults are placeholders each college replaces with its own method)

| Setting | Default | Notes |
| --- | --- | --- |
| Method | `threshold` | `threshold`: share of students reaching the target. `average`: mean percentage mapped to levels |
| Target T | 60% of CO max marks |  |
| Level 3, 2, 1 cut-offs | 70%, 60%, 50% of students reach T | Below the Level 1 cut-off scores 0 |
| Exam weights | Internal exams equal; internal 40%, external 60% | Per course |
| Direct and indirect weight | 80% and 20% | Indirect entered per CO on a 0 to 3 scale |
| Absent students | Excluded | Option to count as zero |

**Per student, CO and exam**: Q is the set of leaf questions tagged to CO c that student s attempted in exam e, m is marks awarded, M is max marks and w is the CO weight on the question.

```latex
p_{s,c,e} = \frac{\sum_{q \in Q} w_{q,c}\, m_{s,q}}{\sum_{q \in Q} w_{q,c}\, M_q}
```

**Level per exam** (threshold method): S is the set of students who attempted at least one question tagged c. The share f maps to a level L through the cut-offs.

```latex
f_{c,e} = \frac{\left|\{ s \in S_{c,e} : p_{s,c,e} \ge T \}\right|}{|S_{c,e}|}
```

**Final CO attainment**: alpha is the exam weight, beta the direct weight, I the indirect value.

```latex
A_c = \beta \cdot \frac{\sum_e \alpha_e L_{c,e}}{\sum_e \alpha_e} + (1 - \beta)\, I_c
```

**PO attainment** for a course: mu is the matrix strength (1 to 3), summed over COs mapped to PO j. Program-level PO attainment is the mean across courses that map to j.

```latex
PO_j = \frac{\sum_c \mu_{c,j} A_c}{\sum_c \mu_{c,j}}
```

**Rules and edge cases**

- Unattempted choice-group questions leave both numerator and denominator.
- External exams with total marks only use total over max as p for every CO of the course.
- Results keep full precision and display at 2 decimals.
- Each run writes an `attainment_snapshot` with the config, matrix version, a hash of the input marks and every intermediate table. Runs are triggered by publish, post-publish mark edits, config changes and matrix version changes.
- COs below target get a free-text "action taken" field that flows into the export, since NBA asks for it.

**Acceptance test**: re-run a course from the pilot college's previous year using their own Excel. The engine must match their numbers to 2 decimals before the pilot starts.

## Module 7: Exports

All exports run as background jobs that write to object storage and return a link valid for 24 hours. Every download is logged.

| Export | Format | Contents |
| --- | --- | --- |
| Question-wise marks sheet | Excel | Students by leaf question, totals, CO-wise totals; default layout or the college's own template |
| CO attainment table | Excel, PDF | Per CO: target, share of students reaching it, level per exam, direct, indirect, final, action taken |
| PO and PSO attainment | Excel, PDF | CO-PO matrix with strengths, final CO values, computed PO and PSO values |
| Program summary | Excel, PDF | PO and PSO attainment across all courses in the pilot |

**College formats**: the college uploads its blank marks sheet once and maps header text or named ranges to fields. The mapping is saved, and openpyxl fills the template while keeping its formatting. PDFs render from HTML templates through WeasyPrint, with the institution header, academic year, course faculty and signature lines.

## Module 8: Basics

**Roles and permissions**, enforced twice: permission checks on every API route, and Postgres row-level security on `institution_id` (plus offering assignment for faculty).

| Role | Can do |
| --- | --- |
| College admin | Users and roles, LLM key, budgets, retention settings, all reports |
| Program coordinator (HoD or IQAC) | Programs, outcomes, matrix, attainment config, publishing exams, all exports for the program |
| Faculty | Exams, rubrics, review and finalisation for their assigned offerings; exports for their courses |
| Exam cell | Roster import, booklet printing, script upload, intake exceptions; no access to marks |

**BYOK at college level**

- The admin picks a provider and model and pastes the key; a test call validates it.
- Keys are stored with envelope encryption (a KMS data key per institution). The UI only ever shows the last 4 characters.
- Workers decrypt the key in memory per job; it never reaches the browser or the logs.
- Before grading starts, the exam shows an estimate: answers x passes x expected tokens x the price per million tokens the admin entered. A monthly budget cap pauses jobs when reached.

**Audit log of mark changes**

- Append-only `audit_event` table: actor, role, action, entity, before and after JSON, reason, IP, timestamp. The app's database role can only INSERT into it.
- Covers every mark change (AI suggestion accepted, override, post-publish edit), rubric approval, exam lock and publish, matrix and config edits, key changes and exports.
- Each row stores a hash of the previous row, so tampering shows. The log filters by exam, student or user.

**Usage and cost per exam**

- Every LLM call writes an `llm_usage` row: institution, exam, question, job type (rubric draft, paper extraction, grading pass 1 or 2), model, input and output tokens, latency, computed cost.
- Rollups per exam, course and month appear on the admin dashboard and on each exam's summary page.

## API surface

REST with JSON, versioned under `/v1`. Mutations accept an `Idempotency-Key` header so uploads and bulk accepts can be retried safely.

| Area | Endpoints |
| --- | --- |
| Accreditation | `POST /imports/accreditation`, `GET /imports/{id}/preview`, `POST /imports/{id}/commit`, `GET/PATCH /programs/{id}/outcomes`, `GET/PUT /courses/{id}/cos`, `GET /programs/{id}/matrix?version=` |
| Roster | `POST /imports/roster` (same preview and commit), `GET /offerings/{id}/students` |
| Exams | `POST /offerings/{id}/exams`, `PUT /exams/{id}/paper`, `POST /questions/{id}/rubric:draft`, `POST /rubrics/{id}:approve`, `POST /exams/{id}:lock`, `GET /exams/{id}/booklets.pdf`, `POST /exams/{id}/external-marks` |
| Intake | `POST /exams/{id}/uploads` (returns presigned URLs), `POST /uploads/{id}:complete`, `GET /exams/{id}/intake`, `GET /exams/{id}/exceptions`, `POST /exceptions/{id}:resolve` |
| Grading | `POST /exams/{id}/grading:estimate`, `POST /exams/{id}/grading:start`, `POST /exams/{id}/grading:pause`, `GET /exams/{id}/review-queue?question=&tier=&flag=`, `PUT /answers/{id}/final-mark`, `POST /questions/{id}/answers:bulk-accept`, `POST /exams/{id}:publish` |
| Attainment | `GET/PUT /programs/{id}/attainment-config`, `GET /offerings/{id}/attainment`, `PUT /offerings/{id}/indirect` |
| Exports | `POST /exports` (type, scope), `GET /exports/{id}` |
| Admin | `GET/PUT /settings/llm`, `GET /audit-events`, `GET /usage`, `/users` CRUD |

## Background jobs

Each job carries `(type, entity_id, attempt)` as its idempotency key, and a worker writes its result and the state transition in one transaction.

| Job | Trigger | Unit of work | Retries |
| --- | --- | --- | --- |
| `rasterize_batch` | Upload complete | One PDF | 3 |
| `identify_pages` | Rasterise done | One page | 3 |
| `segment_script` | All pages of a script identified | One script | 3, then exception |
| `grade_answer` | Grading started | One answer, one pass | 5, with backoff |
| `draft_rubric`, `extract_paper` | User action | One question or paper | 2 |
| `compute_attainment` | Publish, edit, config change | One offering | 3 |
| `build_export` | User action | One file | 3 |

## Non-functional targets

| Concern | Pilot target |
| --- | --- |
| Volume per college per exam cycle | About 5 courses x 120 students: 600 scripts, 10,000 pages, 3,600 answers |
| Intake | 600 scripts processed within 1 hour of upload |
| Grading | One 120-student course (about 720 answers, 2 passes) graded within 1 hour at 8 parallel calls |
| Review queue | Next answer shown in under 300 ms, with images prefetched |
| Availability | 99.5% during exam windows; daily backups with point-in-time recovery |
| Data residency | Database, storage and workers in ap-south-1; LLM calls go to the provider the college chose |

## Security and privacy

- Under the DPDP Act, 2023, the college is the data fiduciary and BlueScholar the data processor. Each pilot college signs a data processing agreement.
- TLS everywhere, encryption at rest, short-lived presigned URLs for every image.
- Tenant isolation through `institution_id` and row-level security, covered by automated cross-tenant access tests.
- LLM calls carry only answer crops and question context, never names or roll numbers. Admins are advised to use provider settings that keep API data out of training.
- Scans and crops are deleted a configurable period after publish (default 12 months). Marks, attainment and audit records are kept.

## Build plan

Ten weeks for 2 to 3 engineers. Intake and grading get tested on real past scripts before any live pilot exam.

1. **Weeks 1 to 2, foundations**: tenancy, auth and roles, schema, audit log, modules 1 and 2 tested on a pilot college's real workbook.
2. **Weeks 3 to 4, exam setup**: paper builder, CO tagging, rubric drafting, booklet and cover sheet PDFs.
3. **Weeks 4 to 6, intake**: upload, rasterise, QR and bubble detection, exceptions screen. Exit test: 50 mock scripts with under 5% of pages in exceptions.
4. **Weeks 6 to 8, grading**: LLM gateway, BYOK, dual pass, tiers, calibration, review queue, usage tracking. Exit test: past scripts from one course reach 90% High-tier agreement.
5. **Weeks 8 to 9, attainment and exports**: engine with golden-file tests against the college's Excel, then all exports.
6. **Week 10, dry run**: one full exam cycle end to end with a friendly faculty member, then fixes.

## Risks

| Risk | Impact | Mitigation |
| --- | --- | --- |
| Handwriting, diagrams and equations read poorly | Low AI agreement; faculty lose trust | Measure on past scripts first; calibration anchors; Low tier forces manual grading |
| College won't print custom booklets | Splitting fails | Generic booklet with a roll-number OMR grid; LLM page classification; bigger exceptions queue |
| College's attainment method differs from defaults | IQAC rejects the tables | Configurable method and cut-offs; golden-file test per college |
| College key hits rate limits or quota mid-exam | Grading stalls | Pre-run estimate, budget cap, pause and resume |
| Poor scan quality | Wrong splits, illegible flags | DPI and blur check at upload; rescan list per script |
| Faculty rubber-stamp AI marks | Wrong marks published | Calibration gate, sample confirmation before bulk accept, full audit trail |
| Universities worry about student data | Pilot blocked | No personal data to the LLM, Indian region, DPA, retention controls |

## Open questions

- [ ] Does the pilot cover internal exams only, or end-semester exams too (autonomous colleges)?
- [ ] Which 1 or 2 LLM providers ship at launch?
- [ ] Mark rounding rule (0.5 steps or whole marks), and is a second-examiner moderation step needed?
- [ ] Who scans scripts at pilot colleges, and on what scanners?
- [ ] How long must each university retain scanned scripts?
- [ ] Should program-level PO attainment include any source beyond course attainment in the MVP?
