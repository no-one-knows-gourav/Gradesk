-- =============================================================================
-- 0007 Schema grading. AI output and human decisions live in separate tables:
-- grade_suggestion (raw, insert-only) -> ai_verdict (combined, reviewed) ->
-- final_mark (the only table attainment reads; never written by workers).
-- =============================================================================

create type grading.run_kind   as enum ('full','regrade','calibration');
create type grading.run_status as enum ('queued','running','paused','done','failed');

-- grading.grading_run ----------------------------------------------------------------
create table grading.grading_run (
  id                 uuid primary key default app.uuidv7(),
  institution_id     uuid not null references core.institution (id) on delete restrict,
  offering_id        uuid not null,
  exam_id            uuid not null,
  question_id        uuid,                         -- null = whole exam
  kind               grading.run_kind not null default 'full',
  credential_id      uuid not null,
  model              text not null,
  dual_pass          boolean not null default true,
  estimated_cost_inr numeric(12,4) check (estimated_cost_inr >= 0),
  status             grading.run_status not null default 'queued',
  pause_reason       text check (pause_reason in ('budget_cap','invalid_key','rate_limited','manual')),
  started_by         uuid,
  started_at         timestamptz,
  finished_at        timestamptz,
  unique (institution_id, id),
  unique (institution_id, offering_id, id),
  foreign key (institution_id, offering_id, exam_id)
    references assessment.exam (institution_id, offering_id, id) on delete restrict,
  foreign key (institution_id, offering_id, question_id)
    references assessment.question (institution_id, offering_id, id) on delete restrict,
  foreign key (institution_id, credential_id) references platform.llm_credential (institution_id, id) on delete restrict,
  foreign key (institution_id, started_by)    references core.app_user (institution_id, id) on delete restrict,
  constraint run_pause_ck check ((status = 'paused') = (pause_reason is not null))
);
select app.add_standard_columns('grading.grading_run', true, false);
create index grading_run_exam_status_idx on grading.grading_run (exam_id, status);

-- grading.grade_suggestion (insert-only) -----------------------------------------------------
create table grading.grade_suggestion (
  id              uuid primary key default app.uuidv7(),
  institution_id  uuid not null references core.institution (id) on delete restrict,
  offering_id     uuid not null,
  answer_id       uuid not null,
  grading_run_id  uuid not null,
  rubric_id       uuid not null,
  pass_no         smallint not null check (pass_no in (1, 2)),
  total           numeric(6,2) not null check (total >= 0),
  criteria        jsonb not null check (jsonb_typeof(criteria) = 'array'),
  transcript      text,
  reasoning       text,
  flags           text[] not null default '{}'
                  check (flags <@ array['illegible','blank','wrong_question','diagram_heavy','instruction_in_answer']),
  self_confidence numeric(3,2) check (self_confidence between 0 and 1),
  model           text not null,           -- model id actually used
  prompt_version  text not null,           -- template id@version (open question in AI workflow doc: resolved here)
  llm_usage_id    uuid,                    -- partitioned table; not FK-enforceable
  unique (answer_id, grading_run_id, pass_no),
  unique (institution_id, id),
  foreign key (institution_id, offering_id, answer_id)
    references intake.answer (institution_id, offering_id, id) on delete restrict,
  foreign key (institution_id, offering_id, grading_run_id)
    references grading.grading_run (institution_id, offering_id, id) on delete restrict,
  foreign key (institution_id, offering_id, rubric_id)
    references assessment.rubric (institution_id, offering_id, id) on delete restrict
);
select app.add_standard_columns('grading.grade_suggestion', mutable => false);

