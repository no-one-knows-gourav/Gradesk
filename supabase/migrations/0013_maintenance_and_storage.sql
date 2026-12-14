-- =============================================================================
-- 0013 Finishing pass: created_by foreign keys, an index on every foreign key,
-- retention / purge / partition maintenance, pg_cron schedules (when the
-- extension is available) and the Supabase Storage bucket.
-- =============================================================================

-- -----------------------------------------------------------------------------
-- created_by -> core.app_user(id) on every table that has it.
-- -----------------------------------------------------------------------------
do $$
declare t record;
begin
  for t in
    select c.oid::regclass as tbl, c.relname
      from pg_class c
      join pg_namespace n on n.oid = c.relnamespace
      join pg_attribute a on a.attrelid = c.oid and a.attname = 'created_by' and not a.attisdropped
     where n.nspname in ('core','academic','assessment','intake','grading','attainment','platform')
       and c.relkind in ('r','p') and not c.relispartition
  loop
    execute format('alter table %s add constraint %I foreign key (created_by) references core.app_user (id) on delete restrict',
                   t.tbl, t.relname || '_created_by_fk');
  end loop;
end $$;

-- -----------------------------------------------------------------------------
-- Every foreign key gets an index (convention). Skips FKs already covered by
-- the leading columns of an existing index.
-- -----------------------------------------------------------------------------
do $$
declare
  fk record;
  cols text;
begin
  for fk in
    select con.conrelid::regclass as tbl, con.conname, con.conkey, c.relname
      from pg_constraint con
      join pg_class c on c.oid = con.conrelid
      join pg_namespace n on n.oid = c.relnamespace
     where con.contype = 'f'
       and n.nspname in ('core','academic','assessment','intake','grading','attainment','platform')
       and not c.relispartition
       and con.conparentid = 0
  loop
    continue when exists (
      select 1 from pg_index i
       where i.indrelid = fk.tbl
         and (i.indkey::int2[])[0:cardinality(fk.conkey) - 1] @> fk.conkey
         and (i.indkey::int2[])[0:cardinality(fk.conkey) - 1] <@ fk.conkey);
    select string_agg(quote_ident(a.attname), ', ' order by k.ord) into cols
      from unnest(fk.conkey) with ordinality k(attnum, ord)
      join pg_attribute a on a.attrelid = fk.tbl and a.attnum = k.attnum;
    execute format('create index %I on %s (%s)', left(fk.conname, 59) || '_idx', fk.tbl, cols);
  end loop;
end $$;

-- -----------------------------------------------------------------------------
-- Maintenance functions (run as the owner by pg_cron, or by the job runner's
-- `maintenance` job type through bs_worker).
-- -----------------------------------------------------------------------------

-- Hourly: purge expired idempotency keys.
create or replace function platform.purge_idempotency_keys() returns integer
language plpgsql security definer set search_path = '' as $$
declare n int;
begin
  delete from platform.idempotency_key where expires_at < now();
  get diagnostics n = row_count;
  return n;
end $$;

-- Nightly: set retain_until on scan/page/crop blobs of published exams from
-- each institution's retention_months; expire 24h exports. Returns the blobs
-- the worker must now delete from object storage (it then sets deleted_at).
create or replace function platform.retention_due(p_limit int default 1000)
returns table (blob_id uuid, institution_id uuid, bucket text, object_key text)
language plpgsql security definer set search_path = '' as $$
begin
  update platform.export_file set status = 'expired'
   where status = 'ready' and expires_at < now();

  -- stamp retain_until for scan material of published exams that lack one
  update platform.blob b
     set retain_until = (e.published_at + make_interval(months => (i.settings->>'retention_months')::int))::date
    from intake.upload_batch ub
    join assessment.exam e   on e.id = ub.exam_id
    join core.institution i  on i.id = e.institution_id
   where b.id = ub.blob_id and e.state = 'published' and b.retain_until is null;

  update platform.blob b
     set retain_until = (e.published_at + make_interval(months => (i.settings->>'retention_months')::int))::date
    from intake.page p
    join intake.upload_batch ub on ub.id = p.upload_batch_id
    join assessment.exam e      on e.id = ub.exam_id
    join core.institution i     on i.id = e.institution_id
   where b.id = p.image_blob_id and e.state = 'published' and b.retain_until is null;

  update platform.blob b
     set retain_until = (e.published_at + make_interval(months => (i.settings->>'retention_months')::int))::date
    from intake.answer a
    join intake.script s       on s.id = a.script_id
    join assessment.exam e     on e.id = s.exam_id
    join core.institution i    on i.id = e.institution_id
   where b.id = any (a.crop_blob_ids) and e.state = 'published' and b.retain_until is null;

  return query
    select b.id, b.institution_id, b.bucket, b.object_key
      from platform.blob b
     where b.deleted_at is null
       and (b.retain_until < current_date
            or (b.kind = 'export_file' and b.created_at < now() - interval '24 hours'))
     order by b.retain_until nulls first
     limit p_limit;
