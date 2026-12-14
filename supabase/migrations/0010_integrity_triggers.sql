-- =============================================================================
-- 0010 Integrity: denormalised offering_id, question tree, exam state machine
-- and lock/publish checks, rubric and matrix immutability, final-mark rules
-- and audit, calibration tolerance, last-admin guard, generic audit triggers.
-- =============================================================================

-- -----------------------------------------------------------------------------
-- Job enqueue helper (idempotent on idempotency_key).
-- -----------------------------------------------------------------------------
create or replace function platform.enqueue_job(
  p_type text, p_payload jsonb, p_idempotency_key text,
  p_priority smallint default 100, p_max_attempts smallint default 3,
  p_run_after timestamptz default now())
returns uuid language plpgsql security definer set search_path = '' as $$
declare v_id uuid;
begin
  insert into platform.job (institution_id, type, payload, idempotency_key, priority, max_attempts, run_after)
  values (app.tenant(), p_type, p_payload, p_idempotency_key, p_priority, p_max_attempts, p_run_after)
  on conflict (idempotency_key) do nothing
  returning id into v_id;
  return v_id;
end $$;

-- -----------------------------------------------------------------------------
-- offering_id: copied from the parent on insert / when the parent FK changes.
-- TG_ARGV[0] = parent table, TG_ARGV[1] = FK column on this table.
-- The composite FKs (institution_id, offering_id, parent_id) then guarantee
-- the copy can never drift.
-- -----------------------------------------------------------------------------
create or replace function app.tg_fill_offering() returns trigger
language plpgsql as $$
declare
  v_parent_id uuid := (to_jsonb(new) ->> tg_argv[1])::uuid;
  v_offering  uuid;
begin
  if v_parent_id is null then return new; end if;
  execute format('select offering_id from %s where id = $1', tg_argv[0]) into v_offering using v_parent_id;
  if v_offering is null then
    raise exception '%: parent % % not found or not visible', tg_table_name, tg_argv[0], v_parent_id
      using errcode = 'foreign_key_violation';
  end if;
  new := jsonb_populate_record(new, jsonb_build_object('offering_id', v_offering));
  return new;
end $$;

do $$
declare
  r record;
begin
  for r in select * from (values
      ('assessment.choice_group',    'assessment.exam',     'exam_id'),
      ('assessment.question',        'assessment.exam',     'exam_id'),
      ('assessment.cover_sheet',     'assessment.exam',     'exam_id'),
      ('assessment.question_co',     'assessment.question', 'question_id'),
      ('assessment.rubric',          'assessment.question', 'question_id'),
      ('assessment.rubric_anchor',   'assessment.rubric',   'rubric_id'),
      ('intake.upload_batch',        'assessment.exam',     'exam_id'),
      ('intake.script',              'assessment.exam',     'exam_id'),
      ('intake.intake_exception',    'assessment.exam',     'exam_id'),
      ('intake.page',                'intake.upload_batch', 'upload_batch_id'),
      ('intake.answer',              'intake.script',       'script_id'),
      ('grading.grading_run',        'assessment.exam',     'exam_id'),
      ('grading.external_mark',      'assessment.exam',     'exam_id'),
      ('grading.grade_suggestion',   'intake.answer',       'answer_id'),
      ('grading.ai_verdict',         'intake.answer',       'answer_id'),
      ('grading.final_mark',         'intake.answer',       'answer_id'),
      ('grading.calibration_grade',  'intake.answer',       'answer_id'),
      ('attainment.co_result',       'attainment.snapshot', 'snapshot_id'),
      ('attainment.po_result',       'attainment.snapshot', 'snapshot_id')
    ) v(tbl, parent, col)
  loop
    execute format(
      'create trigger %I before insert or update of %I on %s for each row execute function app.tg_fill_offering(%L, %L)',
      'a_fill_offering', r.col, r.tbl, r.parent, r.col);
  end loop;
end $$;

