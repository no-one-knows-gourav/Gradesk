-- =============================================================================
-- 0005 Schema assessment: exams, question tree, CO tags, rubrics, anchors,
-- signed cover sheets. Every table carries offering_id for RLS (set by trigger
-- from the parent in 0010; the composite FK keeps it in the same tenant).
-- =============================================================================

create type assessment.exam_kind      as enum ('internal','external');
create type assessment.grading_mode   as enum ('ai_assisted','manual','imported');
create type assessment.rubric_status  as enum ('draft','approved','superseded');
create type assessment.rubric_source  as enum ('ai_draft','faculty','edited_ai');

-- assessment.exam ---------------------------------------------------------------
create table assessment.exam (
  id                uuid primary key default app.uuidv7(),
  institution_id    uuid not null references core.institution (id) on delete restrict,
  offering_id       uuid not null,
  name              text not null,
  kind              assessment.exam_kind not null default 'internal',
  grading_mode      assessment.grading_mode not null default 'ai_assisted',
  exam_date         date,
  max_marks         numeric(6,2) not null check (max_marks > 0),
  weight            numeric(5,2) not null default 1 check (weight >= 0),
  state             app.exam_state not null default 'draft',
  matrix_version_id uuid,
  locked_at         timestamptz,
  locked_by         uuid,
  published_at      timestamptz,
  published_by      uuid,
  unique (offering_id, name),
  unique (institution_id, id),
  unique (institution_id, offering_id, id),   -- children carry (institution_id, offering_id, exam_id)
  foreign key (institution_id, offering_id)       references academic.offering (institution_id, id) on delete restrict,
  foreign key (institution_id, matrix_version_id) references academic.matrix_version (institution_id, id) on delete restrict,
  foreign key (institution_id, locked_by)         references core.app_user (institution_id, id) on delete restrict,
  foreign key (institution_id, published_by)      references core.app_user (institution_id, id) on delete restrict,
  constraint exam_published_ck check ((state = 'published') = (published_at is not null)),
  constraint exam_imported_ck  check (grading_mode <> 'imported' or kind = 'external')
);
select app.add_standard_columns('assessment.exam', true, false);

-- assessment.choice_group ---------------------------------------------------------
create table assessment.choice_group (
  id             uuid primary key default app.uuidv7(),
  institution_id uuid not null references core.institution (id) on delete restrict,
  offering_id    uuid not null,
  exam_id        uuid not null,
  label          text not null,
  pick_n         smallint not null check (pick_n > 0),   -- <= member count checked at lock
  unique (institution_id, id),
  foreign key (institution_id, offering_id, exam_id)
    references assessment.exam (institution_id, offering_id, id) on delete cascade
);
select app.add_standard_columns('assessment.choice_group', true, false);

-- assessment.question --------------------------------------------------------------
create table assessment.question (
  id              uuid primary key default app.uuidv7(),
  institution_id  uuid not null references core.institution (id) on delete restrict,
  offering_id     uuid not null,
  exam_id         uuid not null,
  parent_id       uuid,
  choice_group_id uuid,
  label           text not null,
  body            text,
  max_marks       numeric(6,2) check (max_marks > 0),
  is_leaf         boolean not null default true,   -- maintained by trigger (0010)
  bloom_level     smallint check (bloom_level between 1 and 6),
  sort_order      integer not null default 0,
  unique (exam_id, label),
  unique (institution_id, id),
  unique (institution_id, offering_id, id),
  foreign key (institution_id, offering_id, exam_id)
    references assessment.exam (institution_id, offering_id, id) on delete cascade,
  foreign key (institution_id, parent_id)       references assessment.question (institution_id, id) on delete cascade,
  foreign key (institution_id, choice_group_id) references assessment.choice_group (institution_id, id) on delete set null (choice_group_id),
  -- "leaves have marks" is checked at exam lock (0010), not here, so a tree can
  -- be edited freely while the exam is in draft.
  constraint question_parent_marks_ck check (is_leaf or max_marks is null),
  constraint question_parent_ck check (parent_id is distinct from id)
);
select app.add_standard_columns('assessment.question', true, false);

