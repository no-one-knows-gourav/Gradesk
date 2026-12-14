-- =============================================================================
-- 0014 Helpers the API needs before a tenant is known, beyond resolve_caller:
--   core.resolve_user(user_id) — dev/CLI sign-in (X-Dev-User header, only when
--   DEV_AUTH=true in the API) and internal service calls.
-- Same contract as core.resolve_caller; owned by bs_definer.
-- =============================================================================

create or replace function core.resolve_user(p_user_id uuid)
returns table (user_id uuid, institution_id uuid, roles text, status core.user_status,
               institution_status core.institution_status)
language sql stable security definer set search_path = '' as $$
  select u.id, u.institution_id,
         (select string_agg(distinct ur.role::text, ',') from core.user_role ur where ur.user_id = u.id),
         u.status, i.status
    from core.app_user u join core.institution i on i.id = u.institution_id
   where u.id = p_user_id
$$;
alter function core.resolve_user(uuid) owner to bs_definer;
revoke execute on function core.resolve_user(uuid) from public, bs_worker, bs_reporting;
grant execute on function core.resolve_user(uuid) to bs_api;

-- -----------------------------------------------------------------------------
-- Non-secret LLM settings readable by every staff role (faculty start grading
-- and see the estimate, but llm_credential / llm_price / usage_budget rows are
-- admin-only). Views run as their owner, so only the tenant policy applies;
-- key material is never selected.
-- -----------------------------------------------------------------------------
create view platform.active_llm_model with (security_barrier) as
  select id as credential_id, institution_id, provider, default_model, key_last4, validated_at
    from platform.llm_credential where status = 'active';

create view platform.current_llm_price with (security_barrier) as
  select distinct on (provider, model) institution_id, provider, model, input_per_mtok_inr, output_per_mtok_inr,
         effective_from
    from platform.llm_price
   where effective_from <= current_date and archived_at is null
   order by provider, model, effective_from desc;

create view platform.budget_status with (security_barrier) as
  select i.id as institution_id, b.monthly_cap_inr, coalesce(b.alert_pct, 80) as alert_pct,
         coalesce((select sum(u.cost_inr) from platform.llm_usage u
                    where u.institution_id = i.id and u.created_at >= date_trunc('month', now())), 0) as month_spent_inr
    from core.institution i left join platform.usage_budget b on b.institution_id = i.id;

grant select on platform.active_llm_model, platform.current_llm_price, platform.budget_status
  to bs_api, bs_worker, bs_reporting;

-- The extract_paper job writes the AI draft question tree (step 02), which
-- replaces CO tags and choice groups of a draft paper.
grant insert, delete on assessment.question_co to bs_worker;
grant delete on assessment.choice_group to bs_worker;

-- compute_attainment clears the "newer matrix activated" flag after recomputing.
grant update (needs_recompute) on academic.offering to bs_worker;
