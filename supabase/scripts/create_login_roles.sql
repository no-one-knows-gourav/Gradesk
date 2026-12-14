-- Run once per environment (NOT a migration: it carries passwords).
--   psql "$SUPABASE_DB_URL" -v api_pw=... -v worker_pw=... -v reporting_pw=... -f supabase/scripts/create_login_roles.sql
-- Login users inherit the group roles created in 0001; none has BYPASSRLS.
create role bs_api_login       login password :'api_pw'       in role bs_api       nobypassrls;
create role bs_worker_login    login password :'worker_pw'    in role bs_worker    nobypassrls;
create role bs_reporting_login login password :'reporting_pw' in role bs_reporting nobypassrls;
-- bs_auditor is granted to a named support user only during an incident, e.g.
--   grant bs_auditor to support_jane;  ... revoke bs_auditor from support_jane;
