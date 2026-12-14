-- Test helpers, created in pg_temp so they vanish with the session.
-- login(): emulate the API's per-transaction context, then drop to the DB role.
create function pg_temp.login(p_tenant uuid, p_user uuid, p_roles text, p_db_role text default 'bs_api')
returns void language plpgsql as $$
begin
  execute 'reset role';
  perform set_config('app.institution_id', coalesce(p_tenant::text, ''), false),
          set_config('app.user_id',        coalesce(p_user::text, ''), false),
          set_config('app.roles',          coalesce(p_roles, ''), false);
  execute format('set role %I', p_db_role);
end $$;

-- expect_error(): run a statement and require it to fail with a matching message.
create function pg_temp.expect_error(p_sql text, p_pattern text) returns void language plpgsql as $$
begin
  begin
    execute p_sql;
  exception when others then
    if sqlerrm !~* p_pattern then
      raise exception 'expected error /%/ but got: %', p_pattern, sqlerrm;
    end if;
    return;
  end;
  raise exception 'expected error /%/ but statement succeeded: %', p_pattern, p_sql;
end $$;

create function pg_temp.check(p_ok boolean, p_msg text) returns void language plpgsql as $$
begin
  if not coalesce(p_ok, false) then raise exception 'FAILED: %', p_msg; end if;
  raise notice 'ok - %', p_msg;
end $$;
grant execute on all functions in schema pg_temp to public;
