-- =============================================================================
-- 0009 Schema platform (part 2): LLM usage meter, exports and the hash-chained
-- audit log. llm_usage and audit_event are partitioned by month.
--
-- Note on partitioned tables: Postgres requires the partition key in every
-- unique constraint, so their primary keys are (id, <month column>) and other
-- tables cannot hold a foreign key to them. rubric.llm_usage_id and
-- grade_suggestion.llm_usage_id are therefore plain uuid references, checked
-- by the gateway when it writes them.
-- =============================================================================

create type platform.llm_purpose    as enum ('rubric_draft','paper_extract','grading_pass','mapping_suggest','page_classify');
create type platform.llm_call_status as enum ('ok','error');
create type platform.export_kind    as enum ('marks_sheet','co_attainment','po_attainment','program_summary');
create type platform.export_format  as enum ('xlsx','pdf');
create type platform.export_status  as enum ('queued','ready','failed','expired');

-- -----------------------------------------------------------------------------
-- Monthly partition management, used here and by the nightly maintenance job.
-- -----------------------------------------------------------------------------
create or replace function platform.ensure_month_partitions(
  parent regclass, months_ahead int default 2, months_back int default 0)
returns void language plpgsql as $$
declare
  m date;
  part text;
begin
  for i in -months_back..months_ahead loop
    m := (date_trunc('month', now()) + make_interval(months => i))::date;
    part := format('%s_y%sm%s', parent::text, to_char(m, 'YYYY'), to_char(m, 'MM'));
    if to_regclass(part) is null then
      execute format('create table %s partition of %s for values from (%L) to (%L)',
                     part, parent, m, (m + interval '1 month')::date);
    end if;
  end loop;
end $$;

-- platform.llm_usage (insert-only, never stores prompts or responses) -----------------
create table platform.llm_usage (
  id             uuid not null default app.uuidv7(),
  created_at     timestamptz not null default now(),
  institution_id uuid not null references core.institution (id) on delete restrict,
  credential_id  uuid,
  exam_id        uuid,
  question_id    uuid,
  job_id         uuid,
  purpose        platform.llm_purpose not null,
  model          text not null,
  prompt_version text,
  input_tokens   integer not null default 0 check (input_tokens >= 0),
  output_tokens  integer not null default 0 check (output_tokens >= 0),
  latency_ms     integer check (latency_ms >= 0),
  cost_inr       numeric(12,4) not null default 0 check (cost_inr >= 0),
  status         platform.llm_call_status not null,
  error_code     text,
  primary key (id, created_at),
  foreign key (institution_id, credential_id) references platform.llm_credential (institution_id, id) on delete restrict,
  foreign key (institution_id, exam_id)       references assessment.exam (institution_id, id) on delete restrict,
  foreign key (institution_id, question_id)   references assessment.question (institution_id, id) on delete restrict,
  foreign key (institution_id, job_id)        references platform.job (institution_id, id) on delete restrict
) partition by range (created_at);
select app.add_standard_columns('platform.llm_usage', mutable => false);
create table platform.llm_usage_default partition of platform.llm_usage default;
select platform.ensure_month_partitions('platform.llm_usage', 2, 1);
create index llm_usage_exam_idx  on platform.llm_usage (institution_id, exam_id);
create index llm_usage_month_idx on platform.llm_usage (institution_id, created_at);

-- platform.export_file ------------------------------------------------------------------
create table platform.export_file (
  id             uuid primary key default app.uuidv7(),
  institution_id uuid not null references core.institution (id) on delete restrict,
  kind           platform.export_kind not null,
  format         platform.export_format not null,
  scope          jsonb not null check (jsonb_typeof(scope) = 'object'),
  offering_id    uuid,             -- denormalised from scope for RLS when the scope is one offering
  snapshot_id    uuid,
  blob_id        uuid,
  status         platform.export_status not null default 'queued',
  expires_at     timestamptz,
  unique (institution_id, id),
  foreign key (institution_id, offering_id) references academic.offering (institution_id, id) on delete restrict,
  foreign key (institution_id, snapshot_id) references attainment.snapshot (institution_id, id) on delete restrict,
  foreign key (institution_id, blob_id)     references platform.blob (institution_id, id) on delete restrict,
  constraint export_ready_ck check (status <> 'ready' or (blob_id is not null and expires_at is not null))
);
select app.add_standard_columns('platform.export_file', true, false);

