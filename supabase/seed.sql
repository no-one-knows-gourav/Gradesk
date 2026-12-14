-- =============================================================================
-- Dev / test seed. Two colleges so cross-tenant tests have something to leak.
-- Runs as the migration owner; RLS is forced even for the owner, so every
-- block sets the tenant context first. Fixed UUIDs keep tests readable.
--   A = 00000000-0000-7000-8000-0000000000a1  (Demo Institute of Technology)
--   B = 00000000-0000-7000-8000-0000000000b1  (Second College)
-- =============================================================================

begin;

-- ---------------------------------------------------------------- college A
select set_config('app.institution_id', '00000000-0000-7000-8000-0000000000a1', true),
       set_config('app.roles', 'college_admin,program_coordinator', true);

insert into core.institution (id, name, short_code, kind, state)
values ('00000000-0000-7000-8000-0000000000a1', 'Demo Institute of Technology', 'DIT', 'autonomous', 'Odisha');

insert into core.department (id, institution_id, code, name)
values ('00000000-0000-7000-8000-0000000000d1', '00000000-0000-7000-8000-0000000000a1', 'CSE', 'Computer Science and Engineering');

insert into core.app_user (id, institution_id, email, full_name, department_id, status) values
  ('00000000-0000-7000-8000-00000000a001', '00000000-0000-7000-8000-0000000000a1', 'admin@dit.example',    'Asha Admin',     null, 'active'),
  ('00000000-0000-7000-8000-00000000a002', '00000000-0000-7000-8000-0000000000a1', 'hod@dit.example',      'Hari Coordinator','00000000-0000-7000-8000-0000000000d1', 'active'),
  ('00000000-0000-7000-8000-00000000a003', '00000000-0000-7000-8000-0000000000a1', 'faculty@dit.example',  'Farah Faculty',  '00000000-0000-7000-8000-0000000000d1', 'active'),
  ('00000000-0000-7000-8000-00000000a004', '00000000-0000-7000-8000-0000000000a1', 'examcell@dit.example', 'Esha ExamCell',  null, 'active'),
  ('00000000-0000-7000-8000-00000000a005', '00000000-0000-7000-8000-0000000000a1', 'other@dit.example',    'Omar Unassigned','00000000-0000-7000-8000-0000000000d1', 'active');

insert into academic.program (id, institution_id, department_id, code, name, level, duration_years, nba_sar_version)
values ('00000000-0000-7000-8000-0000000000e1', '00000000-0000-7000-8000-0000000000a1',
        '00000000-0000-7000-8000-0000000000d1', 'BTCSE', 'B.Tech Computer Science', 'ug', 4, 'SAR-UG-2024');

insert into core.user_role (institution_id, user_id, role, program_id) values
  ('00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-00000000a001', 'college_admin', null),
  ('00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-00000000a002', 'program_coordinator', '00000000-0000-7000-8000-0000000000e1'),
  ('00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-00000000a003', 'faculty', null),
  ('00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-00000000a004', 'exam_cell', null),
  ('00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-00000000a005', 'faculty', null);

-- Standard NBA POs (first three shown; the import pre-seeds all 12 per tier)
insert into academic.outcome (id, institution_id, program_id, kind, code, statement, sort_order) values
  ('00000000-0000-7000-8000-0000000000f1', '00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-0000000000e1', 'po',  'PO1',  'Engineering knowledge', 1),
  ('00000000-0000-7000-8000-0000000000f2', '00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-0000000000e1', 'po',  'PO2',  'Problem analysis', 2),
  ('00000000-0000-7000-8000-0000000000f3', '00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-0000000000e1', 'pso', 'PSO1', 'Design software systems', 13);

insert into academic.course (id, institution_id, program_id, code, name, semester, credits)
values ('00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-0000000000a1',
        '00000000-0000-7000-8000-0000000000e1', 'CS301', 'Data Structures', 3, 4);

insert into academic.course_outcome (id, institution_id, course_id, code, statement, bloom_level, sort_order) values
  ('00000000-0000-7000-8000-0000000c0001', '00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-0000000000c1', 'CO1', 'Explain linear data structures', 2, 1),
  ('00000000-0000-7000-8000-0000000c0002', '00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-0000000000c1', 'CO2', 'Apply trees to search problems', 3, 2);

