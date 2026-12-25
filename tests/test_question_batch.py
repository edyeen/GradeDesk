"""Anonymous Step 2 layout edits against a disposable workspace."""
from copy import deepcopy
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from core.geometry import encode
from core.layout_approval import approve, approved
from core.project_store import load_project
from server.session import ProjectConflictError, WorkspaceSession
from server.workflow_ops import delete_question, edit_question_batch, get_questions_state


class BatchQuestions(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.session = WorkspaceSession(folder.name)
        self.p = self.session.project
        self.p['blank'] = [encode(np.full((120, 90, 3), 255, np.uint8)) for _ in range(2)]
        self.p['questions'] = [
            dict(id='a', page=1, label='甲', write_box=[.2, .1, .6, .2], number_bbox=[.1, .1, .15, .15],
                 read_region=[.18, .09, .62, .21], confirmed=True, answer='A'),
            dict(id='b', page=1, label='乙', write_box=[.2, .3, .6, .4], bbox=[.2, .3, .6, .4],
                 omr_boxes=[[.2, .3, .3, .4], [.5, .3, .6, .4]], teacher_fill_levels=[1, 0]),
            dict(id='c', page=1, label='丙', write_box=[.2, .5, .6, .6]),
            dict(id='d', page=2, label='丁', write_box=[.2, .3, .6, .4]),
        ]
        approve(self.p)
        self.token = get_questions_state(self.session)['layout_token']

    def grade(self):
        self.p.update(submissions=[dict(batch_id='one', mapping=[1]), dict(batch_id='two', mapping=[1])],
                      print_jobs=[dict(batch_id=b, side=s) for b, s in [('one', 1), ('two', 1), ('one', 2)]])
        for index in range(2):
            rows = [dict(id=k, page=1, verdict='incorrect', transcription='B', reviewed=True,
                         mark_box=[.24, .11, .32, .17]) for k in 'abc']
            rows[0].update(teacher_verdict=True, manual_mark=True, verdict_region_version=0,
                           corner_target=[.2, .1, .6, .2])
            self.p['runs'].append(dict(submission=index, revision=0, coordinate_space='template', results=rows))
        self.token = get_questions_state(self.session)['layout_token']

    def edit(self, **extra):
        payload = dict(layout_token=self.token, action='move', ids=['a', 'b'], dx=.02, dy=-.01, page=1)
        result = edit_question_batch(self.session, {**payload, **extra})
        self.token = result['questions']['layout_token']
        return result['undo_id']

    def test_move_saved_once_and_undo_restores_layout_approval(self):
        original = deepcopy(self.p['questions'])
        with patch.object(self.session, 'checkpoint', wraps=self.session.checkpoint) as save:
            undo_id = self.edit()
            save.assert_called_once()
        qs = load_project(self.session.path)['questions']
        self.assertEqual(qs[0]['write_box'], [.22, .09, .62, .19])
        self.assertEqual(qs[0]['number_bbox'], [.12, .09, .17, .14])
        self.assertEqual(qs[0]['read_region'], [.2, .08, .64, .2])
        self.assertTrue(qs[0]['confirmed'])
        self.assertEqual(qs[1]['omr_boxes'], [[.22, .29, .32, .39], [.52, .29, .62, .39]])
        self.assertEqual(qs[1]['bbox'], qs[1]['write_box'])
        self.assertNotIn('teacher_fill_levels', qs[1])
        self.assertEqual(qs[2:], original[2:])
        self.assertFalse(approved(self.p))
        self.edit(action='undo', undo_id=undo_id)
        restored = load_project(self.session.path)
        self.assertEqual(restored['questions'], original)
        self.assertTrue(approved(restored))
        with self.assertRaises(ValueError):
            self.edit(action='undo', undo_id=undo_id)

    def test_delete_requires_confirmation_preserves_order_and_can_undo(self):
        original = deepcopy(self.p['questions'])
        with self.assertRaisesRegex(ValueError, '确认删除'):
            self.edit(action='delete')
        undo_id = self.edit(action='delete', confirm_delete=True)
        self.assertEqual(self.p['questions'], original[2:])
        self.edit(action='undo', undo_id=undo_id)
        self.assertEqual(load_project(self.session.path)['questions'], original)

    def test_invalid_selection_bounds_and_concurrent_change_never_write(self):
        original = deepcopy(self.p)
        for change in (dict(ids=['a','d']), dict(ids=['a','missing']), dict(ids=['a','a']), dict(ids=[]),
                       dict(action='unknown'), dict(page=2), dict(dx=0, dy=0),
                       dict(dx=-.11), dict(dy=.7), dict(dx=float('nan')), dict(layout_token='outdated')):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.edit(**change)
        self.assertEqual(original, self.p)
        self.session.register_project_task('grading')
        with self.assertRaises(ProjectConflictError):
            self.edit()
        self.session.unregister_project_task('grading')
        self.p['questions'][1]['answer'] = 'C'
        with self.assertRaisesRegex(ValueError, '已变化'):
            self.edit()
        self.assertIsNone(self.session.path)

    def test_no_deletion_after_grading_and_move_requires_acknowledgement(self):
        self.grade()
        for action in ('move', 'delete'):
            with self.assertRaisesRegex(ValueError, '已有批改'):
                self.edit(action=action, confirm_delete=True)
        with self.assertRaisesRegex(ValueError, '已有批改'):
            delete_question(self.session, 'a')
        self.assertIsNone(self.session.path)

    def test_invalid_manual_position_cannot_be_overwritten_by_auto_mark(self):
        self.grade()
        self.p['runs'][1]['results'][0]['mark_box'] = None
        original = deepcopy(self.p)
        with self.assertRaisesRegex(ValueError, '手动批注'):
            self.edit(sync_marks_only=True)
        self.assertEqual(original, self.p)

    def test_switching_project_invalidates_selection_and_undo(self):
        undo_id = self.edit()
        original = deepcopy(self.p)
        self.session.project_generation += 1
        with self.assertRaisesRegex(ValueError, '已变化'):
            self.edit(action='undo', undo_id=undo_id)
        self.assertEqual(original, self.p)

    def test_sync_latest_only_never_regrades_or_overwrites_manual_marks(self):
        self.grade()
        self.p['runs'].insert(0, deepcopy(self.p['runs'][0]))
        self.p['runs'].append(dict(deepcopy(self.p['runs'][1]), comparison_only=True))
        self.token = get_questions_state(self.session)['layout_token']
        original = deepcopy(self.p['runs'])
        undo_id = self.edit(sync_marks_only=True)
        current = self.p['runs']
        self.assertEqual(current[0], original[0])
        self.assertEqual(current[-1], original[-1])
        for run in current[1:3]:
            manual, moved, untouched = run['results']
            self.assertEqual(manual['mark_box'], original[0]['results'][0]['mark_box'])
            self.assertTrue(manual['teacher_verdict'] and manual['manual_mark'] and manual['reviewed'])
            self.assertEqual(manual['verdict_region_version'], 1)
            self.assertEqual(moved['mark_box'], [.22, .29, .62, .39])
            self.assertEqual((moved['verdict'], moved['transcription'], moved['reviewed']), ('incorrect', 'B', True))
            self.assertEqual(untouched, original[0]['results'][2])
        self.assertEqual([bool(j.get('stale')) for j in self.p['print_jobs']], [True, True, False])
        self.edit(action='undo', undo_id=undo_id)
        self.assertEqual(self.p['runs'], original)

    def test_undo_cannot_replace_new_teacher_decision(self):
        self.grade()
        undo_id = self.edit(sync_marks_only=True)
        self.p['runs'][1]['results'][1].update(teacher_verdict=True, verdict='partial')
        with self.assertRaisesRegex(ValueError, '覆盖教师'):
            self.edit(action='undo', undo_id=undo_id)
        self.assertEqual(self.p['runs'][1]['results'][1]['verdict'], 'partial')

    def test_number_box_actions_save_once_and_undo(self):
        original = deepcopy(self.p['questions'])
        box = [.05, .05, .10, .10]
        with patch.object(self.session, 'checkpoint', wraps=self.session.checkpoint) as save:
            undo_id = self.edit(action='set_number_box', ids=['a', 'b', 'c'], box=box)
            save.assert_called_once()
        for q in self.p['questions'][:3]:
            self.assertEqual(q['number_bbox'], box)
        self.assertTrue(all(q.get('layout_confirmed') for q in self.p['questions'][:3]))
        with patch.object(self.session, 'checkpoint', wraps=self.session.checkpoint) as save:
            undo_id2 = self.edit(action='move_number_boxes', ids=['a', 'b'], dx=.01, dy=.02)
            save.assert_called_once()
        self.assertEqual(self.p['questions'][0]['number_bbox'], [.06, .07, .11, .12])
        self.assertEqual(self.p['questions'][1]['number_bbox'], [.06, .07, .11, .12])
        self.assertEqual(self.p['questions'][2]['number_bbox'], box)
        self.edit(action='undo', undo_id=undo_id2)
        self.assertEqual([q.get('number_bbox') for q in self.p['questions'][:3]], [box] * 3)
        with self.assertRaises(ValueError):
            self.edit(action='undo', undo_id=undo_id)
        with self.assertRaises(ValueError):
            self.edit(action='set_number_box', ids=['a'], box=[.9, .9, .05, .05])
        other = [.02, .02, .06, .06]
        undo_id3 = self.edit(action='set_number_box', ids=['a', 'b', 'c'], box=other)
        self.assertEqual([q.get('number_bbox') for q in self.p['questions'][:3]], [other] * 3)
        self.edit(action='undo', undo_id=undo_id3)
        self.assertEqual([q.get('number_bbox') for q in self.p['questions'][:3]], [box] * 3)

    def test_stale_last_row_or_save_failure_rolls_back_every_change(self):
        self.grade()
        row = self.p['runs'][1]['results'][1]
        row['region_stale'] = True
        original = deepcopy(self.p)
        with self.assertRaisesRegex(ValueError, '先重批'):
            self.edit(sync_marks_only=True)
        self.assertEqual(original, self.p)
        row.pop('region_stale')
        original = deepcopy(self.p)
        with patch.object(self.session, 'checkpoint', side_effect=OSError('无法保存')), self.assertRaises(OSError):
            self.edit(sync_marks_only=True)
        self.assertEqual(original, self.p)
        self.assertFalse(self.session.dirty)
