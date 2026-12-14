-- =============================================================================
-- 0006 Schema intake: uploads -> scripts -> pages -> answers, plus the
-- exceptions queue. Workers write almost everything here.
-- =============================================================================

create type intake.batch_status     as enum ('uploading','received','rasterising','done','failed');
create type intake.page_kind        as enum ('cover','answer','unknown');
create type intake.page_state       as enum ('rasterised','identified','segmented','needs_attention');
create type intake.exception_reason as enum ('unreadable_qr','unknown_student','duplicate_student',
                                            'ambiguous_bubbles','low_quality','page_gap','wrong_exam');
create type intake.exception_status as enum ('open','resolved','dismissed');

-- intake.upload_batch -------------------------------------------------------------
create table intake.upload_batch (
  id                uuid primary key default app.uuidv7(),
  institution_id    uuid not null references core.institution (id) on delete restrict,
  offering_id       uuid not null,
  exam_id           uuid not null,
  blob_id           uuid not null,
  original_filename text,
  page_count        integer check (page_count >= 0),
  status            intake.batch_status not null default 'uploading',
  uploaded_by       uuid,
  unique (exam_id, blob_id),
  unique (institution_id, id),
  unique (institution_id, offering_id, id),
  foreign key (institution_id, offering_id, exam_id)
    references assessment.exam (institution_id, offering_id, id) on delete restrict,
  foreign key (institution_id, blob_id)     references platform.blob (institution_id, id) on delete restrict,
  foreign key (institution_id, uploaded_by) references core.app_user (institution_id, id) on delete restrict
);
select app.add_standard_columns('intake.upload_batch', true, false);

-- intake.script ----------------------------------------------------------------------
create table intake.script (
  id              uuid primary key default app.uuidv7(),
  institution_id  uuid not null references core.institution (id) on delete restrict,
  offering_id     uuid not null,
  exam_id         uuid not null,
  student_id      uuid,
  upload_batch_id uuid,
  state           app.script_state not null default 'assembling',
  page_count      smallint check (page_count >= 0),
  is_absent       boolean not null default false,
  unique (institution_id, id),
  unique (institution_id, offering_id, id),
  foreign key (institution_id, offering_id, exam_id)
    references assessment.exam (institution_id, offering_id, id) on delete restrict,
  foreign key (institution_id, student_id)      references academic.student (institution_id, id) on delete restrict,
  foreign key (institution_id, upload_batch_id) references intake.upload_batch (institution_id, id) on delete restrict,
  constraint script_absent_ck check (not is_absent or state = 'absent')
);
select app.add_standard_columns('intake.script', true, false);
create unique index script_exam_student_uq on intake.script (exam_id, student_id) where student_id is not null;

-- intake.page -------------------------------------------------------------------------
create table intake.page (
  id              uuid primary key default app.uuidv7(),
  institution_id  uuid not null references core.institution (id) on delete restrict,
  offering_id     uuid not null,
  upload_batch_id uuid not null,
  script_id       uuid,
  batch_page_no   integer not null check (batch_page_no >= 1),
  script_page_no  smallint check (script_page_no >= 1),
  image_blob_id   uuid,
  kind            intake.page_kind not null default 'unknown',
  qr_payload      text,
  bubbles         text[] not null default '{}',
  quality         jsonb,
  state           intake.page_state not null default 'rasterised',
  unique (upload_batch_id, batch_page_no),
  unique (institution_id, id),
  foreign key (institution_id, offering_id, upload_batch_id)
    references intake.upload_batch (institution_id, offering_id, id) on delete cascade,
  foreign key (institution_id, offering_id, script_id)
    references intake.script (institution_id, offering_id, id) on delete set null (script_id),
  foreign key (institution_id, image_blob_id) references platform.blob (institution_id, id) on delete restrict
);
select app.add_standard_columns('intake.page', true, false);
create index page_script_idx on intake.page (script_id, script_page_no);

-- intake.answer ---------------------------------------------------------------------------
-- Carries no student fields; the link to a student goes through script.
create table intake.answer (
  id             uuid primary key default app.uuidv7(),
  institution_id uuid not null references core.institution (id) on delete restrict,
  offering_id    uuid not null,
  script_id      uuid not null,
  question_id    uuid not null,         -- must be a leaf (trigger, 0010)
  page_ids       uuid[] not null default '{}',
  crop_blob_ids  uuid[] not null default '{}',
  state          app.answer_state not null default 'pending',
  attempted      boolean not null default true,
  unique (script_id, question_id),
  unique (institution_id, id),
  unique (institution_id, offering_id, id),
  foreign key (institution_id, offering_id, script_id)
    references intake.script (institution_id, offering_id, id) on delete restrict,
  foreign key (institution_id, offering_id, question_id)
    references assessment.question (institution_id, offering_id, id) on delete restrict,
  constraint answer_attempted_ck check (attempted or state = 'not_attempted')
);
select app.add_standard_columns('intake.answer', true, false);
-- Review queue keyset index (exam via question, tier lives on ai_verdict).
create index answer_question_state_idx on intake.answer (question_id, state, id);

-- deferred from 0005
alter table assessment.rubric_anchor add foreign key (institution_id, offering_id, answer_id)
  references intake.answer (institution_id, offering_id, id) on delete restrict;

-- intake.intake_exception ---------------------------------------------------------------------
create table intake.intake_exception (
  id             uuid primary key default app.uuidv7(),
  institution_id uuid not null references core.institution (id) on delete restrict,
  offering_id    uuid not null,
  exam_id        uuid not null,
  script_id      uuid,
  page_id        uuid,
  reason         intake.exception_reason not null,
  detail         jsonb,
  status         intake.exception_status not null default 'open',
  resolution     jsonb,
  resolved_by    uuid,
  resolved_at    timestamptz,
  unique (institution_id, id),
  foreign key (institution_id, offering_id, exam_id)
    references assessment.exam (institution_id, offering_id, id) on delete restrict,
  foreign key (institution_id, script_id)   references intake.script (institution_id, id) on delete restrict,
  foreign key (institution_id, page_id)     references intake.page (institution_id, id) on delete restrict,
  foreign key (institution_id, resolved_by) references core.app_user (institution_id, id) on delete restrict,
  constraint exception_resolution_ck check ((status = 'open') = (resolved_at is null))
);
select app.add_standard_columns('intake.intake_exception', true, false);
create index intake_exception_queue_idx on intake.intake_exception (exam_id, status);