end $$;

-- Called by the worker after the object is deleted from storage (tombstone).
create or replace function platform.mark_blob_deleted(p_blob_id uuid) returns void
language sql security definer set search_path = '' as $$
  update platform.blob set deleted_at = now() where id = p_blob_id and deleted_at is null
$$;

-- Monthly partitions ahead; drop llm_usage partitions older than 3 years.
create or replace function platform.maintain_partitions() returns void
language plpgsql security definer set search_path = '' as $$
declare
  part record;
begin
  perform platform.ensure_month_partitions('platform.llm_usage', 3);
  perform platform.ensure_month_partitions('platform.audit_event', 3);
  for part in
    select c.oid::regclass as tbl, c.relname
      from pg_inherits i join pg_class c on c.oid = i.inhrelid
     where i.inhparent = 'platform.llm_usage'::regclass
       and c.relname ~ '_y\d{4}m\d{2}$'
  loop
    if to_date(regexp_replace(part.relname, '^.*_y(\d{4})m(\d{2})$', '\1\2'), 'YYYYMM')
       < date_trunc('month', now() - interval '3 years') then
      execute format('alter table platform.llm_usage detach partition %s', part.tbl);
      execute format('drop table %s', part.tbl);
    end if;
  end loop;
  -- audit_event partitions are kept; archive (detach + dump) is an ops runbook step.
end $$;

revoke execute on function platform.purge_idempotency_keys(), platform.retention_due(int),
                           platform.mark_blob_deleted(uuid), platform.maintain_partitions()
  from public, bs_api, bs_reporting;
grant execute on function platform.purge_idempotency_keys(), platform.retention_due(int),
                          platform.mark_blob_deleted(uuid), platform.maintain_partitions(),
                          platform.verify_audit_chain(uuid)
  to bs_worker;

-- -----------------------------------------------------------------------------
-- pg_cron schedules (Supabase: enable the pg_cron extension in the dashboard).
-- The job runner also runs these as `maintenance` jobs, so cron is optional.
-- -----------------------------------------------------------------------------
do $$
begin
  if exists (select 1 from pg_available_extensions where name = 'pg_cron') then
    begin
      create extension if not exists pg_cron;
      perform cron.schedule('bs_purge_idempotency', '7 * * * *',  'select platform.purge_idempotency_keys()');
      perform cron.schedule('bs_partitions',        '15 1 * * *', 'select platform.maintain_partitions()');
      perform cron.schedule('bs_reap_jobs',         '*/5 * * * *', 'select platform.reap_stale_jobs()');
    exception when others then
      raise notice 'pg_cron not scheduled (%): run maintenance from the job runner', sqlerrm;
    end;
  end if;
end $$;

-- -----------------------------------------------------------------------------
-- Supabase Storage: one private bucket; objects are keyed institution_id/...
-- and served only through short-lived signed URLs minted by the API.
-- -----------------------------------------------------------------------------
do $$
begin
  if exists (select 1 from information_schema.tables where table_schema = 'storage' and table_name = 'buckets') then
    insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
    values ('bluescholar', 'bluescholar', false, 52428800,
            array['application/pdf','image/webp','image/png','image/jpeg',
                  'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet','text/csv'])
    on conflict (id) do nothing;
  end if;
end $$;
