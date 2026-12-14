-- =============================================================================
-- 0001 Foundation: extensions, DB roles, schemas, shared enums, uuidv7,
--      request-context helpers and the trigger functions every table uses.
-- Source: "Data layer.md" -> Conventions, Access model.
-- Runs as the migration owner (bs_owner in CI / postgres on Supabase).
-- =============================================================================

create extension if not exists citext;
create extension if not exists pgcrypto;

-- -----------------------------------------------------------------------------
-- Database roles. Created NOLOGIN here; login users (with passwords) are
-- created per environment by `supabase/scripts/create_login_roles.sql` and
-- granted membership of these group roles. None of them has BYPASSRLS.
-- -----------------------------------------------------------------------------
do $$
declare r text;
begin
  foreach r in array array['bs_api','bs_worker','bs_reporting','bs_auditor','bs_definer'] loop
    if not exists (select 1 from pg_roles where rolname = r) then
      execute format('create role %I nologin nobypassrls', r);
    end if;
  end loop;
end $$;
comment on role bs_definer is
  'Owns the few SECURITY DEFINER functions that must run before a tenant is known '
  '(sign-in lookup, invitation acceptance, job claiming). Has narrow, explicit RLS policies.';

-- -----------------------------------------------------------------------------
-- Schemas
-- -----------------------------------------------------------------------------
create schema if not exists app;          -- helpers, shared enums
create schema if not exists core;
create schema if not exists academic;
create schema if not exists assessment;
create schema if not exists intake;
create schema if not exists grading;
create schema if not exists attainment;
create schema if not exists platform;

-- Supabase's anon/authenticated/service_role get nothing on our schemas.
do $$
declare s text; r text;
begin
  foreach s in array array['app','core','academic','assessment','intake','grading','attainment','platform'] loop
    execute format('revoke all on schema %I from public', s);
    foreach r in array array['anon','authenticated','service_role'] loop
      if exists (select 1 from pg_roles where rolname = r) then
        execute format('revoke all on schema %I from %I', s, r);
      end if;
    end loop;
    execute format('grant usage on schema %I to bs_api, bs_worker, bs_reporting, bs_auditor, bs_definer', s);
  end loop;
end $$;

-- -----------------------------------------------------------------------------
-- Shared enum types
-- -----------------------------------------------------------------------------
create type app.app_role        as enum ('college_admin','program_coordinator','faculty','exam_cell');
create type app.exam_state      as enum ('draft','rubric_review','locked','intake','grading','review','finalised','published');
create type app.script_state    as enum ('assembling','ready','needs_attention','absent','grading','finalised');
create type app.answer_state    as enum ('pending','ready','grading','suggested','finalised','not_attempted');
create type app.confidence_tier as enum ('high','medium','low');
create type app.mark_source     as enum ('accepted_ai','overridden','manual','imported');
create type app.job_status      as enum ('queued','running','succeeded','failed','cancelled');
create type app.llm_provider    as enum ('openai','anthropic','google');

-- -----------------------------------------------------------------------------
-- uuidv7() fallback default (API normally generates ids). RFC 9562 layout.
-- -----------------------------------------------------------------------------
create or replace function app.uuidv7() returns uuid
language sql volatile parallel safe as $$
  select encode(
    set_bit(set_bit(
      overlay(uuid_send(gen_random_uuid())
              placing substring(int8send((extract(epoch from clock_timestamp()) * 1000)::bigint) from 3)
              from 1 for 6),
      52, 1), 53, 1), 'hex')::uuid;
$$;

-- -----------------------------------------------------------------------------
-- Request context. The API/worker runs, inside each transaction:
--   select set_config('app.institution_id', $1, true),
--          set_config('app.user_id', $2, true),
--          set_config('app.roles', $3, true);   -- csv of app_role
-- -----------------------------------------------------------------------------
create or replace function app.tenant() returns uuid
language sql stable security definer set search_path = '' as $$
  select nullif(current_setting('app.institution_id', true), '')::uuid
$$;

create or replace function app.uid() returns uuid
language sql stable security definer set search_path = '' as $$
  select nullif(current_setting('app.user_id', true), '')::uuid
$$;

create or replace function app.has_role(r app.app_role) returns boolean
language sql stable security definer set search_path = '' as $$
  select r::text = any (string_to_array(coalesce(current_setting('app.roles', true), ''), ','))
$$;

-- app.can_access_offering(uuid) is defined in 0003 once academic.* exists.

-- -----------------------------------------------------------------------------
-- Trigger functions
-- -----------------------------------------------------------------------------

-- Mutable tables: maintain updated_at and row_version.
create or replace function app.tg_touch_row() returns trigger
language plpgsql as $$
begin
  new.updated_at  := now();
  new.row_version := old.row_version + 1;
  new.created_at  := old.created_at;      -- never rewritten
  new.created_by  := old.created_by;
  return new;
end $$;

-- Insert-only tables (audit_event, grade_suggestion, llm_usage).
create or replace function app.tg_forbid_mutation() returns trigger
language plpgsql as $$
begin
  raise exception '% is insert-only (% refused)', tg_table_schema || '.' || tg_table_name, tg_op
    using errcode = 'insufficient_privilege';
end $$;

-- Configuration tables: soft delete only.
create or replace function app.tg_forbid_delete() returns trigger
language plpgsql as $$
begin
  raise exception '% does not allow hard deletes; set archived_at', tg_table_schema || '.' || tg_table_name
    using errcode = 'insufficient_privilege';
end $$;

-- Default created_by/institution_id from the request context.
create or replace function app.tg_fill_context() returns trigger
language plpgsql as $$
begin
  if new.institution_id is null then new.institution_id := app.tenant(); end if;
  if new.created_by is null then new.created_by := app.uid(); end if;
  return new;
end $$;

-- -----------------------------------------------------------------------------
-- app.add_standard_columns(table, mutable, archivable)
-- Adds created_at/created_by (+ updated_at/row_version, + archived_at) and the
-- triggers that maintain them. Called right after each CREATE TABLE.
-- -----------------------------------------------------------------------------
create or replace function app.add_standard_columns(
  tbl regclass, mutable boolean default true, archivable boolean default false)
returns void language plpgsql as $$
declare
  t text := tbl::text;
  short text := replace(replace(tbl::text, '.', '_'), '"', '');
begin
  execute format('alter table %s add column if not exists created_at timestamptz not null default now()', t);
  execute format('alter table %s add column if not exists created_by uuid', t);
  if mutable then
    execute format('alter table %s add column if not exists updated_at timestamptz not null default now()', t);
    execute format('alter table %s add column if not exists row_version integer not null default 1', t);
    execute format('create trigger %I before update on %s for each row execute function app.tg_touch_row()',
                   short || '_touch', t);
  else
    execute format('create trigger %I before update or delete on %s for each row execute function app.tg_forbid_mutation()',
                   short || '_immutable', t);
  end if;
  if archivable then
    execute format('alter table %s add column if not exists archived_at timestamptz', t);
    execute format('create trigger %I before delete on %s for each row execute function app.tg_forbid_delete()',
                   short || '_no_delete', t);
  end if;
  if exists (select 1 from pg_attribute where attrelid = tbl and attname = 'institution_id' and not attisdropped) then
    execute format('create trigger %I before insert on %s for each row execute function app.tg_fill_context()',
                   short || '_ctx', t);
  end if;
end $$;
