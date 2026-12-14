-- End-to-end: exam setup -> lock -> intake -> AI grading -> final marks ->
-- publish -> post-publish edit, checking role rules and tenant isolation at
-- every step. Runs on the seed data; everything is rolled back.
\set ON_ERROR_STOP 1
\set A    '''00000000-0000-7000-8000-0000000000a1'''
\set B    '''00000000-0000-7000-8000-0000000000b1'''
\set ADM  '''00000000-0000-7000-8000-00000000a001'''
\set HOD  '''00000000-0000-7000-8000-00000000a002'''
\set FAC  '''00000000-0000-7000-8000-00000000a003'''
\set CELL '''00000000-0000-7000-8000-00000000a004'''
\set FAC2 '''00000000-0000-7000-8000-00000000a005'''
\set BADM '''00000000-0000-7000-8000-00000000b001'''
\set OFF  '''00000000-0000-7000-8000-0000000000ab'''

begin;

-- ---------------------------------------------------------------- setup (faculty)
select pg_temp.login(:A, :FAC, 'faculty');
insert into assessment.exam (id, offering_id, name, max_marks)
values ('00000000-0000-7000-8000-00000e000001', :OFF, 'CIA 1', 10);
insert into assessment.question (id, exam_id, label, body, max_marks, sort_order) values
  ('00000000-0000-7000-8000-00000e000f01', '00000000-0000-7000-8000-00000e000001', 'Q1', 'Define a stack.', 4, 1),
  ('00000000-0000-7000-8000-00000e000f02', '00000000-0000-7000-8000-00000e000001', 'Q2', 'Trees', null, 2);
insert into assessment.question (id, exam_id, parent_id, label, body, max_marks, sort_order) values
  ('00000000-0000-7000-8000-00000e00002a', '00000000-0000-7000-8000-00000e000001', '00000000-0000-7000-8000-00000e000f02', '2a', 'Insert into a BST', 3, 3),
  ('00000000-0000-7000-8000-00000e00002b', '00000000-0000-7000-8000-00000e000001', '00000000-0000-7000-8000-00000e000f02', '2b', 'Traverse in-order',  3, 4);
select pg_temp.check((select not is_leaf and max_marks is null from assessment.question
                       where id = '00000000-0000-7000-8000-00000e000f02'), 'parent question became a non-leaf');
select pg_temp.check((select offering_id = :OFF from assessment.question
                       where id = '00000000-0000-7000-8000-00000e00002a'), 'offering_id copied from exam');

insert into assessment.question_co (question_id, course_outcome_id) values
  ('00000000-0000-7000-8000-00000e000f01', '00000000-0000-7000-8000-0000000c0001'),
  ('00000000-0000-7000-8000-00000e00002a', '00000000-0000-7000-8000-0000000c0002'),
  ('00000000-0000-7000-8000-00000e00002b', '00000000-0000-7000-8000-0000000c0002');

select pg_temp.expect_error($$
  insert into assessment.rubric (question_id, version, body, total_marks, source)
  values ('00000000-0000-7000-8000-00000e000f01', 1,
          '{"criteria":[{"id":"c1","marks":3}],"step":0.5}', 4, 'faculty')$$,
  'criteria sum to 3');

insert into assessment.rubric (question_id, version, body, total_marks, source, status)
select q.id, 1,
       jsonb_build_object('criteria', jsonb_build_array(jsonb_build_object('id','c1','marks', q.max_marks)), 'step', 0.5),
       q.max_marks, 'faculty', 'approved'
  from assessment.question q where q.exam_id = '00000000-0000-7000-8000-00000e000001' and q.is_leaf;

select pg_temp.expect_error($$
  update assessment.rubric set body = body || '{"step":1}'
   where question_id = '00000000-0000-7000-8000-00000e000f01'$$, 'create a new version');

-- faculty cannot lock; unassigned faculty sees nothing; exam cell cannot see rubrics
select pg_temp.expect_error($$update assessment.exam set state = 'locked'
                              where id = '00000000-0000-7000-8000-00000e000001'$$, 'only a program coordinator');
