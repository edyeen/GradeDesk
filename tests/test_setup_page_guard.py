import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from core.geometry import decode, encode
from core.omr import rect
from server.session import ProjectConflictError, WorkspaceSession
from server.workflow_ops import delete_setup_page, rotate_setup_page, update_question


class TemplateEdits(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.s = WorkspaceSession(data_dir=Path(temp.name))
        page = np.full((160, 120, 3), 255, dtype=np.uint8)
        page[:8, :8] = 0
        self.q = dict(id='Q1', page=1, type='涂卡单选', label='1', answer='A', prompt='',
                      rubric='正确选项 A', needs_context=False, confirmed=True,
                      write_box=[.1, .2, .4, .3], bbox=[.1, .2, .4, .3],
                      omr_boxes=[[.1, .2, .2, .3], [.3, .2, .4, .3]])
        self.p = self.s.project
        self.p.update(blank=[encode(page, '正面'), encode(page, '背面')], card_mode=True,
                      questions=[self.q], revision=1, teacher_layout_approval='old')

    def test_resize_moves_cells_and_repairs_legacy_misalignment(self):
        self.q['write_box'] = [.2, .3, .8, .5]  # 旧版只改了外框
        update_question(self.s, 'Q1', {'write_box': [.2, .3, .8, .5]})
        self.assertEqual(self.q['omr_boxes'], [[.2, .3, .4, .5], [.6, .3, .8, .5]])
        self.assertEqual(self.q['bbox'], rect(self.q['omr_boxes']))
        self.assertNotIn('teacher_layout_approval', self.p)
        update_question(self.s, 'Q1', {'write_box': [.4, .2, .7, .3]})
        self.assertEqual(self.q['omr_boxes'], [[.4, .2, .5, .3], [.6, .2, .7, .3]])
        self.assertEqual(self.q['answer'], 'A')
        self.assertEqual(self.q['write_box'], rect(self.q['omr_boxes']))

    def test_invalid_cells_do_not_partially_move(self):
        self.q['omr_boxes'][1] = [.2, .3, .2, .3]
        original = copy.deepcopy(self.q)
        with self.assertRaises(ValueError):
            update_question(self.s, 'Q1', {'write_box': [.3, .2, .7, .4]})
        self.assertEqual(original, self.q)

    def test_students_and_active_tasks_protect_both_faces(self):
        for key, data in [('submissions', [{}]), ('pending_scan', {'backs': [{}]}), ('runs', [{}])]:
            self.p[key] = data
            for action in (rotate_setup_page, delete_setup_page):
                with self.assertRaises(ValueError):
                    action(self.s, 'blank', 0)
            self.p.pop(key)
        self.s.register_project_task('analyze')
        with self.assertRaises(ProjectConflictError):
            delete_setup_page(self.s, 'blank', 0)
        self.assertEqual(len(self.p['blank']), 2)
        self.assertEqual(self.p['questions'], [self.q])
        self.assertEqual(self.p['revision'], 1)

    def test_card_edit_rebuilds_layout_and_removes_only_mismatched_demo(self):
        extra = dict(self.p['blank'][0], answer_key=True, teacher_demo=False)
        self.p['context'] = [extra, dict(extra, teacher_demo=True)]
        new = dict(self.q, id='new', answer='', confirmed=False)
        with patch('core.card_layout.detect_card_questions', return_value=[new]) as detect:
            rotate_setup_page(self.s, 'blank', 0)
            self.assertEqual(decode(detect.call_args.args[0][0])[-1, -1, 0], 0)
        self.assertEqual(self.p['context'], [extra])
        self.assertEqual(self.p['questions'][0]['id'], 'new')
        self.assertNotIn('teacher_layout_approval', self.p)
        self.p['card_mode'] = False
        delete_setup_page(self.s, 'blank', 0)
        self.assertEqual([p['name'] for p in self.p['blank']], ['背面'])
        self.assertEqual(self.p['questions'], [])

    def test_failed_save_keeps_template_and_answers(self):
        self.p['card_mode'] = False
        previous = copy.deepcopy(self.p)
        with patch('server.workflow_ops._checkpoint', side_effect=OSError), self.assertRaises(OSError):
            delete_setup_page(self.s, 'blank', 0)
        self.assertEqual(previous, self.p)