insert into academic.matrix_version (id, institution_id, program_id, version_no)
values ('00000000-0000-7000-8000-0000000a0001', '00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-0000000000e1', 1);
insert into academic.co_po_map (institution_id, matrix_version_id, course_outcome_id, outcome_id, strength) values
  ('00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-0000000a0001', '00000000-0000-7000-8000-0000000c0001', '00000000-0000-7000-8000-0000000000f1', 3),
  ('00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-0000000a0001', '00000000-0000-7000-8000-0000000c0002', '00000000-0000-7000-8000-0000000000f2', 2),
  ('00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-0000000a0001', '00000000-0000-7000-8000-0000000c0002', '00000000-0000-7000-8000-0000000000f3', 1);
select academic.activate_matrix_version('00000000-0000-7000-8000-0000000a0001');

insert into academic.academic_term (id, institution_id, name, starts_on, ends_on)
values ('00000000-0000-7000-8000-0000000000aa', '00000000-0000-7000-8000-0000000000a1', '2026-27 Odd', '2026-07-15', '2026-12-15');

insert into academic.offering (id, institution_id, course_id, term_id, section, status)
values ('00000000-0000-7000-8000-0000000000ab', '00000000-0000-7000-8000-0000000000a1',
        '00000000-0000-7000-8000-0000000000c1', '00000000-0000-7000-8000-0000000000aa', 'A', 'running');

insert into academic.offering_faculty (institution_id, offering_id, user_id, is_course_lead)
values ('00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-0000000000ab', '00000000-0000-7000-8000-00000000a003', true);

insert into academic.student (id, institution_id, program_id, roll_no, full_name, batch_year, section) values
  ('00000000-0000-7000-8000-00000005a001', '00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-0000000000e1', '24CSE001', 'Student One',   2024, 'A'),
  ('00000000-0000-7000-8000-00000005a002', '00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-0000000000e1', '24CSE002', 'Student Two',   2024, 'A'),
  ('00000000-0000-7000-8000-00000005a003', '00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-0000000000e1', '24CSE003', 'Student Three', 2024, 'A');
insert into academic.enrolment (institution_id, offering_id, student_id)
select '00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-0000000000ab', id
  from academic.student where institution_id = '00000000-0000-7000-8000-0000000000a1';

insert into attainment.attainment_config (institution_id, program_id)
values ('00000000-0000-7000-8000-0000000000a1', '00000000-0000-7000-8000-0000000000e1');

insert into platform.usage_budget (institution_id, monthly_cap_inr) values ('00000000-0000-7000-8000-0000000000a1', 5000);
insert into platform.llm_price (institution_id, provider, model, input_per_mtok_inr, output_per_mtok_inr, effective_from)
values ('00000000-0000-7000-8000-0000000000a1', 'google', 'gemini-dev', 0, 0, '2026-01-01');
-- Synthetic credential for local dev only (not a real key)
insert into platform.llm_credential (id, institution_id, provider, default_model, key_ciphertext, wrapped_dek, key_last4)
values ('00000000-0000-7000-8000-0000000000cc', '00000000-0000-7000-8000-0000000000a1', 'google', 'gemini-dev',
        '\x00', '\x00', 'TEST');

-- ---------------------------------------------------------------- college B
select set_config('app.institution_id', '00000000-0000-7000-8000-0000000000b1', true);

insert into core.institution (id, name, short_code, kind, affiliating_university, state)
values ('00000000-0000-7000-8000-0000000000b1', 'Second College', 'SEC', 'affiliated', 'Demo State University', 'Karnataka');
insert into core.app_user (id, institution_id, email, full_name, status)
values ('00000000-0000-7000-8000-00000000b001', '00000000-0000-7000-8000-0000000000b1', 'admin@sec.example', 'Bala Admin', 'active');
insert into core.user_role (institution_id, user_id, role)
values ('00000000-0000-7000-8000-0000000000b1', '00000000-0000-7000-8000-00000000b001', 'college_admin');
insert into academic.program (id, institution_id, code, name, level, duration_years)
values ('00000000-0000-7000-8000-0000000000e2', '00000000-0000-7000-8000-0000000000b1', 'BTME', 'B.Tech Mechanical', 'ug', 4);
insert into academic.student (institution_id, program_id, roll_no, full_name)
values ('00000000-0000-7000-8000-0000000000b1', '00000000-0000-7000-8000-0000000000e2', '24ME001', 'Other College Student');

commit;
