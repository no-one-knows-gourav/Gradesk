-- =============================================================================
-- 0011 Row-level security and grants ("Access model" + "Permission matrix").
--
--   1. Every table: RLS enabled AND forced, permissive `tenant` policy.
--   2. Table grants per DB role (bs_api, bs_worker, bs_reporting, bs_auditor).
--   3. Restrictive policies for bs_api / bs_reporting: offering scope, role
--      gates for reads, role gates for writes. bs_worker gets tenant scope only
--      (it sets the tenant from the claimed job row).
--   Role-scoped policies target bs_api/bs_reporting, never the owner, so the
--   SECURITY DEFINER helpers (owner) see only the tenant policy and never recurse.
-- =============================================================================

create or replace function app.has_any_role(roles app.app_role[]) returns boolean
language sql stable security definer set search_path = '' as $$
  select exists (select 1 from unnest(roles) r where app.has_role(r))
$$;

-- -----------------------------------------------------------------------------
-- 1. Enable + force RLS, tenant policy on every BlueScholar table.
-- -----------------------------------------------------------------------------
do $$
declare t record;
begin
  for t in
    select c.oid::regclass as tbl, n.nspname, c.relname
      from pg_class c join pg_namespace n on n.oid = c.relnamespace
     where n.nspname in ('core','academic','assessment','intake','grading','attainment','platform')
       and c.relkind in ('r','p') and not c.relispartition
  loop
    execute format('alter table %s enable row level security', t.tbl);
    execute format('alter table %s force row level security', t.tbl);
    if t.nspname = 'core' and t.relname = 'institution' then
      execute format('create policy tenant on %s using (id = app.tenant()) with check (id = app.tenant())', t.tbl);
    else
      execute format('create policy tenant on %s using (institution_id = app.tenant()) '
                     'with check (institution_id = app.tenant())', t.tbl);
    end if;
    execute format('revoke all on %s from public', t.tbl);
    if exists (select 1 from pg_roles where rolname = 'anon') then
      execute format('revoke all on %s from anon, authenticated', t.tbl);
    end if;
    if exists (select 1 from pg_roles where rolname = 'service_role') then
      execute format('revoke all on %s from service_role', t.tbl);
    end if;
  end loop;
end $$;

-- -----------------------------------------------------------------------------
-- 2. Grants. S/I/U/D per role; matches the permission matrix (the union of
--    what any user role may do goes to bs_api, then RLS narrows it).
-- -----------------------------------------------------------------------------
do $$
declare
  r record;
  p text;
  privs constant jsonb := '{"S":"select","I":"insert","U":"update","D":"delete"}';