-- -----------------------------------------------------------------------------
-- Question tree: is_leaf maintained from children; parents carry no marks.
-- -----------------------------------------------------------------------------
create or replace function assessment.tg_question_leaf() returns trigger
language plpgsql as $$
declare
  p uuid;
begin
  foreach p in array array[
      case when tg_op in ('INSERT','UPDATE') then new.parent_id end,
      case when tg_op in ('UPDATE','DELETE') then old.parent_id end] loop
    continue when p is null;
    update assessment.question q
       set is_leaf   = not exists (select 1 from assessment.question c where c.parent_id = q.id),
           max_marks = case when exists (select 1 from assessment.question c where c.parent_id = q.id)
                            then null else q.max_marks end
     where q.id = p
       and q.is_leaf is distinct from not exists (select 1 from assessment.question c where c.parent_id = q.id);
  end loop;
  return null;
end $$;
create trigger question_leaf after insert or delete or update of parent_id on assessment.question
  for each row execute function assessment.tg_question_leaf();

-- Question tree edits only while the exam is draft / rubric_review.
create or replace function assessment.tg_exam_editable() returns trigger
language plpgsql as $$
declare
  v_row   jsonb := case when tg_op = 'DELETE' then to_jsonb(old) else to_jsonb(new) end;
  v_exam  uuid;
  v_state app.exam_state;
begin
  v_exam := case tg_table_name
              when 'question_co' then (select exam_id from assessment.question
                                        where id = (v_row ->> 'question_id')::uuid)
              else (v_row ->> 'exam_id')::uuid end;
  select state into v_state from assessment.exam where id = v_exam;
  if v_state is not null and v_state not in ('draft','rubric_review') then
    raise exception 'exam % is %: the question paper is locked', v_exam, v_state using errcode = 'check_violation';
  end if;
  return coalesce(new, old);
end $$;
create trigger b_exam_editable before insert or update or delete on assessment.question
  for each row execute function assessment.tg_exam_editable();
create trigger b_exam_editable before insert or update or delete on assessment.choice_group
  for each row execute function assessment.tg_exam_editable();
create trigger b_exam_editable before insert or update or delete on assessment.question_co
  for each row execute function assessment.tg_exam_editable();

-- question_co: the CO must belong to the exam's course.
create or replace function assessment.tg_question_co_course() returns trigger
language plpgsql as $$
begin
  if not exists (
      select 1
        from assessment.question q
        join academic.offering o        on o.id = q.offering_id
        join academic.course_outcome co on co.course_id = o.course_id
       where q.id = new.question_id and co.id = new.course_outcome_id) then
    raise exception 'CO % does not belong to the course of question %', new.course_outcome_id, new.question_id
      using errcode = 'check_violation';
  end if;
  return new;
end $$;
create trigger question_co_course before insert or update on assessment.question_co
  for each row execute function assessment.tg_question_co_course();

-- intake.answer: question must be a leaf.
create or replace function intake.tg_answer_leaf() returns trigger
language plpgsql as $$
begin
  if not coalesce((select is_leaf from assessment.question where id = new.question_id), false) then
    raise exception 'answers attach to leaf questions only (question %)', new.question_id
      using errcode = 'check_violation';
  end if;
  return new;
end $$;
create trigger answer_leaf before insert or update of question_id on intake.answer
  for each row execute function intake.tg_answer_leaf();

-- -----------------------------------------------------------------------------
-- Rubric: total equals the question max and the criteria sum; approved bodies
-- are frozen; only approved -> superseded is allowed afterwards.
-- -----------------------------------------------------------------------------
create or replace function assessment.tg_rubric_rules() returns trigger
language plpgsql as $$
declare
  v_max numeric(6,2);
  v_sum numeric;
