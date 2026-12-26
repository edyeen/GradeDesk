"""Independent SQLite connections simulate a second window editing a previewed roster."""
from contextlib import closing
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from openpyxl import Workbook

from core import classrooms
from core.classrooms import ClassRegister, plan_batch_class_import
from server.session import WorkspaceSession


class RosterTransactionTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.session = WorkspaceSession(folder)
        self.register = self.session.class_register
        self.other = ClassRegister(self.register.path)
        self.file = folder / 'anonymous.xlsx'
        self.sheets = {name: [['学号', '姓名'], ['01', '示例甲']] for name in ('新班', '目标班')}
        book = Workbook()
        book.remove(book.active)
        for name, rows in self.sheets.items():
            sheet = book.create_sheet(name)
            for row in rows:
                sheet.append(row)
        book.save(self.file)
        book.close()

    def create_target(self):
        cid = self.other.save_name('目标班')
        self.other.replace_students({'id': cid, 'students': []},
                                    [dict(id='original', number='01', name='示例乙')])
        return self.other.list()[0]

    def plan(self):
        return plan_batch_class_import(self.sheets, self.register.list(include_archived=True))

    def assert_stale(self, plan):
        before = self.other.list(include_archived=True)
        with self.assertRaisesRegex(ValueError, '重新预览'):
            self.register.batch_import_classes(plan, allow_conflicts=True)
        reopened = ClassRegister(self.register.path).list(include_archived=True)
        self.assertEqual(reopened, before)
        self.assertNotIn('新班', [c['name'] for c in reopened])

    def test_create_cannot_silently_become_update(self):
        plan = self.plan()
        self.create_target()
        self.assert_stale(plan)

    def test_update_cannot_become_create_or_follow_reused_name(self):
        original = self.create_target()
        plan = self.plan()
        self.other.save_name('改名班', original['id'])
        self.assert_stale(plan)
        replacement = self.other.save_name('目标班')
        self.other.replace_students({'id': replacement, 'students': []}, original['students'])
        self.assert_stale(plan)

    def test_archive_and_same_count_student_id_change_block_whole_plan(self):
        original = self.create_target()
        plan = self.plan()
        self.other.archive(original['id'], True)
        self.assert_stale(plan)
        self.other.archive(original['id'], False)
        self.other.replace_students(original, [dict(original['students'][0], id='different')])
        self.assert_stale(plan)

    def test_changed_workbook_after_preview_blocks_import(self):
        three = self.file.parent / 'three.xlsx'
        def write(count):
            book = Workbook()
            sheet = book.active
            sheet.title = '一班'
            sheet.append(['学号', '姓名'])
            for i in range(1, count + 1):
                sheet.append([f'{i:02d}', f'示例{i}'])
            book.save(three)
            book.close()
        write(3)
        first = self.session.preview_batch_class_import(str(three))
        self.session.batch_import_classes(str(three), preview_id=first['preview_id'])
        second = self.session.preview_batch_class_import(str(three))
        write(1)
        with self.assertRaisesRegex(ValueError, '重新预览'):
            self.session.batch_import_classes(str(three), preview_id=second['preview_id'], allow_conflicts=True)
        reopened = ClassRegister(self.register.path).list()
        self.assertEqual(len(reopened[0]['students']), 3)

    def test_legacy_request_cannot_overwrite_an_existing_class_without_preview(self):
        self.create_target()
        before = self.other.list()
        with self.assertRaisesRegex(ValueError, '重新预览'):
            self.session.batch_import_classes(str(self.file), allow_conflicts=True)
        self.assertEqual(ClassRegister(self.register.path).list(), before)
        result = self.session.batch_import_classes(str(self.file), ['新班'])
        self.assertEqual(result['created_count'], 1)

    def test_server_rechecks_after_preview_id_passes_before_writing(self):
        original = self.create_target()
        preview = self.session.preview_batch_class_import(str(self.file))
        self.assertNotIn('_roster_digest', preview['sheets'][1])
        write = self.register.batch_import_classes
        edited = [dict(id='original', number='01', name='示例丙')]

        def concurrent_edit(*args, **kwargs):
            self.other.replace_students(original, edited)
            return write(*args, **kwargs)

        with patch.object(self.register, 'batch_import_classes', side_effect=concurrent_edit) as commit:
            with self.assertRaisesRegex(ValueError, '重新预览'):
                self.session.batch_import_classes(str(self.file), preview_id=preview['preview_id'],
                                                  allow_conflicts=True)
            commit.assert_called_once()
        self.assertEqual(ClassRegister(self.register.path).list(), [dict(original, students=edited)])
        fresh = self.session.preview_batch_class_import(str(self.file))
        result = self.session.batch_import_classes(str(self.file), preview_id=fresh['preview_id'],
                                                   allow_conflicts=True)
        self.assertEqual((result['created_count'], result['updated_count']), (1, 1))

    def test_writer_cannot_interleave_after_target_check(self):
        original = self.create_target()
        plan = self.plan()
        check = classrooms._check_batch_target
        with closing(self.other.connect()) as writer:
            writer.execute('PRAGMA busy_timeout=0')

            def try_write(entry, current):
                check(entry, current)
                with self.assertRaisesRegex(sqlite3.OperationalError, 'locked'):
                    writer.execute('UPDATE classes SET archived=1 WHERE id=?', (original['id'],))
                writer.rollback()

            with patch.object(classrooms, '_check_batch_target', side_effect=try_write) as guard:
                self.register.batch_import_classes(plan, allow_conflicts=True)
                self.assertEqual(guard.call_count, 2)
        self.assertEqual(len(ClassRegister(self.register.path).list()), 2)

    def test_unrelated_class_does_not_block_import_and_legacy_rows_still_work(self):
        plan = self.plan()
        self.other.save_name('其他班')
        self.register.batch_import_classes(plan)
        result = self.register.batch_import_classes([dict(class_name='新班', students=[dict(name='示例丁')])])
        self.assertEqual(result[0]['action'], 'updated')
        self.assertEqual(len(ClassRegister(self.register.path).list()), 3)
