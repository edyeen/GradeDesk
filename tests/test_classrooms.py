import tempfile
import unittest
from pathlib import Path

from core.classrooms import (
    ClassRegister, dedupe_roster_students, ordered_roster_students,
    plan_batch_class_import, read_roster, reconcile_students, roster_rows,
    roster_rows_with_summary, roster_template_bytes, write_roster_template,
)


class ClassroomTests(unittest.TestCase):
    def test_import_keeps_learning_history_when_a_unique_name_gains_or_omits_a_number(self):
        from server.session import WorkspaceSession
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        session = WorkspaceSession(root)
        cid = session.create_class('示例班')['id']
        first = session.update_students(cid, [{'name': '示例甲', 'number': ''}])['students'][0]
        assignment = dict(assignment_id='a', class_id=cid, project_id='p', name='练习',
                          date='2026-12-01', total_questions=1, source_summary='test')
        record = dict(student_id=first['id'], student_name=first['name'], question_id='q1', ordinal=1,
                      question_type='填空', prompt='示例', expected='甲', transcription='甲',
                      is_blank=0, verdict='correct', error_tag='')
        session.class_register.archive_batch(assignment, 'b', [record])

        path = root / '名单.csv'
        for rows in ('姓名,学号\n示 例 甲,001\n', '姓名\n示例甲\n'):
            with self.subTest(rows=rows):
                path.write_text(rows, encoding='utf-8-sig')
                session.import_class_roster(cid, str(path))
                session = WorkspaceSession(root)
                current, = session.list_classes()[0]['students']
                self.assertEqual((current['id'], current['number']), (first['id'], '001'))
                result, = session.class_register.learning_records(cid, current['id'])
                self.assertEqual(result['verdict'], 'correct')

    def test_name_matching_cannot_override_a_number_or_merge_namesakes(self):
        a = dict(id='a', name='示例甲', number='001')
        b = dict(id='b', name='示例甲', number='002')
        no_number = dict(name='示例甲', number='')
        self.assertNotIn(reconcile_students([a, b], [no_number])[0]['id'], ('a', 'b'))
        self.assertNotEqual(reconcile_students([a], [dict(no_number, number='002')])[0]['id'], 'a')
        incoming = [dict(no_number, number='001'), dict(no_number, number='002')]
        self.assertNotIn('a', {s['id'] for s in reconcile_students([dict(a, number='')], incoming)})
        # A later numbered row takes precedence, even if the first row has the old name.
        missing, numbered = reconcile_students([a], [no_number, dict(name='示例乙', number='００１')])
        self.assertEqual(numbered['id'], 'a')
        self.assertNotEqual(missing['id'], 'a')
        self.assertEqual(missing['number'], '')

    def test_number_after_name_stays_in_its_own_roster(self):
        for header, row, expected in (
            (['姓名', '学号'], ['示例甲', '001'], [('示例甲', '001')]),
            (['姓名', '学号', '姓名', '学号'], ['示例甲', '001', '示例乙', '002'],
             [('示例甲', '001'), ('示例乙', '002')]),
            (['姓名', '学号', '', '姓名'], ['示例甲', '001', '', '示例乙'],
             [('示例甲', '001'), ('示例乙', '')]),
        ):
            with self.subTest(header=header):
                students = roster_rows([header, row])
                self.assertEqual([(s['name'], s['number']) for s in students], expected)

    def test_right_hand_numbers_still_check_for_duplicates(self):
        with self.assertRaisesRegex(ValueError, '学号重复'):
            roster_rows([['姓名', '学号', '姓名', '学号'], ['示例甲', '001', '示例乙', '００１']])

    def test_multiple_name_columns_merge_and_deduplicate(self):
        rows = [
            ['学号', '姓名', '', '', '学号', '姓名'],
            ['001', '示例甲', '', '', '101', '示例乙'],
            ['002', '示例乙', '', '', '102', '示例丙'],
            ['003', '示例丁', '', '', '003', '示例丁'],
        ]
        parsed = roster_rows_with_summary(rows)
        self.assertEqual(parsed['students'], [
            {'number': '001', 'name': '示例甲'},
            {'number': '002', 'name': '示例乙'},
            {'number': '003', 'name': '示例丁'},
            {'number': '101', 'name': '示例乙'},
            {'number': '102', 'name': '示例丙'},
        ])
        self.assertEqual(parsed['source_columns'], ['B', 'F'])
        self.assertEqual(parsed['duplicates_removed'], 1)

    def test_name_deduplication_preserves_different_student_numbers(self):
        result, removed = dedupe_roster_students([
            {'number': '001', 'name': '示例甲'},
            {'number': '', 'name': '示例甲'},
            {'number': '002', 'name': '示例甲'},
            {'number': '', 'name': '示例乙'},
            {'number': '', 'name': '示例乙'},
        ])
        self.assertEqual(removed, 2)
        self.assertEqual(result, [
            {'number': '001', 'name': '示例甲'},
            {'number': '002', 'name': '示例甲'},
            {'number': '', 'name': '示例乙'},
        ])

    def test_manual_students_without_numbers_remain_visible_after_save(self):
        from server.session import WorkspaceSession
        with tempfile.TemporaryDirectory() as folder:
            session = WorkspaceSession(folder)
            class_id = session.create_class('测试班')['id']
            result = session.update_students(class_id, [
                {'id': '', 'number': '', 'name': '示例学生甲'},
                {'id': '', 'number': '', 'name': '示例学生乙'},
            ])
            self.assertEqual(len(result['students']), 2)
            listed = next(item for item in session.list_classes() if item['id'] == class_id)
            self.assertEqual({s['name'] for s in listed['students']}, {'示例学生甲', '示例学生乙'})
            auto_deduped = session.update_students(class_id, [
                {'id': '', 'number': '001', 'name': '示 例 甲'},
                {'id': '', 'number': '', 'name': '示例甲'},
                {'id': '', 'number': '002', 'name': '示例甲'},
            ])
            self.assertEqual(len(auto_deduped['students']), 2)
            self.assertEqual({s['number'] for s in auto_deduped['students']}, {'001', '002'})

    def test_excel_import_merges_two_side_by_side_rosters_and_deduplicates(self):
        from openpyxl import Workbook
        from server.session import WorkspaceSession
        with tempfile.TemporaryDirectory() as folder:
            session = WorkspaceSession(Path(folder) / 'data')
            class_id = session.create_class('示例班')['id']
            path = Path(folder) / '名单.xlsx'
            workbook = Workbook()
            sheet = workbook.active
            sheet.title = '示例班'
            for row in ([None, '姓名', None, None, None, None, '姓名'],
                        [None, '示例甲', None, None, None, None, '示例乙'],
                        [None, '示例丙', None, None, None, None, '示例丁'],
                        [None, '示例戊', None, None, None, None, '示例甲']):
                sheet.append(row)
            workbook.save(path)
            workbook.close()
            preview = session.preview_class_roster(class_id, str(path))
            self.assertEqual(preview['sheets'][0]['source_columns'], ['B', 'G'])
            self.assertEqual(preview['sheets'][0]['count'], 5)
            self.assertEqual(preview['sheets'][0]['duplicates_removed'], 1)
            imported = session.import_class_roster(class_id, str(path), '示例班')
            self.assertEqual(imported['count'], 5)
            self.assertEqual(imported['duplicates_removed'], 1)
            self.assertEqual({s['name'] for s in imported['students']}, {'示例甲', '示例乙', '示例丙', '示例丁', '示例戊'})
            listed = next(item for item in session.list_classes() if item['id'] == class_id)
            self.assertEqual(len(listed['students']), 5)

    def test_title_rows_and_duplicate_ids(self):
        rows = [['六年级名单'], ['序号', '学生姓名', '备注'], ['001', '同名'], ['002', '同名'], []]
        self.assertEqual(roster_rows(rows), [
            {'number': '001', 'name': '同名'}, {'number': '002', 'name': '同名'}])
        with self.assertRaisesRegex(ValueError, '学号重复'):
            roster_rows(rows + [['００２', '另一个名字']])
        with self.assertRaisesRegex(ValueError, '缺少姓名'):
            roster_rows(rows + [['003']])

    def test_template_round_trip_and_zero_padded_number(self):
        from openpyxl import load_workbook
        template = Path(__file__).resolve().parents[1] / 'assets' / 'roster-template.xlsx'
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / '填写后的名单.xlsx'
            book = load_workbook(template)
            try:
                sheet = book['名单']
                self.assertEqual(sheet['A2'].number_format, '@')
                sheet['A2'] = '003'
                sheet['B2'] = '示例甲'
                sheet['A3'] = 4
                sheet['A3'].number_format = '000'
                sheet['B3'] = '示例乙'
                book.save(path)
            finally:
                book.close()
            self.assertEqual(roster_rows(read_roster(path)['名单']), [
                {'number': '003', 'name': '示例甲'}, {'number': '004', 'name': '示例乙'}])

    def test_class_lookup_keeps_rosters_and_updates_separate(self):
        with tempfile.TemporaryDirectory() as folder:
            register = ClassRegister(Path(folder) / 'classes.db')
            one = register.save_name('一班')
            two = register.save_name('二班')
            classes = {c['id']: c for c in register.list()}
            first = reconcile_students([], [{'number': '1', 'name': '示例'}])
            register.replace_students(classes[one], first)
            with self.assertRaisesRegex(ValueError, '其他窗口更新'):
                register.replace_students(classes[one], [])
            self.assertEqual(next(c for c in register.list() if c['id'] == two)['students'], [])
            updated = reconcile_students(first, [{'number': '1', 'name': '修改姓名'}])
            self.assertEqual(updated[0]['id'], first[0]['id'])
            register.archive(one, True)
            self.assertEqual([c['id'] for c in register.list()], [two])
            register.archive(one, False)
            self.assertEqual(next(c for c in register.list() if c['id'] == one)['students'], first)

    def test_explicit_student_number_header_beats_generic_row_index(self):
        for header, row in (
            (['序号', '学号', '姓名'], ['1', '20260101', '示例甲']),
            (['序号', '姓名', '学号'], ['1', '示例甲', '20260101']),
            (['学号', '序号', '姓名'], ['20260101', '1', '示例甲']),
        ):
            with self.subTest(header=header):
                self.assertEqual(
                    roster_rows([header, row]),
                    [{'number': '20260101', 'name': '示例甲'}],
                )

    def test_write_roster_template_and_bytes_round_trip(self):
        import io
        from openpyxl import load_workbook

        raw_bytes = roster_template_bytes()
        wb_from_bytes = load_workbook(io.BytesIO(raw_bytes))
        try:
            self.assertIn('名单', wb_from_bytes.sheetnames)
            self.assertIn('填写说明', wb_from_bytes.sheetnames)
            self.assertEqual(wb_from_bytes['名单']['A1'].value, '学号')
            self.assertEqual(wb_from_bytes['名单']['B1'].value, '姓名')
            self.assertEqual(wb_from_bytes['名单']['A2'].number_format, '@')
        finally:
            wb_from_bytes.close()

        with tempfile.TemporaryDirectory() as folder:
            saved = write_roster_template(Path(folder) / '2026.12名单模板')
            self.assertEqual(saved.name, '2026.12名单模板.xlsx')
            self.assertTrue(saved.is_file())
            wb = load_workbook(saved)
            try:
                self.assertIn('名单', wb.sheetnames)
                self.assertIn('填写说明', wb.sheetnames)
            finally:
                wb.close()

    def test_read_roster_rejects_legacy_xls_and_corrupt_xlsx(self):
        with tempfile.TemporaryDirectory() as folder:
            xls_path = Path(folder) / 'legacy.xls'
            xls_path.write_bytes(b'not-an-xlsx')
            with self.assertRaisesRegex(ValueError, r'\.xls'):
                read_roster(xls_path)

            bad_xlsx = Path(folder) / 'broken.xlsx'
            bad_xlsx.write_bytes(b'corrupted-bytes')
            with self.assertRaisesRegex(ValueError, '无法读取 Excel'):
                read_roster(bad_xlsx)

    def test_plan_and_batch_import_eight_classes_from_multisheet_excel(self):
        from openpyxl import load_workbook
        from server.session import WorkspaceSession

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            template_copy = write_roster_template(root / '多班名单.xlsx')
            wb = load_workbook(template_copy)
            try:
                base = wb['名单']
                for idx in range(1, 9):
                    sheet = wb.copy_worksheet(base)
                    sheet.title = f'五年级{idx}班'
                    sheet['A2'] = f'0{idx}01'
                    sheet['B2'] = f'示例{idx}甲'
                    sheet['A3'] = f'0{idx}02'
                    sheet['B3'] = f'示例{idx}乙'
                # Add a blank sheet and a hidden sheet to verify both are skipped.
                wb.create_sheet('Sheet空白')
                hidden = wb.create_sheet('隐藏班')
                hidden.append(['学号', '姓名'])
                hidden.append(['999', '不应导入'])
                hidden.sheet_state = 'hidden'
                wb.save(template_copy)
            finally:
                wb.close()

            session = WorkspaceSession(root / 'data')
            preview = session.preview_batch_class_import(str(template_copy))
            self.assertEqual(preview['summary']['ready_count'], 8)
            self.assertEqual(preview['summary']['create_count'], 8)
            self.assertEqual(preview['summary']['update_count'], 0)
            self.assertEqual(preview['summary']['skipped_count'], 3)  # 名单(无数据), 填写说明, Sheet空白
            self.assertEqual(preview['summary']['error_count'], 0)
            self.assertEqual(preview['summary']['total_students'], 16)
            skipped_names = {s['sheet_name'] for s in preview['sheets'] if s['status'] == 'skipped'}
            self.assertEqual(skipped_names, {'名单', '填写说明', 'Sheet空白'})
            self.assertNotIn('隐藏班', {s['sheet_name'] for s in preview['sheets']})

            result = session.batch_import_classes(str(template_copy))
            self.assertEqual(result['created_count'], 8)
            self.assertEqual(result['updated_count'], 0)
            self.assertEqual(result['total_students'], 16)

            listed = {c['name']: c for c in session.list_classes(include_archived=True)}
            self.assertEqual(set(listed.keys()), {f'五年级{idx}班' for idx in range(1, 9)})
            for idx in range(1, 9):
                students = [(s['number'], s['name']) for s in listed[f'五年级{idx}班']['students']]
                self.assertEqual(students, [(f'0{idx}01', f'示例{idx}甲'), (f'0{idx}02', f'示例{idx}乙')])

    def test_batch_import_preserves_learning_history_on_existing_class_update(self):
        from openpyxl import Workbook
        from server.session import WorkspaceSession

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            session = WorkspaceSession(root / 'data')
            cid = session.create_class('六年级1班')['id']
            existing = session.update_students(cid, [{'name': '示例甲', 'number': '001'}])['students'][0]
            assignment = dict(
                assignment_id='a1', class_id=cid, project_id='p1', name='测验',
                date='2026-12-10', total_questions=1, source_summary='test',
            )
            record = dict(
                student_id=existing['id'], student_name=existing['name'], question_id='q1', ordinal=1,
                question_type='填空', prompt='示例', expected='A', transcription='A',
                is_blank=0, verdict='correct', error_tag='',
            )
            session.class_register.archive_batch(assignment, 'b1', [record])

            xlsx = root / 'update_and_create.xlsx'
            wb = Workbook()
            ws1 = wb.active
            ws1.title = '六年级1班'
            ws1.append(['学号', '姓名'])
            ws1.append(['001', '示例甲'])
            ws1.append(['002', '示例乙'])
            ws2 = wb.create_sheet('六年级2班')
            ws2.append(['学号', '姓名'])
            ws2.append(['001', '示例丙'])
            wb.save(xlsx)
            wb.close()

            preview = session.preview_batch_class_import(str(xlsx))
            self.assertEqual(preview['summary']['create_count'], 1)
            self.assertEqual(preview['summary']['update_count'], 1)
            self.assertEqual(preview['summary']['conflict_sheets'], 0)

            res = session.batch_import_classes(str(xlsx), preview_id=preview['preview_id'])
            self.assertEqual(res['created_count'], 1)
            self.assertEqual(res['updated_count'], 1)
            classes = {c['name']: c for c in session.list_classes()}
            cls1_students = {s['number']: s for s in classes['六年级1班']['students']}
            self.assertEqual(cls1_students['001']['id'], existing['id'])
            records = session.class_register.learning_records(cid, existing['id'])
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]['verdict'], 'correct')

    def test_batch_import_anti_examples_and_atomic_rollback(self):
        with tempfile.TemporaryDirectory() as folder:
            register = ClassRegister(Path(folder) / 'classes.db')
            active_id = register.save_name('一班')
            archived_id = register.save_name('归档班')
            register.archive(archived_id, True)
            active = next(c for c in register.list(include_archived=True) if c['id'] == active_id)
            register.replace_students(active, reconcile_students([], [{'number': '01', 'name': '原学生'}]))

            sheets = {
                '一班': [['学号', '姓名'], ['01', '新学生']],
                '归档班': [['学号', '姓名'], ['01', '示例甲']],
                '新二班': [['学号', '姓名'], ['01', '示例乙']],
                ' 新二班 ': [['学号', '姓名'], ['02', '示例丙']],
                '错表': [['学号', '姓名'], ['01', '']],
                '填写说明': [['这是说明文字']],
            }
            plan = plan_batch_class_import(sheets, register.list(include_archived=True))
            by_name = {item['sheet_name']: item for item in plan}
            self.assertEqual(by_name['一班']['status'], 'ready')
            self.assertEqual(by_name['一班']['action'], 'update')
            self.assertEqual(len(by_name['一班']['conflicts']), 1)
            self.assertEqual(by_name['归档班']['status'], 'error')
            self.assertIn('已归档', by_name['归档班']['reason'])
            self.assertEqual(by_name['新二班']['status'], 'ready')
            self.assertEqual(by_name['新二班']['action'], 'create')
            self.assertEqual(by_name[' 新二班 ']['status'], 'error')
            self.assertIn('重名', by_name[' 新二班 ']['reason'])
            self.assertEqual(by_name['错表']['status'], 'error')
            self.assertIn('缺少姓名', by_name['错表']['reason'])
            self.assertEqual(by_name['填写说明']['status'], 'skipped')

            # Atomic rollback: valid 新二班 + conflicting 一班 must NOT create 新二班.
            with self.assertRaisesRegex(ValueError, '学号冲突'):
                register.batch_import_classes([by_name['新二班'], by_name['一班']], allow_conflicts=False)
            self.assertNotIn('新二班', {c['name'] for c in register.list(include_archived=True)})
            # Archived class remains archived and untouched.
            archived = next(c for c in register.list(include_archived=True) if c['id'] == archived_id)
            self.assertEqual(archived['archived'], 1)
            self.assertEqual(archived['students'], [])

            # Instruction-named sheet with actual roster headers is NOT falsely skipped.
            valid_named = plan_batch_class_import(
                {'说明': [['学号', '姓名'], ['01', '示例丁']]},
                register.list(include_archived=True),
            )
            self.assertEqual(valid_named[0]['status'], 'ready')
            self.assertEqual(valid_named[0]['count'], 1)