select pg_temp.login(:A, :FAC2, 'faculty');
select pg_temp.check((select count(*) = 0 from assessment.exam), 'unassigned faculty sees no exams');
select pg_temp.login(:A, :CELL, 'exam_cell');
select pg_temp.check((select count(*) = 1 from assessment.exam), 'exam cell sees the exam');
select pg_temp.check((select count(*) = 0 from assessment.rubric), 'exam cell sees no rubrics');

-- ---------------------------------------------------------------- lock (coordinator)
select pg_temp.login(:A, :HOD, 'program_coordinator');
update assessment.exam set max_marks = 11 where id = '00000000-0000-7000-8000-00000e000001';
select pg_temp.expect_error($$update assessment.exam set state = 'locked'
                              where id = '00000000-0000-7000-8000-00000e000001'$$, 'max_marks_mismatch');
update assessment.exam set max_marks = 10 where id = '00000000-0000-7000-8000-00000e000001';
update assessment.exam set state = 'locked' where id = '00000000-0000-7000-8000-00000e000001';
select pg_temp.check((select matrix_version_id = '00000000-0000-7000-8000-0000000a0001'
                        from assessment.exam where id = '00000000-0000-7000-8000-00000e000001'),
                     'matrix pinned on lock');

select pg_temp.login(:A, :FAC, 'faculty');
select pg_temp.expect_error($$update assessment.question set body = 'changed'
                              where id = '00000000-0000-7000-8000-00000e000f01'$$, 'paper is locked');

-- ---------------------------------------------------------------- intake (exam cell + worker)
select pg_temp.login(:A, :CELL, 'exam_cell');
insert into platform.blob (id, bucket, object_key, kind, content_type, contains_pii)
values ('00000000-0000-7000-8000-00000b000001', 'bluescholar',
        '00000000-0000-7000-8000-0000000000a1/scans/batch1.pdf', 'scan_pdf', 'application/pdf', true);
insert into intake.upload_batch (id, exam_id, blob_id, original_filename, status)
values ('00000000-0000-7000-8000-00000ba00001', '00000000-0000-7000-8000-00000e000001',
        '00000000-0000-7000-8000-00000b000001', 'batch1.pdf', 'received');

select pg_temp.login(:A, null, null, 'bs_worker');
update assessment.exam set state = 'intake' where id = '00000000-0000-7000-8000-00000e000001';
insert into intake.script (id, exam_id, student_id, upload_batch_id, state)
select ('00000000-0000-7000-8000-0000005c' || right(s.id::text, 4))::uuid,
       '00000000-0000-7000-8000-00000e000001', s.id, '00000000-0000-7000-8000-00000ba00001', 'ready'
  from academic.student s where s.roll_no in ('24CSE001','24CSE002');
insert into intake.answer (script_id, question_id, state)
select sc.id, q.id, 'ready'
  from intake.script sc cross join assessment.question q
 where sc.exam_id = '00000000-0000-7000-8000-00000e000001' and q.exam_id = sc.exam_id and q.is_leaf;
select pg_temp.expect_error($$insert into intake.answer (script_id, question_id)
  select id, '00000000-0000-7000-8000-00000e000f02' from intake.script limit 1$$, 'leaf questions only');
update assessment.exam set state = 'grading' where id = '00000000-0000-7000-8000-00000e000001';

-- ---------------------------------------------------------------- AI grading
select pg_temp.login(:A, :FAC, 'faculty');
insert into grading.grading_run (id, exam_id, credential_id, model, status, started_at)
values ('00000000-0000-7000-8000-000000a00001', '00000000-0000-7000-8000-00000e000001',
        '00000000-0000-7000-8000-0000000000cc', 'gemini-dev', 'running', now());

select pg_temp.login(:A, null, null, 'bs_worker');
insert into grading.grade_suggestion (answer_id, grading_run_id, rubric_id, pass_no, total, criteria, model, prompt_version, self_confidence)
select a.id, '00000000-0000-7000-8000-000000a00001', r.id, p, q.max_marks - 1, '[]', 'gemini-dev', 'grading_pass@v1', 0.8
  from intake.answer a
  join assessment.question q on q.id = a.question_id
  join assessment.rubric r   on r.question_id = q.id and r.status = 'approved'
  cross join (values (1::smallint), (2::smallint)) v(p);
insert into grading.ai_verdict (answer_id, grading_run_id, suggested_total, tier, pass_gap)
select a.id, '00000000-0000-7000-8000-000000a00001', q.max_marks - 1, 'high', 0
  from intake.answer a join assessment.question q on q.id = a.question_id;
