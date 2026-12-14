-- =============================================================================
-- 0012 Functions that must run before a tenant is known: sign-in resolution,
-- SSO domain lookup, invitation acceptance, and the job queue (claim,
-- complete, reap). They are SECURITY DEFINER and owned by bs_definer, which
-- has narrow permissive policies on exactly the tables it touches.
-- =============================================================================

do $$ begin execute format('grant bs_definer to %I', current_user); end $$;

grant select, update          on core.app_user, core.invitation to bs_definer;
grant select, insert          on core.user_role to bs_definer;
grant insert                  on core.app_user to bs_definer;
grant select                  on core.institution, core.institution_domain to bs_definer;
grant select, update          on platform.job to bs_definer;

create policy definer_access on core.institution        to bs_definer using (true) with check (true);
create policy definer_access on core.institution_domain to bs_definer using (true) with check (true);
create policy definer_access on core.app_user           to bs_definer using (true) with check (true);
create policy definer_access on core.user_role          to bs_definer using (true) with check (true);
create policy definer_access on core.invitation         to bs_definer using (true) with check (true);
create policy definer_access on platform.job            to bs_definer using (true) with check (true);
-- audit triggers on app_user / user_role / invitation run as bs_definer here
grant execute on function platform.write_audit(text, text, uuid, jsonb, jsonb, text, uuid) to bs_definer;

-- -----------------------------------------------------------------------------
-- core.resolve_caller(auth_user_id, email)
-- Called by the API on every request after verifying the Supabase JWT. Links
-- auth_user_id on first sign-in (matching an invited/active user by email in a
-- verified-domain or invited tenant). Returns the context to SET LOCAL.
-- -----------------------------------------------------------------------------
create or replace function core.resolve_caller(p_auth_user_id uuid, p_email citext)
returns table (user_id uuid, institution_id uuid, roles text, status core.user_status,
               institution_status core.institution_status)
language plpgsql security definer set search_path = '' as $$
#variable_conflict use_column
declare
  v_user core.app_user;
begin
  select * into v_user from core.app_user u where u.auth_user_id = p_auth_user_id;

  if not found then
    -- first sign-in: exactly one non-disabled, unlinked account with this email
    select * into v_user from core.app_user u
     where u.email = p_email and u.auth_user_id is null and u.status <> 'disabled';
    if not found then return; end if;
    if (select count(*) from core.app_user u
         where u.email = p_email and u.auth_user_id is null and u.status <> 'disabled') > 1 then
      raise exception 'email % is invited by several colleges; accept a specific invitation', p_email;
    end if;
    update core.app_user u set auth_user_id = p_auth_user_id, status = 'active'
     where u.id = v_user.id returning * into v_user;
  end if;

  update core.app_user u set last_seen_at = now()
   where u.id = v_user.id and (u.last_seen_at is null or u.last_seen_at < now() - interval '1 hour');

  return query
    select v_user.id, v_user.institution_id,
           (select string_agg(distinct ur.role::text, ',') from core.user_role ur where ur.user_id = v_user.id),
           v_user.status, i.status
      from core.institution i where i.id = v_user.institution_id;
end $$;

-- SSO: which tenant owns this email domain (verified domains only).
create or replace function core.lookup_domain(p_domain citext)
returns table (institution_id uuid, sso_provider core.sso_provider, default_role app.app_role)
language sql stable security definer set search_path = '' as $$
  select d.institution_id, d.sso_provider, d.default_role
    from core.institution_domain d
   where d.domain = p_domain and d.verified_at is not null and d.archived_at is null
$$;

-- Accept an invitation by token hash: creates the app_user and role grants.
create or replace function core.accept_invitation(
  p_token_hash bytea, p_auth_user_id uuid, p_full_name text)
returns uuid language plpgsql security definer set search_path = '' as $$
declare
  v_inv  core.invitation;
  v_user uuid;
  r      app.app_role;
begin
  select * into v_inv from core.invitation
   where token_hash = p_token_hash and accepted_at is null and expires_at > now()
   for update;
  if not found then
    raise exception 'invitation is invalid or expired' using errcode = 'no_data_found';
  end if;

  -- the trigger fills institution_id/created_by from context, so set it explicitly
  perform set_config('app.institution_id', v_inv.institution_id::text, true);

  insert into core.app_user (institution_id, auth_user_id, email, full_name, status, created_by)
  values (v_inv.institution_id, p_auth_user_id, v_inv.email, p_full_name, 'active', v_inv.created_by)
  on conflict (institution_id, email) do update
     set auth_user_id = excluded.auth_user_id, status = 'active'
  returning id into v_user;

  foreach r in array v_inv.roles loop
    insert into core.user_role (institution_id, user_id, role, program_id, granted_by)
    values (v_inv.institution_id, v_user, r,
            case when r = 'program_coordinator' then v_inv.program_id end, v_inv.created_by)
    on conflict do nothing;
  end loop;

  update core.invitation set accepted_at = now() where id = v_inv.id;
  return v_user;
