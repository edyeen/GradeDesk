"""答题卡原试题的导入、持久化与任务隔离。模型匹配逻辑另见 test_card_paper。"""
import copy
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

import fitz
import numpy as np

from core.geometry import decode, encode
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

    def test_student_paper_masks_only_outgoing_pixels_and_strips_hidden_source(self):
        self.add('student')
        self.p['settings'].update(privacy_mask_enabled=True, privacy_bands=[14, 3, 7, 9])
        for page in self.p['context']:
            page.update(encode(np.zeros((100, 100, 3), np.uint8), 'private-name'))
            page['native_fields'] = [{'prompt': 'hidden-text'}]
        questions = copy.deepcopy(self.p['questions'])
        # Intercept the request after all desktop routing, page selection and prompt handling.
        with patch.object(self.s.class_register, 'list',
                          return_value=[dict(students=[dict(name='模拟姓名')])]), \
             patch('core.review_fallback.review_call', side_effect=InterruptedError('mock stop')) as request:
            with self.assertRaisesRegex(InterruptedError, 'mock stop'):
                wf.start_analyze_task(self.s, InlineTasks(), instructions='模拟姓名 的练习')
        request.assert_called_once()
        config, prompt, pages = request.call_args.args[:3]
        self.assertEqual(config['_privacy_bands'], (14, 3, 7, 9))
        self.assertNotIn('模拟姓名', prompt)
        self.assertNotIn('hidden-text', prompt)
        self.assertEqual(len(pages), 2)
        expected = np.full((100, 100, 3), 255, np.uint8)
        expected[14:97, 7:91] = 0
        for page in pages:
            self.assertNotIn('private-name', str(page.get('name')))
            self.assertNotIn('native_fields', page)
            self.assertNotIn('image_ref', page)
            np.testing.assert_array_equal(decode(page), expected)
        self.assertEqual(self.p['questions'], questions)
        for page in self.p['context']:
            self.assertFalse(decode(page).any())

    def test_mask_is_opt_in_and_applies_to_grade_and_review_connections(self):
        from core.dual_review import shared_reviewer
        settings = self.p['settings']
        settings['privacy_bands'] = [14,0,0,0]
        self.assertNotIn('_privacy_bands', wf._answer_config(self.s))
        settings['privacy_mask_enabled'] = True
        grader, reviewer, _ = wf._build_grade_connections(self.s, 'precise')
        for cfg in (wf._answer_config(self.s), grader, shared_reviewer(grader, reviewer)):
            self.assertEqual(cfg['_privacy_bands'], (14, 0, 0, 0))
        self.assertNotIn('_privacy_names',self.s.model_profile['fields'])
        settings['privacy_mask_enabled'] = False
        self.assertNotIn('_privacy_bands', wf._build_grade_connections(self.s, 'fast')[0])

    def test_damaged_enabled_mask_never_sends_unmasked_source(self):
        self.add('student')
        with patch('core.engine.call_model') as request:
            for value in (None, [10, 0], [10, 0, 0, 41], [True, 0, 0, 0]):
                self.p['settings'].update(privacy_mask_enabled=True, privacy_bands=value)
                with self.assertRaisesRegex(ValueError, '四边遮罩'):
                    wf.start_analyze_task(self.s, InlineTasks())
                with self.assertRaisesRegex(ValueError, '四边遮罩'):
                    wf._build_grade_connections(self.s, 'fast')
            request.assert_not_called()

    def test_model_hub_keeps_active_mask_for_analysis_and_grade(self):
        from core.model_registry import default_hub_config
        hub = default_hub_config()
        hub.update(enabled=True, active_vendor='custom', preset='single_direct')
        hub['vendors']['custom'].update(url='https://gateway.invalid/v1', key='mock-key', model='relay-vision')
        self.s.model_profile['hub'] = hub
        self.p['settings'].update(privacy_mask_enabled=True, privacy_bands=[7,0,2,3])
        for cfg in (wf._answer_config(self.s), wf._build_grade_connections(self.s, 'precise')[0]):
            self.assertEqual(cfg['vendor_id'], 'custom')
            self.assertEqual(cfg['_privacy_bands'], (7,0,2,3))

    def test_masked_grade_requires_enough_information_to_project_the_edges(self):
        from core.privacy import mask_aligned
        image = np.zeros((80,60,3),np.uint8)
        self.assertIs(mask_aligned(image,{},(0,0,0,0),[]),image)
        for missing in ({}, {'scan_size':[60,80]}, {'matrix':[[1,0,0],[0,1,0]]}):
            with self.assertRaisesRegex(ValueError, '无法按设置遮罩'):
                mask_aligned(image,missing,(10,0,0,0),[])
        self.assertFalse(image.any())

    def test_regular_paper_and_context_use_masked_copies_for_analysis_and_layout(self):
        self.p.update(card_mode=False,questions=[],context=[])
        self.p['settings'].update(privacy_mask_enabled=True,privacy_bands=[14,0,0,0])
        page = dict(encode(np.zeros((100,80,3),np.uint8)),native_fields=[{'prompt':'hidden-text'}])
        self.p.update(blank=[page],context=[copy.deepcopy(page)])
        with patch('core.vision_layout.generate',side_effect=InterruptedError('mock stop')) as read:
            with self.assertRaisesRegex(InterruptedError,'mock stop'):
                wf.start_analyze_task(self.s,InlineTasks())
        outbound = read.call_args.args[3]
        self.assertEqual(len(outbound),2)
        for masked in outbound:
            self.assertNotIn('native_fields',masked)
            self.assertTrue((decode(masked)[:14] == 255).all())
            self.assertFalse(decode(masked)[14:].any())
        self.assertFalse(decode(self.p['blank'][0]).any())
        self.assertFalse(decode(self.p['context'][0]).any())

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