begin
  if tg_op = 'UPDATE' and old.status <> 'draft' then
    if new.body is distinct from old.body or new.total_marks <> old.total_marks
       or new.question_id <> old.question_id or new.version <> old.version then
      raise exception 'rubric % is %: create a new version instead', old.id, old.status
        using errcode = 'insufficient_privilege';
    end if;
    if not (old.status = 'approved' and new.status = 'superseded') and new.status <> old.status then
      raise exception 'rubric status % -> % not allowed', old.status, new.status using errcode = 'check_violation';
    end if;
    return new;
  end if;

  select max_marks into v_max from assessment.question where id = new.question_id;
  select coalesce(sum((c->>'marks')::numeric), 0) into v_sum from jsonb_array_elements(new.body->'criteria') c;
  if new.total_marks <> v_max then
    raise exception 'rubric total % must equal question max %', new.total_marks, v_max using errcode = 'check_violation';
  end if;
  if v_sum <> new.total_marks then
    raise exception 'rubric criteria sum to %, expected %', v_sum, new.total_marks using errcode = 'check_violation';
  end if;
  if new.status = 'approved' then
    new.approved_at := coalesce(new.approved_at, now());
    new.approved_by := coalesce(new.approved_by, app.uid());
  end if;
  return new;
end $$;
create trigger rubric_rules before insert or update on assessment.rubric
  for each row execute function assessment.tg_rubric_rules();

-- -----------------------------------------------------------------------------
-- CO-PO matrix: cells editable only while the version is draft, and CO and
-- outcome must belong to the version's program.
-- -----------------------------------------------------------------------------
create or replace function academic.tg_co_po_map_rules() returns trigger
language plpgsql as $$
declare
  v_mv     uuid := coalesce(new.matrix_version_id, old.matrix_version_id);
  v_status academic.matrix_status;
  v_prog   uuid;
begin
  select status, program_id into v_status, v_prog from academic.matrix_version where id = v_mv;
  if v_status <> 'draft' then
    raise exception 'matrix version % is %: cells are frozen', v_mv, v_status using errcode = 'insufficient_privilege';
  end if;
  if tg_op <> 'DELETE' and not exists (
      select 1 from academic.course_outcome co join academic.course c on c.id = co.course_id
       where co.id = new.course_outcome_id and c.program_id = v_prog)
     or tg_op <> 'DELETE' and not exists (
      select 1 from academic.outcome o where o.id = new.outcome_id and o.program_id = v_prog) then
    raise exception 'CO and PO/PSO must belong to program %', v_prog using errcode = 'check_violation';
  end if;
  return coalesce(new, old);
end $$;
create trigger co_po_map_rules before insert or update or delete on academic.co_po_map
  for each row execute function academic.tg_co_po_map_rules();

-- Activate a draft matrix version: supersede the old one and flag offerings
-- pinned to it for review/recompute. Called by the API.
create or replace function academic.activate_matrix_version(p_id uuid) returns void
language plpgsql as $$
declare
  v_prog uuid;
  v_old  uuid;
begin
  select program_id into v_prog from academic.matrix_version where id = p_id and status = 'draft' for update;
  if v_prog is null then
    raise exception 'matrix version % is not a draft', p_id using errcode = 'check_violation';
  end if;
  select id into v_old from academic.matrix_version where program_id = v_prog and status = 'active' for update;
  if v_old is not null then
    update academic.matrix_version set status = 'superseded' where id = v_old;
    update academic.offering set needs_recompute = true where matrix_version_id = v_old;
  end if;
  update academic.matrix_version
     set status = 'active', activated_at = now(), activated_by = app.uid()
   where id = p_id;
  perform platform.write_audit('matrix_version.activate', 'academic.matrix_version', p_id,
                               jsonb_build_object('superseded', v_old), null, null);
end $$;