end $$;

-- -----------------------------------------------------------------------------
-- Job queue. Workers are cross-tenant pollers: claim_jobs() returns rows
-- across institutions; the worker then sets app.institution_id from each
-- claimed row before touching anything else.
-- -----------------------------------------------------------------------------
create or replace function platform.claim_jobs(
  p_worker text, p_types text[] default null, p_limit int default 1)
returns setof platform.job
language sql security definer set search_path = '' as $$
  update platform.job j
     set status = 'running', locked_by = p_worker, locked_at = now(), attempts = j.attempts + 1
   where j.id in (
     select id from platform.job
      where status = 'queued' and run_after <= now()
        and (p_types is null or type = any (p_types))
      order by priority, run_after
      for update skip locked
      limit p_limit)
  returning j.*
$$;

-- Finish a job. On failure, retry with exponential backoff + jitter until
-- max_attempts, then mark failed. Only the worker holding the lease may finish it.
create or replace function platform.finish_job(
  p_job_id uuid, p_worker text, p_ok boolean, p_error text default null,
  p_retryable boolean default true)
returns app.job_status
language plpgsql security definer set search_path = '' as $$
declare
  v_job platform.job;
  v_status app.job_status;
begin
  select * into v_job from platform.job where id = p_job_id for update;
  if v_job.locked_by is distinct from p_worker or v_job.status <> 'running' then
    raise exception 'job % is not leased by %', p_job_id, p_worker using errcode = 'lock_not_available';
  end if;
  if p_ok then
    v_status := 'succeeded';
  elsif p_retryable and v_job.attempts < v_job.max_attempts then
    v_status := 'queued';
  else
    v_status := 'failed';
  end if;
  update platform.job
     set status = v_status,
         locked_by = null, locked_at = null,
         last_error = case when p_ok then null else left(p_error, 4000) end,
         run_after = case when v_status = 'queued'
                          then now() + make_interval(secs => least(600, power(2, v_job.attempts) * 5)
                                                             * (0.75 + random() * 0.5))
                          else run_after end,
         finished_at = case when v_status in ('succeeded','failed') then now() end
   where id = p_job_id;
  return v_status;
end $$;

-- Extend a lease for long jobs (heartbeat).
create or replace function platform.heartbeat_job(p_job_id uuid, p_worker text)
returns boolean language sql security definer set search_path = '' as $$
  update platform.job set locked_at = now()
   where id = p_job_id and locked_by = p_worker and status = 'running'
  returning true
$$;

-- Requeue jobs whose worker died (lease older than p_lease).
create or replace function platform.reap_stale_jobs(p_lease interval default interval '10 minutes')
returns integer language plpgsql security definer set search_path = '' as $$
declare n int;
begin
  update platform.job
     set status = case when attempts < max_attempts then 'queued'::app.job_status else 'failed' end,
         locked_by = null, locked_at = null,
         last_error = coalesce(last_error, '') || ' [lease expired]',
         finished_at = case when attempts >= max_attempts then now() end
   where status = 'running' and locked_at < now() - p_lease;
  get diagnostics n = row_count;
  return n;
end $$;

-- Ownership and execute grants.
alter function core.resolve_caller(uuid, citext)                      owner to bs_definer;
alter function core.lookup_domain(citext)                             owner to bs_definer;
alter function core.accept_invitation(bytea, uuid, text)              owner to bs_definer;
alter function platform.claim_jobs(text, text[], int)                 owner to bs_definer;
alter function platform.finish_job(uuid, text, boolean, text, boolean) owner to bs_definer;
alter function platform.heartbeat_job(uuid, text)                     owner to bs_definer;
alter function platform.reap_stale_jobs(interval)                     owner to bs_definer;

revoke execute on function core.resolve_caller(uuid, citext), core.lookup_domain(citext),
                           core.accept_invitation(bytea, uuid, text),
                           platform.claim_jobs(text, text[], int),
                           platform.finish_job(uuid, text, boolean, text, boolean),
                           platform.heartbeat_job(uuid, text), platform.reap_stale_jobs(interval)
  from public, bs_api, bs_worker, bs_reporting;
grant execute on function core.resolve_caller(uuid, citext), core.lookup_domain(citext),
                          core.accept_invitation(bytea, uuid, text)
  to bs_api;
grant execute on function platform.claim_jobs(text, text[], int),
                          platform.finish_job(uuid, text, boolean, text, boolean),
                          platform.heartbeat_job(uuid, text), platform.reap_stale_jobs(interval)
  to bs_worker;