begin
  for r in select * from (values
    --  table                              bs_api   bs_worker
    ('core.institution',                  'SU',    'S'),
    ('core.institution_domain',           'SIU',   'S'),
    ('core.department',                   'SIU',   'S'),
    ('core.app_user',                     'SIU',   ''),
    ('core.user_role',                    'SID',   ''),
    ('core.invitation',                   'SIU',   ''),
    ('academic.program',                  'SIU',   'S'),
    ('academic.outcome',                  'SIU',   'S'),
    ('academic.course',                   'SIU',   'S'),
    ('academic.course_outcome',           'SIU',   'S'),
    ('academic.matrix_version',           'SIU',   'S'),
    ('academic.co_po_map',                'SIUD',  'S'),
    ('academic.academic_term',            'SIU',   'S'),
    ('academic.offering',                 'SIU',   'S'),
    ('academic.offering_faculty',         'SIUD',  'S'),
    ('academic.student',                  'SIU',   'S'),
    ('academic.enrolment',                'SIU',   'S'),
    ('academic.import_profile',           'SIU',   'S'),
    ('academic.import_job',               'SIU',   'SIU'),
    ('assessment.exam',                   'SIU',   'SU'),
    ('assessment.choice_group',           'SIUD',  'SIU'),
    ('assessment.question',               'SIUD',  'SIU'),
    ('assessment.question_co',            'SIUD',  'S'),
    ('assessment.rubric',                 'SIU',   'SI'),
    ('assessment.rubric_anchor',          'SIUD',  'S'),
    ('assessment.cover_sheet',            'SIU',   'SIU'),
    ('intake.upload_batch',               'SIU',   'SIU'),
    ('intake.script',                     'SIU',   'SIU'),
    ('intake.page',                       'SIU',   'SIU'),
    ('intake.answer',                     'SU',    'SIU'),
    ('intake.intake_exception',           'SIU',   'SIU'),
    ('grading.grading_run',               'SIU',   'SU'),
    ('grading.grade_suggestion',          'S',     'SI'),
    ('grading.ai_verdict',                'S',     'SIU'),
    ('grading.final_mark',                'SIU',   ''),
    ('grading.calibration_grade',         'SIU',   ''),
    ('grading.external_mark',             'SIUD',  'SIU'),
    ('attainment.attainment_config',      'SIU',   'S'),
    ('attainment.indirect_attainment',    'SIUD',  'S'),
    ('attainment.snapshot',               'S',     'SIU'),
    ('attainment.co_result',              'S',     'SI'),
    ('attainment.po_result',              'S',     'SI'),
    ('attainment.co_action',              'SIUD',  'S'),
    ('platform.blob',                     'SIU',   'SIU'),
    ('platform.llm_credential',           'IU',    'SU'),   -- api SELECT is column-level below
    ('platform.llm_price',                'SIU',   'S'),
    ('platform.usage_budget',             'SIU',   'S'),
    ('platform.llm_usage',                'S',     'SI'),
    ('platform.job',                      'SIU',   'SU'),
    ('platform.export_file',              'SIU',   'SIU'),
    ('platform.audit_event',              'SI',    'SI'),
    ('platform.idempotency_key',          'SIUD',  'D')
  ) v(tbl, api, worker)
  loop
    foreach p in array regexp_split_to_array(r.api, '') loop
      continue when p = '';
      execute format('grant %s on %s to bs_api', privs ->> p, r.tbl);
    end loop;
    foreach p in array regexp_split_to_array(r.worker, '') loop
      continue when p = '';
      execute format('grant %s on %s to bs_worker', privs ->> p, r.tbl);
    end loop;
    if r.tbl not in ('platform.llm_credential','platform.idempotency_key') then
      execute format('grant select on %s to bs_reporting', r.tbl);
    end if;
  end loop;
end $$;

-- BYOK: key material is never readable by the API or reporting roles.
grant select (id, institution_id, provider, default_model, key_last4, status, validated_at,
              created_at, created_by, updated_at, row_version)
  on platform.llm_credential to bs_api, bs_reporting;
-- Workers may only flip status/validated_at (401 -> invalid), not rewrite keys.
revoke update on platform.llm_credential from bs_worker;
grant update (status, validated_at) on platform.llm_credential to bs_worker;

-- Views
grant select on core.user_directory, grading.calibration_agreement to bs_api, bs_reporting;

-- Identity sequence for audit_event
grant usage on all sequences in schema platform to bs_api, bs_worker;

-- bs_auditor: non-PII operational tables only (time-boxed membership granted by ops).
grant select on platform.job, platform.llm_usage, platform.audit_event,
                grading.grading_run, assessment.exam, intake.intake_exception
  to bs_auditor;