-- -----------------------------------------------------------------------------
-- Exam state machine, lock checks and publish checks.
-- -----------------------------------------------------------------------------
create or replace function assessment.exam_lock_problems(p_exam_id uuid)
returns table (problem text, detail text) language sql stable as $$
  with e as (select * from assessment.exam where id = p_exam_id),
  leaves as (select q.* from assessment.question q where q.exam_id = p_exam_id and q.is_leaf),
  -- choice-group members (any depth) and the marks under each member
  recursive_members as (
    with recursive t as (
      select q.id, q.id as member_id, q.choice_group_id as cg
        from assessment.question q where q.exam_id = p_exam_id and q.choice_group_id is not null
      union all
      select c.id, t.member_id, t.cg from assessment.question c join t on c.parent_id = t.id
    ) select * from t
  ),
  member_marks as (
    select rm.cg, rm.member_id, sum(l.max_marks) as m
      from recursive_members rm join leaves l on l.id = rm.id
     group by rm.cg, rm.member_id
  ),
  ranked as (
    select mm.*, cg.pick_n,
           row_number() over (partition by mm.cg order by mm.m desc) as rn,
           count(*)     over (partition by mm.cg) as members
      from member_marks mm join assessment.choice_group cg on cg.id = mm.cg
  ),
  expected as (
    select coalesce((select sum(max_marks) from leaves
                      where id not in (select id from recursive_members)), 0)
         + coalesce((select sum(m) from ranked where rn <= pick_n), 0) as total
  )
  select 'leaf_without_marks', label from leaves where max_marks is null
  union all
  select 'leaf_without_co', l.label from leaves l
   where not exists (select 1 from assessment.question_co qc where qc.question_id = l.id)
  union all
  select 'co_weights_not_1', l.label from leaves l
    join assessment.question_co qc on qc.question_id = l.id
   group by l.label having sum(qc.weight) <> 1
  union all
  select 'leaf_without_approved_rubric', l.label from leaves l, e
   where e.grading_mode = 'ai_assisted'
     and not exists (select 1 from assessment.rubric r where r.question_id = l.id and r.status = 'approved')
  union all
  select 'choice_group_pick_n_too_large', cg.label
    from assessment.choice_group cg
   where cg.exam_id = p_exam_id
     and cg.pick_n > (select count(*) from assessment.question q where q.choice_group_id = cg.id)
  union all
  select 'max_marks_mismatch', format('exam %s, questions %s', e.max_marks, x.total)
    from e, expected x where e.max_marks <> x.total
  union all
  select 'no_active_matrix', null from e
    join academic.offering o on o.id = e.offering_id
    join academic.course c   on c.id = o.course_id
   where o.matrix_version_id is null
     and not exists (select 1 from academic.matrix_version mv
                      where mv.program_id = c.program_id and mv.status = 'active')
$$;

create or replace function assessment.tg_exam_state() returns trigger
language plpgsql as $$
declare
  allowed constant jsonb := '{
    "draft":         ["rubric_review","locked"],
    "rubric_review": ["draft","locked"],
    "locked":        ["intake","review","rubric_review","draft"],
    "intake":        ["grading","review"],
    "grading":       ["review"],
    "review":        ["grading","finalised"],
    "finalised":     ["review","published"],
    "published":     []
  }';
  v_problems text;
  v_open int;
begin
  if new.state = old.state then
    return new;
  end if;
  if not (allowed -> old.state::text) ? new.state::text then
    raise exception 'exam state % -> % is not allowed', old.state, new.state using errcode = 'check_violation';
  end if;

  -- Moving back out of locked needs the HoD (program coordinator).
  if old.state = 'locked' and new.state in ('draft','rubric_review')
     and not app.has_role('program_coordinator') then
    raise exception 'only a program coordinator can unlock an exam' using errcode = 'insufficient_privilege';
  end if;

  if new.state = 'locked' then
    if not app.has_role('program_coordinator') then
      raise exception 'only a program coordinator can lock an exam' using errcode = 'insufficient_privilege';
    end if;
    select string_agg(problem || coalesce(' (' || detail || ')', ''), '; ') into v_problems
      from assessment.exam_lock_problems(new.id);
    if v_problems is not null then
      raise exception 'exam cannot be locked: %', v_problems using errcode = 'check_violation';
    end if;
    -- Pin the matrix on the offering (first lock) and copy it to the exam.
    update academic.offering o
       set matrix_version_id = (select mv.id from academic.matrix_version mv
                                  join academic.course c on c.program_id = mv.program_id
                                 where c.id = o.course_id and mv.status = 'active')
     where o.id = new.offering_id and o.matrix_version_id is null;
    select matrix_version_id into new.matrix_version_id from academic.offering where id = new.offering_id;
    new.locked_at := now();
    new.locked_by := app.uid();
  end if;

  if new.state = 'published' then
    if not app.has_role('program_coordinator') then
      raise exception 'only a program coordinator can publish an exam' using errcode = 'insufficient_privilege';
    end if;
    if new.grading_mode <> 'imported' then
      select count(*) into v_open
        from intake.answer a
        join intake.script s on s.id = a.script_id
       where s.exam_id = new.id and not s.is_absent and a.attempted
         and not exists (select 1 from grading.final_mark f where f.answer_id = a.id);
      if v_open > 0 then
        raise exception 'exam cannot be published: % answers have no final mark', v_open
          using errcode = 'check_violation';
      end if;
    end if;
    new.published_at := now();
    new.published_by := app.uid();
  end if;
  return new;
