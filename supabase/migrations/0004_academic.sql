-- =============================================================================
-- 0004 Schema academic: programs, outcomes, courses, COs, versioned CO-PO
-- matrix, terms, offerings, faculty assignment, students, enrolments, imports.
-- =============================================================================

create type academic.program_level         as enum ('ug','pg');
create type academic.outcome_kind          as enum ('po','pso');
create type academic.course_type           as enum ('theory','lab','project');
create type academic.matrix_status         as enum ('draft','active','superseded');
create type academic.offering_status       as enum ('planned','running','closed');
create type academic.student_status        as enum ('active','left','graduated');
create type academic.enrolment_status      as enum ('enrolled','dropped');
create type academic.import_kind           as enum ('accreditation','roster','marks_template','external_marks');
create type academic.import_status         as enum ('uploaded','parsed','validated','committed','failed');

-- academic.program ----------------------------------------------------------------
create table academic.program (
  id              uuid primary key default app.uuidv7(),
  institution_id  uuid not null references core.institution (id) on delete restrict,
  department_id   uuid,
  code            citext not null,
  name            text not null,
  level           academic.program_level not null,
  duration_years  smallint not null check (duration_years between 2 and 5),
  nba_sar_version text,
  unique (institution_id, code),
  unique (institution_id, id),
  foreign key (institution_id, department_id) references core.department (institution_id, id) on delete restrict
);
select app.add_standard_columns('academic.program', true, true);

-- deferred from 0002
alter table core.user_role add foreign key (institution_id, program_id)
  references academic.program (institution_id, id) on delete restrict;
alter table core.invitation add foreign key (institution_id, program_id)
  references academic.program (institution_id, id) on delete restrict;

-- academic.outcome (PO / PSO) -----------------------------------------------------
create table academic.outcome (
  id             uuid primary key default app.uuidv7(),
  institution_id uuid not null references core.institution (id) on delete restrict,
  program_id     uuid not null,
  kind           academic.outcome_kind not null,
  code           text not null,
  statement      text not null,
  sort_order     smallint not null default 0,
  unique (program_id, code),
  unique (institution_id, id),
  foreign key (institution_id, program_id) references academic.program (institution_id, id) on delete restrict
);
select app.add_standard_columns('academic.outcome', true, true);

-- academic.course ------------------------------------------------------------------
create table academic.course (
  id             uuid primary key default app.uuidv7(),
  institution_id uuid not null references core.institution (id) on delete restrict,
  program_id     uuid not null,
  code           citext not null,
  name           text not null,
  semester       smallint check (semester between 1 and 10),
  credits        numeric(3,1) check (credits >= 0),
  course_type    academic.course_type not null default 'theory',
  unique (program_id, code),
  unique (institution_id, id),
  foreign key (institution_id, program_id) references academic.program (institution_id, id) on delete restrict
);
select app.add_standard_columns('academic.course', true, true);

-- academic.course_outcome (CO) -------------------------------------------------------
create table academic.course_outcome (
  id             uuid primary key default app.uuidv7(),
  institution_id uuid not null references core.institution (id) on delete restrict,
  course_id      uuid not null,
  code           text not null,
  statement      text not null,
  bloom_level    smallint check (bloom_level between 1 and 6),
  sort_order     smallint not null default 0,
  unique (course_id, code),
  unique (institution_id, id),
  foreign key (institution_id, course_id) references academic.course (institution_id, id) on delete restrict
);
select app.add_standard_columns('academic.course_outcome', true, true);

-- academic.import_profile -------------------------------------------------------------
create table academic.import_profile (
  id             uuid primary key default app.uuidv7(),
  institution_id uuid not null references core.institution (id) on delete restrict,
  kind           academic.import_kind not null,
  name           text not null,
  mapping        jsonb not null check (jsonb_typeof(mapping) = 'object'),
  unique (institution_id, kind, name),
  unique (institution_id, id)
);
select app.add_standard_columns('academic.import_profile', true, true);

-- academic.import_job ---------------------------------------------------------------
create table academic.import_job (
  id             uuid primary key default app.uuidv7(),
  institution_id uuid not null references core.institution (id) on delete restrict,
  kind           academic.import_kind not null,
  profile_id     uuid,
  blob_id        uuid not null,
  status         academic.import_status not null default 'uploaded',
  preview        jsonb,
  errors         jsonb,
  committed_at   timestamptz,
  unique (institution_id, id),
  foreign key (institution_id, profile_id) references academic.import_profile (institution_id, id) on delete restrict,
  foreign key (institution_id, blob_id)    references platform.blob (institution_id, id) on delete restrict,
  constraint import_job_commit_ck check ((status = 'committed') = (committed_at is not null))
);
select app.add_standard_columns('academic.import_job', true, false);

-- academic.matrix_version ----------------------------------------------------------------
create table academic.matrix_version (
  id               uuid primary key default app.uuidv7(),
  institution_id   uuid not null references core.institution (id) on delete restrict,
  program_id       uuid not null,
  version_no       integer not null check (version_no >= 1),
  status           academic.matrix_status not null default 'draft',
  source_import_id uuid,
  activated_at     timestamptz,
  activated_by     uuid,
  unique (program_id, version_no),
  unique (institution_id, id),
  foreign key (institution_id, program_id)       references academic.program (institution_id, id) on delete restrict,
  foreign key (institution_id, source_import_id) references academic.import_job (institution_id, id) on delete restrict,
  foreign key (institution_id, activated_by)     references core.app_user (institution_id, id) on delete restrict,
  constraint matrix_activation_ck check ((status = 'draft') = (activated_at is null))
);
select app.add_standard_columns('academic.matrix_version', true, false);
create unique index matrix_version_one_active on academic.matrix_version (program_id) where status = 'active';

