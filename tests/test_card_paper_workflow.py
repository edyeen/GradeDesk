"""答题卡原试题的导入、持久化与任务隔离。模型匹配逻辑另见 test_card_paper。"""
import copy
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

import fitz

from core.layout_approval import approve, approved
from server import workflow_ops as wf
from server.app import SetupImportBody
from server.session import WorkspaceSession


class InlineTasks:
    def submit(self, kind, work, on_start, on_finish):
        on_start('paper-test')
        try:
            return work(lambda *args: None, Event())
        finally:
            on_finish('paper-test')


class PaperWorkflowTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pdf = self.root / 'exam.pdf'
        with fitz.open() as doc:
            for i in (1, 2):
                doc.new_page(width=280, height=340).insert_text((12, 36), f'Printed question {i}.')
            doc.save(self.pdf)
        self.s = WorkspaceSession(self.root / 'workspace')
        self.p = self.s.project
        self.p.update(card_mode=True, blank=wf.load_pages(self.pdf)[:1], questions=[
            dict(id=f'q{i}', label=str(i), page=1, type='填空题', answer='', confirmed=False,
                 write_box=[.2, .1*i, .35, .1*i+.04]) for i in (1, 2)])
        approve(self.p)
        self.s.model_profile['fields'].update(mode_connection=wf.OFFICIAL, mode_flash_key='test-only')

    def add(self, mode='blank'):
        return wf.import_setup_files(self.s, kind='context', paths=[str(self.pdf)],
                                     card_paper=mode, answer_key=True)

    def test_two_page_paper_one_card_and_reopen(self):
        with patch('core.engine.call_model') as request:
            meta = self.add('student')['setup']
            request.assert_not_called()
        self.assertEqual(1, len(meta['blank']))
        self.assertEqual(['student', 'student'], [p['card_paper'] for p in meta['context']])
        self.assertFalse(meta['student_answer_source'])
        with self.assertRaisesRegex(ValueError, '移除'):
            wf.update_setup_options(self.s, card_mode=False)
        wf.rotate_setup_page(self.s, 'context', 0)
        wf.delete_setup_page(self.s, 'context', 1)
        other = WorkspaceSession(self.root / 'reopened')
        other.open_project(str(self.s.path))
        self.assertTrue(approved(other.project))
        self.assertEqual('student', wf.get_setup_state(other)['context'][0]['card_paper'])
        self.assertNotIn('card_paper', other.project['blank'][0])
        path = self.root / 'template.gradedesk.json'
        wf.save_template(self.s, str(path))
        other.open_project(str(path))
        self.assertFalse(other.project.get('context'))

    def test_scan_is_not_a_teacher_demo_and_replaces_only_key(self):
        aux = copy.deepcopy(self.p['blank'][0])
        self.p['context'] = [aux, dict(aux, teacher_demo=True, answer_key=True)]
        body = SetupImportBody(kind='context', paths=[], scan=True, scan_mode='feeder_duplex',
                               duplex=True, answer_key=True, card_paper='student')
        with patch.object(wf, 'capture', return_value=wf.load_pages(self.pdf)) as scan:
            wf.import_setup_files(self.s, **body.model_dump())
        self.assertTrue(scan.call_args.args[2])
        self.assertEqual(3, len(self.p['context']))
        self.assertFalse(any(p.get('teacher_demo') for p in self.p['context']))
        self.assertEqual(2, sum(p.get('card_paper') == 'student' for p in self.p['context']))
        wf.import_setup_files(self.s, kind='context', paths=[str(self.pdf)], answer_key=True)
        self.assertFalse(any(p.get('card_paper') for p in self.p['context']))
        self.assertEqual(aux, self.p['context'][0])

    def test_wrong_mode_and_missing_card_rejected_before_scan(self):
        with patch.object(wf, 'capture') as scan:
            for mode, has_card, demo in ((False, True, False), (True, True, True), (True, False, False)):
                self.p['card_mode'] = mode
                if not has_card:
                    self.p['blank'] = []
                with self.assertRaises(ValueError):
                    wf.import_setup_files(self.s, kind='context', paths=[], scan=True,
                                          card_paper='student', teacher_demo=demo)
            scan.assert_not_called()

    def test_independent_answer_task_and_layout(self):
        self.p['context'] = [dict(self.p['blank'][0], name='unrelated')]
        self.add('student')
        def solve(config, rows, pages, record, report, cancel, instructions, *, student):
            self.assertTrue(student)
            self.assertEqual(len(pages), 2)
            self.assertTrue(all(p['card_paper'] == 'student' for p in pages))
            self.assertIn('按题号', instructions)
            rows[1].update(answer='blue', needs_context=False)
            record(dict(stage='模拟'))
            return dict(questions=rows, notes='核对')
        with patch('core.card_paper.solve_paper', side_effect=solve), patch('core.vision_layout.generate') as regular:
            wf.start_analyze_task(self.s, InlineTasks(), instructions='按题号')
            regular.assert_not_called()
        self.assertTrue(approved(self.p))
        self.assertEqual(self.p['questions'][1]['answer'], 'blue')
        self.assertFalse(self.p['questions'][1]['confirmed'])
        self.assertEqual('模拟', self.p['records'][-1]['stage'])

    def test_cancel_conflict_and_failed_save_keep_existing_questions(self):
        self.add()
        before = copy.deepcopy(self.p['questions'])
        def solve(config, rows, pages, record, report, cancel, instructions, *, student):
            rows[0]['answer'] = 'changed'
            if effect == 'cancel':
                cancel.set()
                return None
            if effect == 'teacher':
                self.p['questions'][0].update(confirmed=True, answer='teacher')
            return dict(questions=rows, notes='核对')
        with patch('core.card_paper.solve_paper', side_effect=solve):
            effect = 'cancel'
            wf.start_analyze_task(self.s, InlineTasks())
            self.assertEqual(before, self.p['questions'])
            effect = 'save'
            with patch.object(wf, '_checkpoint', side_effect=OSError('disk')), self.assertRaises(OSError):
                wf.start_analyze_task(self.s, InlineTasks())
            self.assertEqual(before, self.p['questions'])
            effect = 'teacher'
            with self.assertRaisesRegex(ValueError, '已变更'):
                wf.start_analyze_task(self.s, InlineTasks())
            self.assertEqual('teacher', self.p['questions'][0]['answer'])