-- grading.ai_verdict ---------------------------------------------------------------------------
create table grading.ai_verdict (
  id                 uuid primary key default app.uuidv7(),
  institution_id     uuid not null references core.institution (id) on delete restrict,
  offering_id        uuid not null,
  answer_id          uuid not null,
  grading_run_id     uuid not null,
  suggested_total    numeric(6,2),          -- null when ungraded (validation failed twice)
  suggested_criteria jsonb,
  tier               app.confidence_tier not null,
  pass_gap           numeric(6,2) check (pass_gap >= 0),
  flags              text[] not null default '{}',
  is_current         boolean not null default true,
  unique (institution_id, id),
  foreign key (institution_id, offering_id, answer_id)
    references intake.answer (institution_id, offering_id, id) on delete restrict,
  foreign key (institution_id, offering_id, grading_run_id)
    references grading.grading_run (institution_id, offering_id, id) on delete restrict,
  constraint verdict_ungraded_ck check (suggested_total is not null or tier = 'low')
);
select app.add_standard_columns('grading.ai_verdict', true, false);
create unique index ai_verdict_one_current on grading.ai_verdict (answer_id) where is_current;
-- Review queue: filter by tier within a run, keyset on id.
create index ai_verdict_queue_idx on grading.ai_verdict (grading_run_id, tier, answer_id) where is_current;

-- grading.final_mark (the only marks that count) -------------------------------------------------
create table grading.final_mark (
  id             uuid primary key default app.uuidv7(),
  institution_id uuid not null references core.institution (id) on delete restrict,
  offering_id    uuid not null,
  answer_id      uuid not null unique,
  marks          numeric(6,2) not null check (marks >= 0),   -- <= question max (trigger)
  criteria       jsonb,
  source         app.mark_source not null,
  ai_verdict_id  uuid,
  reason         text,
  finalised_by   uuid not null,
  finalised_at   timestamptz not null default now(),
  unique (institution_id, id),
  foreign key (institution_id, offering_id, answer_id)
    references intake.answer (institution_id, offering_id, id) on delete restrict,
  foreign key (institution_id, ai_verdict_id) references grading.ai_verdict (institution_id, id) on delete restrict,
  foreign key (institution_id, finalised_by)  references core.app_user (institution_id, id) on delete restrict,
  constraint final_mark_ai_ck check (source not in ('accepted_ai','overridden') or ai_verdict_id is not null)
);
select app.add_standard_columns('grading.final_mark', true, false);
-- row_version (added by add_standard_columns) is the optimistic lock sent as If-Match.

-- grading.calibration_grade -----------------------------------------------------------------------
create table grading.calibration_grade (
  id               uuid primary key default app.uuidv7(),
  institution_id   uuid not null references core.institution (id) on delete restrict,
  offering_id      uuid not null,
  question_id      uuid not null,
  answer_id        uuid not null,
  faculty_marks    numeric(6,2) not null check (faculty_marks >= 0),
  ai_verdict_id    uuid,
  within_tolerance boolean,                -- computed on insert (trigger, 0010)
  graded_by        uuid not null,
  unique (question_id, answer_id),
  unique (institution_id, id),
  foreign key (institution_id, offering_id, question_id)
    references assessment.question (institution_id, offering_id, id) on delete restrict,
  foreign key (institution_id, offering_id, answer_id)
    references intake.answer (institution_id, offering_id, id) on delete restrict,
  foreign key (institution_id, ai_verdict_id) references grading.ai_verdict (institution_id, id) on delete restrict,
  foreign key (institution_id, graded_by)     references core.app_user (institution_id, id) on delete restrict
);
select app.add_standard_columns('grading.calibration_grade', true, false);

-- grading.external_mark ---------------------------------------------------------------------------
create table grading.external_mark (
  id             uuid primary key default app.uuidv7(),
  institution_id uuid not null references core.institution (id) on delete restrict,
  offering_id    uuid not null,
  exam_id        uuid not null,
  student_id     uuid not null,
  question_id    uuid,                     -- null = total only
  marks          numeric(6,2) not null check (marks >= 0),
  import_job_id  uuid,
  unique nulls not distinct (exam_id, student_id, question_id),
  unique (institution_id, id),
  foreign key (institution_id, offering_id, exam_id)
    references assessment.exam (institution_id, offering_id, id) on delete restrict,
  foreign key (institution_id, student_id)    references academic.student (institution_id, id) on delete restrict,
  foreign key (institution_id, offering_id, question_id)
    references assessment.question (institution_id, offering_id, id) on delete restrict,
  foreign key (institution_id, import_job_id) references academic.import_job (institution_id, id) on delete restrict
);
select app.add_standard_columns('grading.external_mark', true, false);