end $$;
create trigger exam_state before update of state on assessment.exam
  for each row execute function assessment.tg_exam_state();

create or replace function assessment.tg_exam_state_after() returns trigger
language plpgsql as $$
begin
  perform platform.write_audit('exam.' || new.state::text, 'assessment.exam', new.id,
                               jsonb_build_object('state', old.state), jsonb_build_object('state', new.state), null);
  if new.state = 'locked' then
    perform platform.enqueue_job('generate_booklets', jsonb_build_object('exam_id', new.id),
                                 'generate_booklets:' || new.id || ':' || txid_current());
  elsif new.state = 'published' then
    perform platform.enqueue_job('compute_attainment',
                                 jsonb_build_object('offering_id', new.offering_id, 'trigger', 'publish'),
                                 'compute_attainment:' || new.offering_id || ':' || txid_current());
  end if;
  return null;
end $$;
create trigger exam_state_after after update of state on assessment.exam
  for each row when (old.state is distinct from new.state)
  execute function assessment.tg_exam_state_after();

-- external_mark only on external exams.
create or replace function grading.tg_external_mark_exam() returns trigger
language plpgsql as $$
begin
  if (select kind from assessment.exam where id = new.exam_id) <> 'external' then
    raise exception 'external marks need an exam of kind external' using errcode = 'check_violation';
  end if;
  return new;
end $$;
create trigger external_mark_exam before insert or update on grading.external_mark
  for each row execute function grading.tg_external_mark_exam();

-- -----------------------------------------------------------------------------
-- final_mark: range check, reason after publish, finaliser from context,
-- audit row + answer state in the same transaction, recompute after publish.
-- -----------------------------------------------------------------------------
create or replace function grading.tg_final_mark_before() returns trigger
language plpgsql as $$
declare
  v_max   numeric(6,2);
  v_state app.exam_state;
begin
  select q.max_marks, e.state into v_max, v_state
    from intake.answer a
    join assessment.question q on q.id = a.question_id
    join assessment.exam e     on e.id = q.exam_id
   where a.id = new.answer_id;
  if new.marks > v_max then
    raise exception 'marks % exceed question max %', new.marks, v_max using errcode = 'check_violation';
  end if;
  if v_state = 'published' then
    if coalesce(trim(new.reason), '') = '' then
      raise exception 'a reason is required to change marks on a published exam' using errcode = 'check_violation';
    end if;
    if not app.has_role('program_coordinator') then
      raise exception 'after publish only a program coordinator can change marks' using errcode = 'insufficient_privilege';
    end if;
  end if;
  if v_state not in ('grading','review','finalised','published') then
    raise exception 'marks cannot be finalised while the exam is %', v_state using errcode = 'check_violation';
  end if;
  if tg_op = 'UPDATE' and new.answer_id <> old.answer_id then
    raise exception 'final_mark.answer_id cannot change' using errcode = 'check_violation';
  end if;
  new.finalised_by := coalesce(app.uid(), new.finalised_by);
  new.finalised_at := now();
  return new;
end $$;
create trigger final_mark_before before insert or update on grading.final_mark
  for each row execute function grading.tg_final_mark_before();