-- -----------------------------------------------------------------------------
-- 3a. Offering scope (restrictive) on every table carrying offering_id.
-- -----------------------------------------------------------------------------
do $$
declare t record;
begin
  for t in
    select c.oid::regclass as tbl, (a.attnotnull) as required
      from pg_class c
      join pg_namespace n on n.oid = c.relnamespace
      join pg_attribute a on a.attrelid = c.oid and a.attname = 'offering_id' and not a.attisdropped
     where n.nspname in ('academic','assessment','intake','grading','attainment','platform')
       and c.relkind in ('r','p') and not c.relispartition
       and c.oid <> 'attainment.attainment_config'::regclass   -- program-level; scoped below
  loop
    execute format(
      'create policy offering_scope on %s as restrictive to bs_api, bs_reporting '
      'using (%s app.can_access_offering(offering_id)) with check (%s app.can_access_offering(offering_id))',
      t.tbl,
      case when t.required then '' else 'offering_id is null or' end,
      case when t.required then '' else 'offering_id is null or' end);
  end loop;
end $$;

create policy offering_scope on academic.offering as restrictive to bs_api, bs_reporting
  using (app.has_any_role('{college_admin,exam_cell}') or app.can_access_offering(id))
  with check (app.has_any_role('{college_admin}') or app.can_access_program(
    (select c.program_id from academic.course c where c.id = course_id)));

-- -----------------------------------------------------------------------------
-- 3b. Helpers that create restrictive role policies.
-- -----------------------------------------------------------------------------
create or replace function app.policy_read_roles(tbl regclass, roles app.app_role[], extra text default null)
returns void language plpgsql as $$
begin
  execute format('create policy read_roles on %s as restrictive for select to bs_api, bs_reporting using (%s)',
                 tbl, format('app.has_any_role(%L)', roles) || coalesce(' or (' || extra || ')', ''));
end $$;

create or replace function app.policy_write_roles(tbl regclass, roles app.app_role[], extra text default null)
returns void language plpgsql as $$
declare cond text := format('app.has_any_role(%L)', roles) || coalesce(' and (' || extra || ')', '');
begin
  execute format('create policy write_ins on %s as restrictive for insert to bs_api with check (%s)', tbl, cond);
  execute format('create policy write_upd on %s as restrictive for update to bs_api using (%s) with check (%s)', tbl, cond, cond);
  execute format('create policy write_del on %s as restrictive for delete to bs_api using (%s)', tbl, cond);
end $$;

-- -----------------------------------------------------------------------------
-- 3c. Role policies, table by table (see "Permission matrix").
-- -----------------------------------------------------------------------------
-- core
select app.policy_write_roles('core.institution',        '{college_admin}');
select app.policy_write_roles('core.institution_domain', '{college_admin}');
select app.policy_write_roles('core.department',         '{college_admin}');
select app.policy_write_roles('core.app_user',           '{college_admin}');
select app.policy_write_roles('core.user_role',          '{college_admin}');
select app.policy_write_roles('core.invitation',         '{college_admin}');
-- Staff see themselves; coordinators see staff (needed to assign faculty); admins see all.
select app.policy_read_roles('core.app_user',   '{college_admin,program_coordinator}', 'id = app.uid()');
select app.policy_read_roles('core.user_role',  '{college_admin,program_coordinator}', 'user_id = app.uid()');
select app.policy_read_roles('core.invitation', '{college_admin}');

-- academic: program-level configuration
select app.policy_write_roles('academic.program', '{college_admin}');
select app.policy_write_roles('academic.outcome', '{college_admin,program_coordinator}', 'app.can_access_program(program_id)');
select app.policy_write_roles('academic.course',  '{college_admin,program_coordinator}', 'app.can_access_program(program_id)');
select app.policy_write_roles('academic.course_outcome', '{college_admin,program_coordinator}',
  'app.can_access_program((select c.program_id from academic.course c where c.id = course_id))');
-- Matrix: coordinators of the program only (admin reads).
select app.policy_write_roles('academic.matrix_version', '{program_coordinator}', 'app.can_access_program(program_id)');
select app.policy_write_roles('academic.co_po_map', '{program_coordinator}',
  'app.can_access_program((select mv.program_id from academic.matrix_version mv where mv.id = matrix_version_id))');
