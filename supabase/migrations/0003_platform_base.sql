-- =============================================================================
-- 0003 Schema platform (part 1): tables with no dependency on the academic or
-- exam schemas — file registry, job queue, BYOK credentials, prices, budgets,
-- idempotency. llm_usage, export_file and audit_event come in 0009.
-- =============================================================================

create type platform.blob_kind         as enum ('scan_pdf','page_image','answer_crop','import_file','export_file','booklet_pdf');
create type platform.credential_status as enum ('active','invalid','revoked');

-- platform.blob ---------------------------------------------------------------
create table platform.blob (
  id             uuid primary key default app.uuidv7(),
  institution_id uuid not null references core.institution (id) on delete restrict,
  bucket         text not null,
  object_key     text not null unique,
  kind           platform.blob_kind not null,
  content_type   text not null,
  byte_size      bigint check (byte_size >= 0),
  sha256         bytea check (sha256 is null or octet_length(sha256) = 32),
  contains_pii   boolean not null,
  retain_until   date,
  deleted_at     timestamptz,
  unique (institution_id, id),
  constraint blob_key_prefix_ck check (object_key like institution_id::text || '/%')
);
select app.add_standard_columns('platform.blob', true, false);
create index blob_retention_idx on platform.blob (institution_id, retain_until) where deleted_at is null;

-- platform.job ------------------------------------------------------------------
-- Polled with SELECT ... FOR UPDATE SKIP LOCKED via platform.claim_jobs() (0012).
create table platform.job (
  id              uuid primary key default app.uuidv7(),
  institution_id  uuid not null references core.institution (id) on delete restrict,
  type            text not null,
  payload         jsonb not null default '{}'::jsonb,   -- entity ids only, never PII
  status          app.job_status not null default 'queued',
  priority        smallint not null default 100,
  attempts        smallint not null default 0,
  max_attempts    smallint not null default 3 check (max_attempts between 1 and 20),
  run_after       timestamptz not null default now(),
  locked_by       text,
  locked_at       timestamptz,
  idempotency_key text not null unique,                 -- type:entity_id:attempt
  last_error      text,
  finished_at     timestamptz,
  unique (institution_id, id),
  constraint job_lock_ck check ((status = 'running') = (locked_at is not null))
);
select app.add_standard_columns('platform.job', true, false);
create index job_queue_idx   on platform.job (priority, run_after) where status = 'queued';
create index job_running_idx on platform.job (locked_at) where status = 'running';
create index job_type_idx    on platform.job (institution_id, type, status);

-- platform.llm_credential (BYOK, envelope encrypted) ------------------------------
create table platform.llm_credential (
  id             uuid primary key default app.uuidv7(),
  institution_id uuid not null references core.institution (id) on delete restrict,
  provider       app.llm_provider not null,
  default_model  text not null,
  key_ciphertext bytea not null,     -- AES-256-GCM(nonce || ciphertext || tag)
  wrapped_dek    bytea not null,     -- data key wrapped by the institution's KMS key
  key_last4      char(4) not null,
  status         platform.credential_status not null default 'active',
  validated_at   timestamptz,
  unique (institution_id, id)
);
select app.add_standard_columns('platform.llm_credential', true, false);
create unique index llm_credential_one_active on platform.llm_credential (institution_id) where status = 'active';

-- platform.llm_price ------------------------------------------------------------
create table platform.llm_price (
  id                  uuid primary key default app.uuidv7(),
  institution_id      uuid not null references core.institution (id) on delete restrict,
  provider            app.llm_provider not null,
  model               text not null,
  input_per_mtok_inr  numeric(12,4) not null check (input_per_mtok_inr >= 0),
  output_per_mtok_inr numeric(12,4) not null check (output_per_mtok_inr >= 0),
  effective_from      date not null default current_date,
  unique (institution_id, provider, model, effective_from),
  unique (institution_id, id)
);
select app.add_standard_columns('platform.llm_price', true, true);

-- platform.usage_budget -----------------------------------------------------------
create table platform.usage_budget (
  institution_id  uuid primary key references core.institution (id) on delete restrict,
  monthly_cap_inr numeric(12,4) check (monthly_cap_inr is null or monthly_cap_inr >= 0),
  alert_pct       smallint not null default 80 check (alert_pct between 1 and 100)
);
select app.add_standard_columns('platform.usage_budget', true, false);

-- platform.idempotency_key ----------------------------------------------------------
create table platform.idempotency_key (
  key            text primary key,
  institution_id uuid not null references core.institution (id) on delete restrict,
  user_id        uuid not null,
  request_hash   bytea not null,
  response       jsonb,
  status_code    smallint,
  expires_at     timestamptz not null default now() + interval '24 hours',
  foreign key (institution_id, user_id) references core.app_user (institution_id, id) on delete restrict
);
select app.add_standard_columns('platform.idempotency_key', mutable => false);
-- The API stores the response after the mutation commits and the hourly purge
-- deletes expired keys, so this table needs update/delete; swap the trigger.
drop trigger platform_idempotency_key_immutable on platform.idempotency_key;
create index idempotency_key_expiry_idx on platform.idempotency_key (expires_at);