create or replace function grading.tg_final_mark_after() returns trigger
language plpgsql security definer set search_path = '' as $$
declare
  v_state app.exam_state;
  v_action text;
begin
  select e.state into v_state
    from intake.answer a join assessment.question q on q.id = a.question_id
    join assessment.exam e on e.id = q.exam_id where a.id = new.answer_id;

  v_action := case
    when v_state = 'published'     then 'final_mark.post_publish_edit'
    when tg_op = 'INSERT'          then 'final_mark.' || new.source::text
    else 'final_mark.update' end;

  perform platform.write_audit(
    v_action, 'grading.final_mark', new.id,
    case when tg_op = 'UPDATE' then jsonb_build_object('marks', old.marks, 'criteria', old.criteria, 'source', old.source) end,
    jsonb_build_object('marks', new.marks, 'criteria', new.criteria, 'source', new.source, 'answer_id', new.answer_id),
    new.reason);

  update intake.answer set state = 'finalised' where id = new.answer_id and state <> 'finalised';

  if v_state = 'published' then
    perform platform.enqueue_job('compute_attainment',
      jsonb_build_object('offering_id', new.offering_id, 'trigger', 'mark_edit'),
      'compute_attainment:' || new.offering_id || ':' || txid_current());
  end if;
  return null;
end $$;
create trigger final_mark_after after insert or update on grading.final_mark
  for each row execute function grading.tg_final_mark_after();

create trigger final_mark_no_delete before delete on grading.final_mark
  for each row execute function app.tg_forbid_delete();

-- -----------------------------------------------------------------------------
-- calibration_grade.within_tolerance = |faculty - AI| <= max(0.5, 10% of max).
-- -----------------------------------------------------------------------------
create or replace function grading.tg_calibration_tolerance() returns trigger
language plpgsql as $$
declare
  v_max numeric;
  v_ai  numeric;
begin
  select max_marks into v_max from assessment.question where id = new.question_id;
  select suggested_total into v_ai from grading.ai_verdict where id = new.ai_verdict_id;
  if new.faculty_marks > v_max then
    raise exception 'marks % exceed question max %', new.faculty_marks, v_max using errcode = 'check_violation';
  end if;
  new.within_tolerance := case when v_ai is null then null
                               else abs(new.faculty_marks - v_ai) <= greatest(0.5, 0.1 * v_max) end;
  new.graded_by := coalesce(app.uid(), new.graded_by);
  return new;
end $$;
create trigger calibration_tolerance before insert or update on grading.calibration_grade
  for each row execute function grading.tg_calibration_tolerance();

-- Agreement per question: share of High-tier calibration answers within tolerance.
create or replace view grading.calibration_agreement with (security_invoker) as
  select cg.institution_id, cg.offering_id, cg.question_id,
         count(*) filter (where v.tier = 'high')                         as high_n,
         count(*) filter (where v.tier = 'high' and cg.within_tolerance) as high_agree,
         round(100.0 * count(*) filter (where v.tier = 'high' and cg.within_tolerance)
               / nullif(count(*) filter (where v.tier = 'high'), 0), 2) as high_agreement_pct,
         coalesce(100.0 * count(*) filter (where v.tier = 'high' and cg.within_tolerance)
               / nullif(count(*) filter (where v.tier = 'high'), 0), 0) >= 90 as bulk_accept_unlocked
    from grading.calibration_grade cg
    join grading.ai_verdict v on v.id = cg.ai_verdict_id
   group by cg.institution_id, cg.offering_id, cg.question_id;

-- -----------------------------------------------------------------------------
-- attainment.snapshot: only is_current may change after insert.
-- -----------------------------------------------------------------------------
create or replace function attainment.tg_snapshot_frozen() returns trigger
language plpgsql as $$
begin
  if (to_jsonb(new) - array['is_current','updated_at','row_version'])
     is distinct from (to_jsonb(old) - array['is_current','updated_at','row_version']) then
    raise exception 'attainment snapshots are immutable' using errcode = 'insufficient_privilege';
  end if;
  return new;
