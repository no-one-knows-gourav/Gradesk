# Database

PostgreSQL 16 on Supabase (Mumbai). Spec: [`Data layer.md`](../Data%20layer.md).
52 tables across `core`, `academic`, `assessment`, `intake`, `grading`, `attainment`, `platform`.

## Migrations (`migrations/`, applied in order by `supabase db push` or CI)

| File | Contents |
| --- | --- |
| 0001_foundation | Extensions, DB roles, schemas, shared enums, `uuidv7()`, `app.tenant()/uid()/has_role()`, standard-column helper |
| 0002_core | institution, institution_domain, department, app_user, user_role, invitation, `user_directory` view |
| 0003_platform_base | blob, job, llm_credential, llm_price, usage_budget, idempotency_key |
| 0004_academic | program, outcome, course, course_outcome, matrix_version, co_po_map, term, offering, offering_faculty, student, enrolment, import_profile, import_job, `app.can_access_offering()` |
| 0005_assessment | exam, choice_group, question, question_co, rubric, rubric_anchor, cover_sheet |
| 0006_intake | upload_batch, script, page, answer, intake_exception |
| 0007_grading | grading_run, grade_suggestion, ai_verdict, final_mark, calibration_grade, external_mark |
| 0008_attainment | attainment_config, indirect_attainment, snapshot, co_result, po_result, co_action |
| 0009_platform_logs | llm_usage and audit_event (monthly partitions), export_file, audit hash chain |
| 0010_integrity_triggers | offering_id propagation, exam state machine + lock/publish checks, rubric/matrix/snapshot immutability, final-mark rules + audit, last-admin guard |
| 0011_rls_and_grants | Forced RLS + tenant policy on every table, offering scope, permission matrix as role policies, table/column grants |
| 0012_definer_functions | `core.resolve_caller`, `lookup_domain`, `accept_invitation`; job queue `claim_jobs` / `finish_job` / `heartbeat_job` / `reap_stale_jobs` |
| 0013_maintenance_and_storage | created_by FKs, an index on every FK, retention/purge/partition jobs, pg_cron (optional), storage bucket |

Rules for new migrations (enforced by `tests/01_rls_coverage.sql`):

- Every new table: `institution_id`, `unique (institution_id, id)`, composite FKs to parents,
  `select app.add_standard_columns(...)`, then enable + force RLS and add the `tenant` policy and grants.
- Destructive changes ship in two releases: stop writing the column, then drop it.
- Never edit an applied migration; add a new one.

## Roles

`bs_api`, `bs_worker`, `bs_reporting`, `bs_auditor` are NOLOGIN group roles created by 0001.
Create login users per environment with `scripts/create_login_roles.sql` and put their DSNs in
`DATABASE_URL_API` / `DATABASE_URL_WORKER`. The app never uses `service_role`.

## Tests

```bash
createdb bs_test
DATABASE_URL=postgres://postgres@localhost:5432/bs_test supabase/scripts/db_test.sh
```

Applies all migrations and `seed.sql` (two colleges), then runs `tests/*.sql`: RLS coverage,
role gates, the full exam lifecycle, audit hash chain, job claiming and cross-tenant isolation.