select app.policy_read_roles('academic.matrix_version', '{college_admin,program_coordinator,faculty}');
select app.policy_read_roles('academic.co_po_map',      '{college_admin,program_coordinator,faculty}');
select app.policy_write_roles('academic.academic_term', '{college_admin,program_coordinator}');
select app.policy_write_roles('academic.offering_faculty', '{college_admin,program_coordinator}');
-- Students: admin, coordinators (own program), exam cell write; faculty read enrolled students.
select app.policy_write_roles('academic.student', '{college_admin,program_coordinator,exam_cell}',
  'not app.has_role(''program_coordinator'') or app.has_any_role(''{college_admin,exam_cell}'') or app.can_access_program(program_id)');
select app.policy_read_roles('academic.student', '{college_admin,exam_cell}',
  '(app.has_role(''program_coordinator'') and app.can_access_program(program_id)) or exists (
     select 1 from academic.enrolment e where e.student_id = id and app.can_access_offering(e.offering_id))');
select app.policy_write_roles('academic.enrolment', '{college_admin,program_coordinator,exam_cell}');
select app.policy_write_roles('academic.import_profile', '{college_admin,program_coordinator,exam_cell}');
select app.policy_write_roles('academic.import_job', '{college_admin,program_coordinator,exam_cell,faculty}',
  'app.has_any_role(''{college_admin,program_coordinator}'') or kind in (''roster'') and app.has_role(''exam_cell'') '
  'or kind = ''external_marks'' and app.has_role(''faculty'')');

-- assessment
select app.policy_write_roles('assessment.exam',         '{program_coordinator,faculty}');
select app.policy_write_roles('assessment.choice_group', '{program_coordinator,faculty}');
select app.policy_write_roles('assessment.question',     '{program_coordinator,faculty}');
select app.policy_write_roles('assessment.question_co',  '{program_coordinator,faculty}');
select app.policy_write_roles('assessment.rubric',        '{faculty}');
select app.policy_write_roles('assessment.rubric_anchor', '{faculty}');
select app.policy_read_roles('assessment.rubric',        '{college_admin,program_coordinator,faculty}');
select app.policy_read_roles('assessment.rubric_anchor', '{college_admin,program_coordinator,faculty}');
select app.policy_write_roles('assessment.cover_sheet', '{exam_cell}');

-- intake: exam cell operates; faculty may mark a script absent.
select app.policy_write_roles('intake.upload_batch',     '{exam_cell}');
select app.policy_write_roles('intake.script',           '{exam_cell,faculty}');
select app.policy_write_roles('intake.page',             '{exam_cell}');
select app.policy_write_roles('intake.intake_exception', '{exam_cell}');
select app.policy_write_roles('intake.answer',           '{faculty,program_coordinator}');

-- grading: exam cell never sees marks; admin reads only.
select app.policy_read_roles('grading.grading_run',       '{college_admin,program_coordinator,faculty}');
select app.policy_read_roles('grading.grade_suggestion',  '{college_admin,program_coordinator,faculty}');
select app.policy_read_roles('grading.ai_verdict',        '{college_admin,program_coordinator,faculty}');
select app.policy_read_roles('grading.final_mark',        '{college_admin,program_coordinator,faculty}');
select app.policy_read_roles('grading.calibration_grade', '{college_admin,program_coordinator,faculty}');
select app.policy_read_roles('grading.external_mark',     '{college_admin,program_coordinator,faculty}');
select app.policy_write_roles('grading.grading_run',       '{program_coordinator,faculty}');
select app.policy_write_roles('grading.final_mark',        '{program_coordinator,faculty}');
select app.policy_write_roles('grading.calibration_grade', '{program_coordinator,faculty}');
select app.policy_write_roles('grading.external_mark',     '{program_coordinator,faculty}');

-- attainment
create policy offering_scope on attainment.attainment_config as restrictive to bs_api, bs_reporting
  using (offering_id is null or app.can_access_offering(offering_id))
  with check (offering_id is null or app.can_access_offering(offering_id));