end $$;
create trigger snapshot_frozen before update on attainment.snapshot
  for each row execute function attainment.tg_snapshot_frozen();
create trigger snapshot_no_delete before delete on attainment.snapshot
  for each row execute function app.tg_forbid_delete();

-- -----------------------------------------------------------------------------
-- core.user_role: never remove the last college_admin.
-- -----------------------------------------------------------------------------
create or replace function core.tg_keep_last_admin() returns trigger
language plpgsql security definer set search_path = '' as $$
begin
  if old.role = 'college_admin' and not exists (
       select 1 from core.user_role ur join core.app_user u on u.id = ur.user_id
        where ur.institution_id = old.institution_id and ur.role = 'college_admin'
          and ur.id <> old.id and u.status = 'active') then
    raise exception 'cannot remove the last college admin' using errcode = 'check_violation';
  end if;
  return old;
end $$;
create trigger keep_last_admin before delete on core.user_role
  for each row execute function core.tg_keep_last_admin();

-- -----------------------------------------------------------------------------
-- Generic audit trigger: changed fields only. TG_ARGV[0] = action prefix,
-- TG_ARGV[1..] = columns never written to the log (secrets).
-- -----------------------------------------------------------------------------
create or replace function platform.tg_audit_row() returns trigger
language plpgsql as $$
declare
  v_old jsonb := case when tg_op <> 'INSERT' then to_jsonb(old) end;
  v_new jsonb := case when tg_op <> 'DELETE' then to_jsonb(new) end;
  v_skip text[] := array['updated_at','row_version','created_at','created_by']
                   || coalesce(tg_argv[1:], '{}'::text[]);
  v_before jsonb := '{}';
  v_after  jsonb := '{}';
  k text;
begin
  for k in select jsonb_object_keys(coalesce(v_new, v_old)) loop
    continue when k = any (v_skip);
    if tg_op = 'UPDATE' and (v_old -> k) is not distinct from (v_new -> k) then continue; end if;
    if v_old is not null then v_before := v_before || jsonb_build_object(k, v_old -> k); end if;
    if v_new is not null then v_after  := v_after  || jsonb_build_object(k, v_new -> k); end if;
  end loop;
  if tg_op = 'UPDATE' and v_after = '{}' then return null; end if;
  perform platform.write_audit(
    tg_argv[0] || '.' || lower(tg_op),
    tg_table_schema || '.' || tg_table_name,
    coalesce(coalesce(v_new, v_old) ->> 'id', coalesce(v_new, v_old) ->> 'offering_id',
             coalesce(v_new, v_old) ->> 'institution_id')::uuid,
    nullif(v_before, '{}'), nullif(v_after, '{}'), null,
    (coalesce(v_new, v_old) ->> 'institution_id')::uuid);
  return null;
end $$;

do $$
declare r record;
begin
  for r in select * from (values
      ('core.user_role',               'user_role',          null),
      ('core.app_user',                'app_user',           null),
      ('core.institution_domain',      'institution_domain', null),
      ('academic.offering_faculty',    'offering_faculty',   null),
      ('academic.matrix_version',      'matrix_version',     null),
      ('assessment.rubric',            'rubric',             'body'),  -- body lives in the row itself; log status changes
      ('attainment.attainment_config', 'attainment_config',  null),
      ('attainment.indirect_attainment','indirect_attainment',null),
      ('platform.llm_credential',      'llm_credential',     'key_ciphertext,wrapped_dek'),
      ('platform.usage_budget',        'usage_budget',       null),
      ('platform.llm_price',           'llm_price',          null)
    ) v(tbl, action, skip)
  loop
    execute format('create trigger z_audit after insert or update or delete on %s '
                   'for each row execute function platform.tg_audit_row(%s)',
                   r.tbl, array_to_string(array[quote_literal(r.action)] ||
                     coalesce((select array_agg(quote_literal(s)) from unnest(string_to_array(r.skip, ',')) s), '{}'), ','));
  end loop;
end $$;
