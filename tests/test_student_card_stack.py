"""合成页覆盖学生卡整叠入库和答案隔离。定位与读涂另有图像测试。"""
import copy
import json
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

import fitz
import numpy as np

from core.geometry import encode
from core.image_store import image_base64_hash
from core.layout_approval import approve
from core.report_background import requires_review, report_templates
from core.stat_sheet import base_image
from server import workflow_ops as wf
from server.session import WorkspaceSession


class Inline:
    def submit(self, kind, work, on_start, on_finish):
        on_start('task')
        try:
            return work(lambda *_: None, Event())
        finally:
            on_finish('task')


def page(index):
    return encode(np.full((140, 100, 3), 240 + index, np.uint8), f'模拟卡{index}')


def layout(pages, duplex, progress):
    # 即使上游误带涂黑的选项，入库也必须重新置空。
    templates = [dict(page(8+i), student_card_template=True) for i in range(1+duplex)]
    return templates, [dict(page=1, id='q1', label='1', type='涂卡单选', write_box=[.2,.3,.6,.4],
                            omr_boxes=[[.2,.3,.3,.4],[.5,.3,.6,.4]], answer='B', confirmed=True,
                            teacher_fill_levels=[0,1], accepted_answers=['B'], rubric='B')]


class StudentCardStack(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.s = WorkspaceSession(self.root/'ws')
        self.s.model_profile['fields'].update(mode_connection=wf.OFFICIAL, mode_flash_key='offline-test')
        self.p = self.s.project
        self.p['card_mode'] = True
        for target, effect in [('core.student_card_layout.build_student_card_layout', layout),
                               ('core.engine._call_model_network', AssertionError('不能联网'))]:
            guard = patch(target, side_effect=effect)
            guard.start()
            self.addCleanup(guard.stop)

    def feed(self, count=3, duplex=False):
        with patch.object(wf, 'capture', return_value=[page(i) for i in range(count)]) as driver:
            result = wf.import_stack(self.s, source='scan', answer_source='student_card', duplex=duplex,
                                     scan_mode='feeder_duplex' if duplex else 'feeder')
            self.assertEqual(driver.call_count, 1)
            self.assertFalse(driver.call_args.kwargs['hanvon_batch_driver'])
            return result

    def test_duplex_all_originals_reopen_answers_empty(self):
        result = self.feed(6, True)
        self.assertEqual(result['count'], 3)
        meta = result['setup']
        self.assertTrue(meta['student_card_template'])
        self.assertEqual(meta['card_question_count'], 1)
        self.assertFalse(meta['teacher_answers'] or meta['student_answer_source'])
        s = WorkspaceSession(self.root/'reopen')
        s.open_project(str(self.s.path))
        self.assertTrue(wf.get_setup_state(s)['student_card_template'])
        self.assertEqual([image_base64_hash(p) for row in s.project['submissions'] for p in row['pages']],
                         [image_base64_hash(page(i)) for i in range(6)])
        q, = s.project['questions']
        self.assertTrue(q['needs_context'])
        self.assertFalse(q['confirmed'] or q['answer'] or q['rubric'] or q.get('accepted_answers'))
        self.assertNotIn('teacher_fill_levels', q)
        wf.update_setup_options(s, pasted='1. A')
        self.assertEqual(s.project['questions'][0]['answer'], 'A')
        self.assertEqual(len(s.project['submissions']), 3)

    def test_no_lost_batch_or_template_reuse(self):
        self.feed()
        approve(self.p)
        before = copy.deepcopy(self.p)
        with patch.object(wf, 'capture') as driver:
            for op in (lambda: wf.import_stack(self.s, source='scan', answer_source='student_card'),
                       lambda: wf.import_setup_files(self.s, kind='blank', paths=[], scan=True),
                       lambda: wf.update_setup_options(self.s, card_mode=False),
                       lambda: wf.update_setup_options(self.s, teacher_answers=True),
                       lambda: wf.rotate_setup_page(self.s, 'blank', 0),
                       lambda: wf.save_template(self.s, str(self.root/'template.gradedesk.json')),
                       lambda: wf.start_analyze_task(self.s, Inline())):
                with self.assertRaises(ValueError):
                    op()
                self.assertEqual(before, self.p)
            driver.assert_not_called()
        template, = self.p['blank']
        self.assertTrue(requires_review(template))
        with self.assertRaises(ValueError):
            base_image(template)
        with self.assertRaises(ValueError):
            report_templates([template], {})

    def test_wrong_mode_odd_duplex_and_cancel(self):
        with patch.object(wf, 'capture') as driver:
            with self.assertRaises(ValueError):
                wf.import_stack(self.s, source='scan', answer_source='student')
            driver.assert_not_called()
        with self.assertRaisesRegex(ValueError, '偶数'):
            self.feed(3, True)
        pdf = self.root/'mock.pdf'
        with fitz.open() as doc:
            doc.new_page(width=100, height=140)
            doc.save(pdf)
        def stop(msg):
            if '定位' in msg:
                wf.pdf_import_status(self.s, 'pdf', cancel=True)
        with self.assertRaisesRegex(ValueError, '取消'):
            wf.import_stack(self.s, source='pdf', answer_source='student_card', paths=[str(pdf)],
                            import_id='pdf', progress=stop)
        self.assertFalse(self.p['blank'] or self.p['submissions'] or self.p['questions'])

    def test_zero_questions_keeps_all_scans_and_failed_save_rolls_back(self):
        with patch.object(wf, '_checkpoint', side_effect=OSError('磁盘空间不足')):
            with self.assertRaises(OSError):
                self.feed()
        self.assertFalse(self.p['blank'] or self.p['submissions'])
        with patch('core.student_card_layout.build_student_card_layout',
                   return_value=([dict(page(8), student_card_template=True)], [])):
            result = self.feed()
        self.assertEqual(result['count'], 3)
        self.assertFalse(result['setup']['has_questions'])
        self.assertIn('手动补框', result['setup']['notes'])

    def test_attachments_only(self):
        self.feed()
        for mode in ('demo', 'key', 'student'):
            self.p['questions'][0].update(answer='', confirmed=False)
            source = dict(page(10), answer_key=True, teacher_demo=mode == 'demo')
            if mode == 'student':
                source['card_paper'] = 'student'
            self.p['context'] = [source]
            def model(config, prompt, images):
                self.assertEqual([image_base64_hash(p) for p in images], [image_base64_hash(page(10))])
                if mode == 'demo':
                    return json.dumps({'answers':{'q1':'A'}}), {'http_status':200}
                if mode == 'key':
                    self.assertIn('禁止自行解题', config['_system_prompt'])
                return json.dumps({'items':[dict(label='1', group='', page=1, kind='单选', option_count=2,
                                                 answer='A', needs_context=False, context_note='')]}), {'http_status':200}
            with patch('core.engine.call_model', side_effect=model) as request, patch('core.demo_answers.check_key'):
                wf.start_analyze_task(self.s, Inline())
                request.assert_called_once()
            self.assertEqual(self.p['questions'][0]['answer'], 'A')
            self.assertFalse(self.p['questions'][0]['confirmed'])
            self.assertNotIn('clean_reference', self.p['blank'][0])
