#!/usr/bin/env bash
# Apply every migration + seed to a fresh database and run the SQL tests.
# Usage: DATABASE_URL=postgres://postgres@localhost:54329/bs_test supabase/scripts/db_test.sh
# The database must be empty. On a plain Postgres (CI service container), the
# script first creates the stubs Supabase normally provides (auth.users, roles).
set -euo pipefail
cd "$(dirname "$0")/.."
: "${DATABASE_URL:?set DATABASE_URL}"
PSQL=(psql "$DATABASE_URL" -X -q -v ON_ERROR_STOP=1 -o /dev/null)

if [[ "$(psql "$DATABASE_URL" -X -Atc "select to_regclass('auth.users') is null")" == "t" ]]; then
  "${PSQL[@]}" <<'SQL'
do $$ begin
  if not exists (select 1 from pg_roles where rolname = 'anon') then create role anon nologin; end if;
  if not exists (select 1 from pg_roles where rolname = 'authenticated') then create role authenticated nologin; end if;
  if not exists (select 1 from pg_roles where rolname = 'service_role') then create role service_role nologin; end if;
end $$;
create schema if not exists auth;
create table if not exists auth.users (id uuid primary key, email text);
SQL
fi

for f in migrations/*.sql; do echo "migrate $f"; "${PSQL[@]}" -f "$f"; done
echo "seed"; "${PSQL[@]}" -f seed.sql

args=()
for f in tests/*.sql; do args+=(-f "$f"); done
psql "$DATABASE_URL" -X -q -v ON_ERROR_STOP=1 -o /dev/null "${args[@]}" 2>&1 | sed 's/^psql:[^ ]* NOTICE:  //'
echo "all database tests passed"