select app.policy_read_roles('attainment.attainment_config',   '{college_admin,program_coordinator,faculty}');
select app.policy_write_roles('attainment.attainment_config',  '{program_coordinator}', 'app.can_access_program(program_id)');
select app.policy_read_roles('attainment.indirect_attainment', '{college_admin,program_coordinator,faculty}');
select app.policy_write_roles('attainment.indirect_attainment','{program_coordinator,faculty}');
select app.policy_read_roles('attainment.co_action',           '{college_admin,program_coordinator,faculty}');
select app.policy_write_roles('attainment.co_action',          '{program_coordinator,faculty}');
select app.policy_read_roles('attainment.snapshot',            '{college_admin,program_coordinator,faculty}');
select app.policy_read_roles('attainment.co_result',           '{college_admin,program_coordinator,faculty}');
select app.policy_read_roles('attainment.po_result',           '{college_admin,program_coordinator,faculty}');

-- platform
select app.policy_write_roles('platform.llm_credential', '{college_admin}');
select app.policy_write_roles('platform.llm_price',      '{college_admin}');
select app.policy_write_roles('platform.usage_budget',   '{college_admin}');
select app.policy_read_roles('platform.llm_credential',  '{college_admin}');
select app.policy_read_roles('platform.llm_price',       '{college_admin,program_coordinator}');
select app.policy_read_roles('platform.usage_budget',    '{college_admin,program_coordinator}');
select app.policy_read_roles('platform.llm_usage',       '{college_admin,program_coordinator}',
  'app.has_role(''faculty'') and exam_id in (select e.id from assessment.exam e)');   -- exam is RLS-filtered
select app.policy_read_roles('platform.job',             '{college_admin}', 'created_by = app.uid()');
select app.policy_read_roles('platform.export_file',     '{college_admin,program_coordinator,faculty}');
select app.policy_write_roles('platform.export_file',    '{college_admin,program_coordinator,faculty}');
select app.policy_read_roles('platform.audit_event',     '{college_admin,program_coordinator}',
  'actor_user_id = app.uid()');
-- idempotency keys belong to the caller
create policy own_keys on platform.idempotency_key as restrictive to bs_api
  using (user_id = app.uid()) with check (user_id = app.uid());

-- Blob rows: readable when the caller can read a row that owns them is checked
-- by the API before signing; at row level, PII blobs are hidden from roles
-- that never see scans (none today) — tenant scope only.

-- -----------------------------------------------------------------------------
-- 4. Function execute grants. Revoke PUBLIC, then grant what runtime roles call
--    directly or through triggers. Owner-only: add_standard_columns,
--    ensure_month_partitions, policy_* helpers.
-- -----------------------------------------------------------------------------
do $$
declare s text;
begin
  foreach s in array array['app','core','academic','assessment','intake','grading','attainment','platform'] loop
    execute format('revoke execute on all functions in schema %I from public', s);
    execute format('grant execute on all functions in schema %I to bs_api, bs_worker, bs_reporting', s);
  end loop;
end $$;
revoke execute on function app.add_standard_columns(regclass, boolean, boolean) from bs_api, bs_worker, bs_reporting;
revoke execute on function platform.ensure_month_partitions(regclass, int, int)  from bs_api, bs_worker, bs_reporting;
revoke execute on function app.policy_read_roles(regclass, app.app_role[], text)  from bs_api, bs_worker, bs_reporting;
revoke execute on function app.policy_write_roles(regclass, app.app_role[], text) from bs_api, bs_worker, bs_reporting;
revoke execute on function platform.verify_audit_chain(uuid) from bs_api, bs_reporting;
grant execute on function app.tenant(), app.uid(), app.has_role(app.app_role), app.has_any_role(app.app_role[]),
                          app.can_access_offering(uuid), app.can_access_program(uuid)
  to bs_auditor, bs_definer;
