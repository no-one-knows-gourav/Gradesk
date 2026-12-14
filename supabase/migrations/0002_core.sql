-- =============================================================================
-- 0002 Schema core: tenant, domains, departments, staff, role grants, invites.
-- Every child references (institution_id, parent_id) so no row can ever point
-- at another college's row.
-- =============================================================================

create type core.institution_kind   as enum ('autonomous','affiliated','private_university','deemed_university');
create type core.institution_status as enum ('pilot','active','suspended');
create type core.sso_provider       as enum ('google','microsoft','none');
create type core.user_status        as enum ('invited','active','disabled');

-- core.institution ------------------------------------------------------------
create table core.institution (
  id                     uuid primary key default app.uuidv7(),
  name                   text not null,
  short_code             citext not null unique,
  kind                   core.institution_kind not null,
  affiliating_university text,
  state                  text,
  timezone               text not null default 'Asia/Kolkata',
  status                 core.institution_status not null default 'pilot',
  settings               jsonb not null default '{
     "mark_step": 0.5, "bloom_enabled": false, "retention_months": 12, "dual_pass_default": true
  }'::jsonb,
  constraint institution_affiliation_ck
    check ((kind = 'affiliated') = (affiliating_university is not null)),
  constraint institution_settings_ck check (
    jsonb_typeof(settings) = 'object'
    and (settings ? 'mark_step')        and (settings->>'mark_step')::numeric in (0.25, 0.5, 1)
    and (settings ? 'retention_months') and (settings->>'retention_months')::int between 1 and 120
  )
);
select app.add_standard_columns('core.institution', mutable => true, archivable => true);

-- core.institution_domain -----------------------------------------------------
create table core.institution_domain (
  id             uuid primary key default app.uuidv7(),
  institution_id uuid not null references core.institution (id) on delete restrict,
  domain         citext not null unique,
  sso_provider   core.sso_provider not null default 'none',
  verified_at    timestamptz,
  default_role   app.app_role,
  unique (institution_id, id)
);
select app.add_standard_columns('core.institution_domain', true, true);

-- core.department -------------------------------------------------------------
create table core.department (
  id             uuid primary key default app.uuidv7(),
  institution_id uuid not null references core.institution (id) on delete restrict,
  code           citext not null,
  name           text not null,
  unique (institution_id, code),
  unique (institution_id, id)
);
select app.add_standard_columns('core.department', true, true);

-- core.app_user (PII) ----------------------------------------------------------
create table core.app_user (
  id             uuid primary key default app.uuidv7(),
  institution_id uuid not null references core.institution (id) on delete restrict,
  auth_user_id   uuid unique,           -- FK to auth.users added below when the schema exists
  email          citext not null,
  full_name      text not null,
  employee_code  text,
  department_id  uuid,
  status         core.user_status not null default 'invited',
  last_seen_at   timestamptz,
  unique (institution_id, email),
  unique (institution_id, id),
  foreign key (institution_id, department_id) references core.department (institution_id, id) on delete restrict
);
select app.add_standard_columns('core.app_user', true, true);

do $$
begin
  if exists (select 1 from information_schema.tables where table_schema = 'auth' and table_name = 'users') then
    alter table core.app_user
      add constraint app_user_auth_user_fk foreign key (auth_user_id) references auth.users (id) on delete set null;
  end if;
end $$;

-- core.user_role --------------------------------------------------------------
create table core.user_role (
  id             uuid primary key default app.uuidv7(),
  institution_id uuid not null references core.institution (id) on delete restrict,
  user_id        uuid not null,
  role           app.app_role not null,
  program_id     uuid,                  -- composite FK to academic.program added in 0004
  granted_by     uuid,
  unique nulls not distinct (user_id, role, program_id),
  unique (institution_id, id),
  foreign key (institution_id, user_id)    references core.app_user (institution_id, id) on delete restrict,
  foreign key (institution_id, granted_by) references core.app_user (institution_id, id) on delete restrict,
  constraint user_role_program_ck check ((role = 'program_coordinator') = (program_id is not null))
);
select app.add_standard_columns('core.user_role', mutable => false);
-- user_role is replaced, not edited: revoke = delete (audited), grant = insert.
drop trigger core_user_role_immutable on core.user_role;
create trigger core_user_role_no_update before update on core.user_role
  for each row execute function app.tg_forbid_mutation();

-- core.invitation (PII) -------------------------------------------------------
create table core.invitation (
  id             uuid primary key default app.uuidv7(),
  institution_id uuid not null references core.institution (id) on delete restrict,
  email          citext not null,
  roles          app.app_role[] not null check (cardinality(roles) >= 1),
  program_id     uuid,                  -- composite FK added in 0004
  token_hash     bytea not null unique check (octet_length(token_hash) = 32),
  expires_at     timestamptz not null default now() + interval '7 days',
  accepted_at    timestamptz,
  unique (institution_id, id),
  constraint invitation_program_ck
    check (('program_coordinator' = any (roles)) = (program_id is not null))
);
select app.add_standard_columns('core.invitation', true, false);

-- Colleague directory: id and name only, readable by every role.
-- Runs as the view owner, so only the tenant policy applies (role-scoped
-- policies on app_user target bs_api), never exposing email or other PII.
create view core.user_directory with (security_barrier) as
  select id, institution_id, full_name, department_id, status
  from core.app_user
  where archived_at is null;