-- platform.audit_event (append-only, hash-chained per institution) ---------------------------
create table platform.audit_event (
  id             bigint generated always as identity,
  occurred_at    timestamptz not null default now(),
  institution_id uuid not null references core.institution (id) on delete restrict,
  actor_user_id  uuid,
  actor_role     app.app_role,
  action         text not null,           -- final_mark.override, exam.publish, ...
  entity_table   text not null,
  entity_id      uuid,
  before         jsonb,
  after          jsonb,
  reason         text,
  request_id     uuid,
  ip             inet,
  prev_hash      bytea,
  row_hash       bytea not null,
  primary key (id, occurred_at),
  foreign key (institution_id, actor_user_id) references core.app_user (institution_id, id) on delete restrict
) partition by range (occurred_at);
select app.add_standard_columns('platform.audit_event', mutable => false);
create table platform.audit_event_default partition of platform.audit_event default;
select platform.ensure_month_partitions('platform.audit_event', 2, 1);
create index audit_entity_idx on platform.audit_event (institution_id, entity_table, entity_id);
create index audit_chain_idx  on platform.audit_event (institution_id, id desc);
create index audit_actor_idx  on platform.audit_event (institution_id, actor_user_id, occurred_at);

-- Hash chain: row_hash = sha256(prev_hash || canonical row). Serialised per
-- institution with an advisory lock. SECURITY DEFINER so the previous row is
-- found even when the caller's role-scoped SELECT policy would hide it.
create or replace function platform.tg_audit_chain() returns trigger
language plpgsql security definer set search_path = '' as $$
begin
  perform pg_advisory_xact_lock(hashtextextended('audit:' || new.institution_id::text, 0));
  select a.row_hash into new.prev_hash
    from platform.audit_event a
   where a.institution_id = new.institution_id
   order by a.id desc limit 1;
  new.row_hash := platform.audit_row_hash(new.prev_hash, new.institution_id, new.occurred_at, new.actor_user_id,
                                          new.actor_role, new.action, new.entity_table, new.entity_id,
                                          new.before, new.after, new.reason);
  return new;
end $$;

create or replace function platform.audit_row_hash(
  prev bytea, inst uuid, at timestamptz, actor uuid, role app.app_role, action text,
  etable text, eid uuid, before jsonb, after jsonb, reason text)
returns bytea language sql immutable set search_path = '' as $$
  select sha256(coalesce(prev, '\x'::bytea) || convert_to(jsonb_build_array(
    inst, to_char(at at time zone 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'), actor, role, action,
    etable, eid, before, after, reason)::text, 'UTF8'))
$$;

create trigger audit_event_chain before insert on platform.audit_event
  for each row execute function platform.tg_audit_chain();

-- Single entry point for the API and triggers. Actor, role, request id and IP
-- come from the request context set at transaction start.
create or replace function platform.write_audit(
  p_action text, p_entity_table text, p_entity_id uuid,
  p_before jsonb default null, p_after jsonb default null, p_reason text default null,
  p_institution_id uuid default null)
returns void language plpgsql security definer set search_path = '' as $$
declare
  v_role app.app_role;
  v_inst uuid := coalesce(p_institution_id, app.tenant());
begin
  if p_institution_id is not null and app.tenant() is not null and p_institution_id <> app.tenant() then
    raise exception 'audit row for another institution' using errcode = 'insufficient_privilege';
  end if;
  select r::app.app_role into v_role
    from unnest(string_to_array(coalesce(current_setting('app.roles', true), ''), ',')) r
   where r <> '' limit 1;
  v_role := coalesce(nullif(current_setting('app.acting_role', true), '')::app.app_role, v_role);
  insert into platform.audit_event (institution_id, actor_user_id, actor_role, action, entity_table, entity_id,
                                    before, after, reason, request_id, ip)
  values (v_inst, app.uid(), v_role, p_action, p_entity_table, p_entity_id, p_before, p_after, p_reason,
          nullif(current_setting('app.request_id', true), '')::uuid,
          nullif(current_setting('app.ip', true), '')::inet);
end $$;

-- Nightly verification: returns the first broken link, or nothing.
create or replace function platform.verify_audit_chain(p_institution_id uuid)
returns table (broken_at bigint) language plpgsql stable security definer set search_path = '' as $$
declare
  r record;
  prev bytea := null;
begin
  for r in select * from platform.audit_event where institution_id = p_institution_id order by id loop
    if r.prev_hash is distinct from prev
       or r.row_hash <> platform.audit_row_hash(prev, r.institution_id, r.occurred_at, r.actor_user_id, r.actor_role,
                                                r.action, r.entity_table, r.entity_id, r.before, r.after, r.reason) then
      broken_at := r.id; return next; return;
    end if;
    prev := r.row_hash;
  end loop;
end $$;