-- academic.co_po_map ---------------------------------------------------------------------
create table academic.co_po_map (
  institution_id    uuid not null references core.institution (id) on delete restrict,
  matrix_version_id uuid not null,
  course_outcome_id uuid not null,
  outcome_id        uuid not null,
  strength          smallint not null check (strength between 1 and 3),
  primary key (matrix_version_id, course_outcome_id, outcome_id),
  foreign key (institution_id, matrix_version_id) references academic.matrix_version (institution_id, id) on delete cascade,
  foreign key (institution_id, course_outcome_id) references academic.course_outcome (institution_id, id) on delete restrict,
  foreign key (institution_id, outcome_id)        references academic.outcome (institution_id, id) on delete restrict
);
select app.add_standard_columns('academic.co_po_map', true, false);

-- academic.academic_term ------------------------------------------------------------------
create table academic.academic_term (
  id             uuid primary key default app.uuidv7(),
  institution_id uuid not null references core.institution (id) on delete restrict,
  name           text not null,
  starts_on      date not null,
  ends_on        date not null,
  unique (institution_id, name),
  unique (institution_id, id),
  check (starts_on < ends_on)
);
select app.add_standard_columns('academic.academic_term', true, true);

-- academic.offering --------------------------------------------------------------------------
create table academic.offering (
  id                uuid primary key default app.uuidv7(),
  institution_id    uuid not null references core.institution (id) on delete restrict,
  course_id         uuid not null,
  term_id           uuid not null,
  section           text not null default 'A',
  matrix_version_id uuid,                       -- pinned when the first exam locks
  status            academic.offering_status not null default 'planned',
  needs_recompute   boolean not null default false,  -- set when a newer matrix version activates
  unique (course_id, term_id, section),
  unique (institution_id, id),
  foreign key (institution_id, course_id)         references academic.course (institution_id, id) on delete restrict,
  foreign key (institution_id, term_id)           references academic.academic_term (institution_id, id) on delete restrict,
  foreign key (institution_id, matrix_version_id) references academic.matrix_version (institution_id, id) on delete restrict
);
select app.add_standard_columns('academic.offering', true, true);

-- academic.offering_faculty (drives faculty RLS scope) ------------------------------------------
create table academic.offering_faculty (
  institution_id uuid not null references core.institution (id) on delete restrict,
  offering_id    uuid not null,
  user_id        uuid not null,
  is_course_lead boolean not null default false,
  primary key (offering_id, user_id),
  foreign key (institution_id, offering_id) references academic.offering (institution_id, id) on delete restrict,
  foreign key (institution_id, user_id)     references core.app_user (institution_id, id) on delete restrict
);
select app.add_standard_columns('academic.offering_faculty', true, false);
create index offering_faculty_user_idx on academic.offering_faculty (user_id, offering_id);

-- academic.student (PII) ---------------------------------------------------------------------------
create table academic.student (
  id             uuid primary key default app.uuidv7(),
  institution_id uuid not null references core.institution (id) on delete restrict,
  program_id     uuid not null,
  roll_no        citext not null,
  full_name      text not null,
  email          citext,
  batch_year     smallint check (batch_year between 1990 and 2100),
  section        text,
  status         academic.student_status not null default 'active',
  unique (institution_id, roll_no),
  unique (institution_id, id),
  foreign key (institution_id, program_id) references academic.program (institution_id, id) on delete restrict
);
select app.add_standard_columns('academic.student', true, false);

-- academic.enrolment ----------------------------------------------------------------------------------
create table academic.enrolment (
  institution_id uuid not null references core.institution (id) on delete restrict,
  offering_id    uuid not null,
  student_id     uuid not null,
  status         academic.enrolment_status not null default 'enrolled',
  primary key (offering_id, student_id),
  foreign key (institution_id, offering_id) references academic.offering (institution_id, id) on delete restrict,
  foreign key (institution_id, student_id)  references academic.student (institution_id, id) on delete restrict
);
select app.add_standard_columns('academic.enrolment', true, false);

-- -----------------------------------------------------------------------------
-- app.can_access_offering(offering_id)
-- True for admins and exam cell (tenant-wide; marks are hidden from exam cell
-- by role policies), for coordinators of the offering's program, and for
-- faculty assigned in offering_faculty.
-- SECURITY DEFINER and owned by the migration owner: the role-scoped policies
-- that call it target bs_api, so these lookups see only the tenant policy and
-- never recurse.
-- -----------------------------------------------------------------------------
create or replace function app.can_access_offering(p_offering_id uuid) returns boolean
language sql stable security definer set search_path = '' as $$
  select
    app.has_role('college_admin')
    or app.has_role('exam_cell')
    or (app.has_role('program_coordinator') and exists (
          select 1
          from academic.offering o
          join academic.course c   on c.id = o.course_id
          join core.user_role ur   on ur.program_id = c.program_id
          where o.id = p_offering_id
            and ur.user_id = app.uid()
            and ur.role = 'program_coordinator'))
    or (app.has_role('faculty') and exists (
          select 1 from academic.offering_faculty f
          where f.offering_id = p_offering_id and f.user_id = app.uid()))
$$;

-- Program scope for coordinators (used by program-level tables).
create or replace function app.can_access_program(p_program_id uuid) returns boolean
language sql stable security definer set search_path = '' as $$
  select
    app.has_role('college_admin')
    or exists (select 1 from core.user_role ur
               where ur.user_id = app.uid() and ur.role = 'program_coordinator'
                 and ur.program_id = p_program_id)
$$;