-- assessment.question_co --------------------------------------------------------------
create table assessment.question_co (
  institution_id    uuid not null references core.institution (id) on delete restrict,
  offering_id       uuid not null,
  question_id       uuid not null,
  course_outcome_id uuid not null,
  weight            numeric(4,3) not null default 1 check (weight > 0 and weight <= 1),
  primary key (question_id, course_outcome_id),
  foreign key (institution_id, offering_id, question_id)
    references assessment.question (institution_id, offering_id, id) on delete cascade,
  foreign key (institution_id, course_outcome_id)
    references academic.course_outcome (institution_id, id) on delete restrict
);
select app.add_standard_columns('assessment.question_co', true, false);

-- assessment.rubric -------------------------------------------------------------------------
create table assessment.rubric (
  id             uuid primary key default app.uuidv7(),
  institution_id uuid not null references core.institution (id) on delete restrict,
  offering_id    uuid not null,
  question_id    uuid not null,
  version        integer not null check (version >= 1),
  status         assessment.rubric_status not null default 'draft',
  body           jsonb not null,
  total_marks    numeric(6,2) not null,
  source         assessment.rubric_source not null,
  llm_usage_id   uuid,          -- references partitioned platform.llm_usage; not FK-enforceable (see 0009)
  approved_by    uuid,
  approved_at    timestamptz,
  unique (question_id, version),
  unique (institution_id, id),
  unique (institution_id, offering_id, id),
  foreign key (institution_id, offering_id, question_id)
    references assessment.question (institution_id, offering_id, id) on delete restrict,
  foreign key (institution_id, approved_by) references core.app_user (institution_id, id) on delete restrict,
  constraint rubric_body_ck check (
    jsonb_typeof(body) = 'object'
    and jsonb_typeof(body->'criteria') = 'array'
    and jsonb_array_length(body->'criteria') >= 1
    and (body ? 'step')),
  constraint rubric_approval_ck check ((status = 'draft') = (approved_at is null))
);
select app.add_standard_columns('assessment.rubric', true, false);
create unique index rubric_one_approved on assessment.rubric (question_id) where status = 'approved';

-- assessment.rubric_anchor ----------------------------------------------------------------------
create table assessment.rubric_anchor (
  id             uuid primary key default app.uuidv7(),
  institution_id uuid not null references core.institution (id) on delete restrict,
  offering_id    uuid not null,
  rubric_id      uuid not null,
  answer_id      uuid not null,         -- FK to intake.answer added in 0006
  marks          numeric(6,2) not null check (marks >= 0),
  note           text,
  unique (rubric_id, answer_id),
  unique (institution_id, id),
  foreign key (institution_id, offering_id, rubric_id)
    references assessment.rubric (institution_id, offering_id, id) on delete cascade
);
select app.add_standard_columns('assessment.rubric_anchor', true, false);

-- assessment.cover_sheet ----------------------------------------------------------------------------
create table assessment.cover_sheet (
  id             uuid primary key default app.uuidv7(),
  institution_id uuid not null references core.institution (id) on delete restrict,
  offering_id    uuid not null,
  exam_id        uuid not null,
  student_id     uuid not null,
  qr_token       text not null unique,   -- exam_id.student_id.HMAC-SHA256 (key in Vault)
  printed_at     timestamptz,
  unique (exam_id, student_id),
  unique (institution_id, id),
  foreign key (institution_id, offering_id, exam_id)
    references assessment.exam (institution_id, offering_id, id) on delete restrict,
  foreign key (institution_id, student_id) references academic.student (institution_id, id) on delete restrict,
  -- the student must be enrolled in the exam's offering
  foreign key (offering_id, student_id) references academic.enrolment (offering_id, student_id) on delete restrict
);
select app.add_standard_columns('assessment.cover_sheet', true, false);
