import tempfile
import unittest
from pathlib import Path

from core.classrooms import (
    ClassRegister, dedupe_roster_students, ordered_roster_students, read_roster,
    reconcile_students, roster_rows, roster_rows_with_summary,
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
