-- CI gate: every table in a BlueScholar schema has RLS enabled AND forced and a tenant policy.
select pg_temp.check(not exists (
  select 1 from pg_class c join pg_namespace n on n.oid = c.relnamespace
   where n.nspname in ('core','academic','assessment','intake','grading','attainment','platform')
     and c.relkind in ('r','p') and not c.relispartition
     and (not c.relrowsecurity or not c.relforcerowsecurity
          or not exists (select 1 from pg_policy p where p.polrelid = c.oid and p.polname = 'tenant'))),
  'every table has forced RLS and a tenant policy');

select pg_temp.check(not exists (
  select 1 from information_schema.role_table_grants
   where grantee in ('anon','authenticated','service_role','PUBLIC')
     and table_schema in ('core','academic','assessment','intake','grading','attainment','platform')),
  'Supabase anon/authenticated/service_role have no table grants');

select pg_temp.check(not exists (
  select 1 from pg_roles where rolname like 'bs\_%' and rolname <> 'bs_owner' and rolbypassrls),
  'no runtime role bypasses RLS');

select pg_temp.check(not exists (
  select 1 from information_schema.column_privileges
   where table_schema = 'platform' and table_name = 'llm_credential'
     and privilege_type = 'SELECT' and column_name in ('key_ciphertext','wrapped_dek') and grantee in ('bs_api','bs_reporting','bs_auditor')),
  'BYOK ciphertext is not readable by api/reporting/auditor');
