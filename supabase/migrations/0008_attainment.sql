-- =============================================================================
-- 0008 Schema attainment: config, indirect input, immutable snapshots and
-- their results, and the NBA "action taken" notes.
-- =============================================================================

create type attainment.method         as enum ('threshold','average');
create type attainment.absent_policy  as enum ('exclude','zero');
create type attainment.snapshot_trigger as enum ('publish','mark_edit','config_change','matrix_change','manual');

-- attainment.attainment_config -------------------------------------------------------
create table attainment.attainment_config (
  id              uuid primary key default app.uuidv7(),
  institution_id  uuid not null references core.institution (id) on delete restrict,
  program_id      uuid not null,
  offering_id     uuid,                      -- null = program default
  method          attainment.method not null default 'threshold',
  target_pct      numeric(5,2) not null default 60 check (target_pct between 0 and 100),
  level_cutoffs   numeric(5,2)[] not null default '{70,60,50}',
  internal_weight numeric(5,2) not null default 40,
  external_weight numeric(5,2) not null default 60,
  direct_weight   numeric(5,2) not null default 80 check (direct_weight between 0 and 100),
  absent_policy   attainment.absent_policy not null default 'exclude',
  version         integer not null default 1 check (version >= 1),
  is_current      boolean not null default true,
  unique nulls not distinct (program_id, offering_id, version),
  unique (institution_id, id),
  foreign key (institution_id, program_id)  references academic.program (institution_id, id) on delete restrict,
  foreign key (institution_id, offering_id) references academic.offering (institution_id, id) on delete restrict,
  constraint config_weights_ck check (internal_weight >= 0 and external_weight >= 0
                                      and internal_weight + external_weight = 100),
  constraint config_cutoffs_ck check (
    cardinality(level_cutoffs) = 3
    and level_cutoffs[1] > level_cutoffs[2] and level_cutoffs[2] > level_cutoffs[3]
    and level_cutoffs[3] >= 0 and level_cutoffs[1] <= 100)
);
-- Config rows are versioned: a change inserts version+1 and flips is_current.
select app.add_standard_columns('attainment.attainment_config', true, false);
create unique index attainment_config_one_current
  on attainment.attainment_config (program_id, offering_id) nulls not distinct where is_current;

-- attainment.indirect_attainment -------------------------------------------------------------
create table attainment.indirect_attainment (
  institution_id    uuid not null references core.institution (id) on delete restrict,
  offering_id       uuid not null,
  course_outcome_id uuid not null,
  value             numeric(3,2) not null check (value between 0 and 3),
  source            text,
  primary key (offering_id, course_outcome_id),
  foreign key (institution_id, offering_id)       references academic.offering (institution_id, id) on delete restrict,
  foreign key (institution_id, course_outcome_id) references academic.course_outcome (institution_id, id) on delete restrict
);
select app.add_standard_columns('attainment.indirect_attainment', true, false);

-- attainment.snapshot (written once, never edited except is_current) -----------------------
create table attainment.snapshot (
  id                uuid primary key default app.uuidv7(),
  institution_id    uuid not null references core.institution (id) on delete restrict,
  offering_id       uuid not null,
  config_id         uuid not null,
  matrix_version_id uuid not null,
  inputs_hash       bytea not null check (octet_length(inputs_hash) = 32),
  trigger           attainment.snapshot_trigger not null,
  detail            jsonb not null,
  is_current        boolean not null default true,
  unique (institution_id, id),
  unique (institution_id, offering_id, id),
  foreign key (institution_id, offering_id)       references academic.offering (institution_id, id) on delete restrict,
  foreign key (institution_id, config_id)         references attainment.attainment_config (institution_id, id) on delete restrict,
  foreign key (institution_id, matrix_version_id) references academic.matrix_version (institution_id, id) on delete restrict
);
select app.add_standard_columns('attainment.snapshot', true, false);
create unique index snapshot_one_current on attainment.snapshot (offering_id) where is_current;

-- attainment.co_result ------------------------------------------------------------------------
create table attainment.co_result (
  institution_id    uuid not null references core.institution (id) on delete restrict,
  offering_id       uuid not null,
  snapshot_id       uuid not null,
  course_outcome_id uuid not null,
  per_exam          jsonb not null,
  direct            numeric(4,2) not null check (direct between 0 and 3),
  indirect          numeric(4,2) check (indirect between 0 and 3),
  final             numeric(4,2) not null check (final between 0 and 3),
  below_target      boolean not null,
  primary key (snapshot_id, course_outcome_id),
  foreign key (institution_id, offering_id, snapshot_id)
    references attainment.snapshot (institution_id, offering_id, id) on delete cascade,
  foreign key (institution_id, course_outcome_id)
    references academic.course_outcome (institution_id, id) on delete restrict
);
select app.add_standard_columns('attainment.co_result', mutable => false);

-- attainment.po_result ------------------------------------------------------------------------
create table attainment.po_result (
  institution_id   uuid not null references core.institution (id) on delete restrict,
  offering_id      uuid not null,
  snapshot_id      uuid not null,
  outcome_id       uuid not null,
  value            numeric(4,2) not null check (value between 0 and 3),
  contributing_cos smallint not null check (contributing_cos >= 1),
  primary key (snapshot_id, outcome_id),
  foreign key (institution_id, offering_id, snapshot_id)
    references attainment.snapshot (institution_id, offering_id, id) on delete cascade,
  foreign key (institution_id, outcome_id) references academic.outcome (institution_id, id) on delete restrict
);
select app.add_standard_columns('attainment.po_result', mutable => false);

-- attainment.co_action ------------------------------------------------------------------------
create table attainment.co_action (
  id                uuid primary key default app.uuidv7(),
  institution_id    uuid not null references core.institution (id) on delete restrict,
  offering_id       uuid not null,
  course_outcome_id uuid not null,
  action_text       text not null check (length(trim(action_text)) > 0),
  unique (offering_id, course_outcome_id),
  unique (institution_id, id),
  foreign key (institution_id, offering_id)       references academic.offering (institution_id, id) on delete restrict,
  foreign key (institution_id, course_outcome_id) references academic.course_outcome (institution_id, id) on delete restrict
);
select app.add_standard_columns('attainment.co_action', true, false);