select pg_temp.expect_error($$update grading.grade_suggestion set total = 0$$, 'permission denied|insert-only');
select pg_temp.expect_error($$select * from grading.final_mark$$, 'permission denied');
update assessment.exam set state = 'review' where id = '00000000-0000-7000-8000-00000e000001';

-- ---------------------------------------------------------------- review + final marks
select pg_temp.login(:A, :CELL, 'exam_cell');
select pg_temp.check((select count(*) = 0 from grading.ai_verdict), 'exam cell never sees AI marks');

select pg_temp.login(:A, :ADM, 'college_admin');
select pg_temp.expect_error($$insert into grading.final_mark (answer_id, marks, source, finalised_by)
  select answer_id, suggested_total, 'manual', '00000000-0000-7000-8000-00000000a001' from grading.ai_verdict limit 1$$,
  'row-level security');

select pg_temp.login(:A, :FAC, 'faculty');
insert into grading.final_mark (answer_id, marks, source, ai_verdict_id, finalised_by)
select v.answer_id, v.suggested_total, 'accepted_ai', v.id, :FAC from grading.ai_verdict v where v.is_current;
select pg_temp.expect_error($$update grading.final_mark set marks = 99
  where answer_id = (select id from intake.answer limit 1)$$, 'exceed question max');
select pg_temp.check((select bool_and(state = 'finalised') from intake.answer), 'answers moved to finalised');
select pg_temp.check((select count(*) = 6 from platform.audit_event where action = 'final_mark.accepted_ai'),
                     'one audit row per accepted mark');

update assessment.exam set state = 'finalised' where id = '00000000-0000-7000-8000-00000e000001';
select pg_temp.expect_error($$update assessment.exam set state = 'published'
                              where id = '00000000-0000-7000-8000-00000e000001'$$, 'only a program coordinator');

-- ---------------------------------------------------------------- publish (coordinator)
select pg_temp.login(:A, :HOD, 'program_coordinator');
update assessment.exam set state = 'published' where id = '00000000-0000-7000-8000-00000e000001';

select pg_temp.login(:A, :FAC, 'faculty');
select pg_temp.expect_error($$update grading.final_mark set marks = 1, reason = 'recount'
  where answer_id in (select a.id from intake.answer a join assessment.question q on q.id = a.question_id
                       where q.label = 'Q1' limit 1)$$, 'only a program coordinator');

select pg_temp.login(:A, :HOD, 'program_coordinator');
select pg_temp.expect_error($$update grading.final_mark set marks = 1
  where answer_id in (select a.id from intake.answer a join assessment.question q on q.id = a.question_id
                       where q.label = 'Q1' limit 1)$$, 'reason is required');
update grading.final_mark set marks = 1, reason = 'Re-evaluation request #12'
 where answer_id in (select a.id from intake.answer a join assessment.question q on q.id = a.question_id
                      where q.label = 'Q1' order by a.id limit 1);

-- ---------------------------------------------------------------- jobs + audit chain (worker)
select pg_temp.login(null, null, null, 'bs_worker');
select pg_temp.check((select count(*) = 0 from platform.job), 'worker without tenant sees no jobs directly');
select pg_temp.check((select count(*) >= 2 from platform.claim_jobs('w1', array['compute_attainment','generate_booklets'], 10)),
                     'claim_jobs leases booklet + attainment jobs across tenants');
select pg_temp.login(:A, null, null, 'bs_worker');
select pg_temp.check((select count(*) = 0 from platform.verify_audit_chain(:A)), 'audit hash chain verifies');

-- ---------------------------------------------------------------- tenant isolation
select pg_temp.login(:B, :BADM, 'college_admin');
select pg_temp.check((select count(*) = 1 from academic.student), 'college B sees only its own student');
select pg_temp.check((select count(*) = 0 from assessment.exam), 'college B sees no college A exams');
select pg_temp.check((select count(*) = 0 from platform.audit_event where institution_id = :A), 'no cross-tenant audit');
select pg_temp.expect_error($$insert into academic.course (institution_id, program_id, code, name)
  values ('00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-0000000000e1', 'X1', 'x')$$,
  'row-level security');

reset role;
rollback;
