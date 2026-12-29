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

    def test_view_legacy_questions_does_not_stamp_an_id_or_break_edit_token(self):
        self.p.pop('project_id',None)
        token = get_questions_state(self.session)['layout_token']
        self.assertNotIn('project_id',self.p)
        self.p['project_id'] = 'generated-on-save'
        self.assertEqual(get_questions_state(self.session)['layout_token'],token)
        self.p['questions'][0]['label'] = '重新编号'
        self.assertNotEqual(get_questions_state(self.session)['layout_token'],token)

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

    def test_single_write_handle_syncs_across_batches_and_preserves_manual_marks(self):
        self.grade()
        original = deepcopy(self.p['questions'])
        old_rows = deepcopy(self.p['runs'])
        with patch.object(self.session,'checkpoint',wraps=self.session.checkpoint) as save:
            undo = self.edit(action='adjust', ids=['a'], field='write_box',
                             box=[.2,.1,.72,.26],sync_marks_only=True)
            save.assert_called_once()
        saved = load_project(self.session.path)
        self.assertEqual(saved['questions'][0]['number_bbox'],original[0]['number_bbox'])
        self.assertEqual(saved['questions'][0]['write_box'],[.2,.1,.72,.26])
        self.assertEqual(saved['questions'][1:],original[1:])
        for run,before in zip(saved['runs'],old_rows):
            row = run['results'][0]
            self.assertEqual(row['mark_box'],before['results'][0]['mark_box'])
            self.assertTrue(row['teacher_verdict'] and row['reviewed'] and row['manual_mark'])
            self.assertEqual(row['verdict'],'incorrect')
            self.assertEqual(row['region_version'],1)
        self.edit(action='undo',undo_id=undo)
        self.assertEqual(self.p['questions'],original)
        self.assertEqual(self.p['runs'],old_rows)

    def test_number_only_move_and_omr_resize_follow_current_layout(self):
        self.p['blank'][0]['student_card_template'] = True
        before = deepcopy(self.p['questions'][0])
        self.edit(action='adjust',ids=['a'],field='number_bbox',box=[.06,.1,.11,.15])
        updated = self.p['questions'][0]
        for key in ('answer','confirmed','write_box','read_region'):
            self.assertEqual(updated[key],before[key])
        self.assertTrue(updated['card_number_pending'])
        self.assertTrue(updated['card_layout_edited'])
        self.edit(action='adjust',ids=['b'],field='write_box',box=[.2,.3,.8,.5])
        saved = load_project(self.session.path)['questions'][1]
        self.assertEqual(saved['omr_boxes'],[[.2,.3,.35,.5],[.65,.3,.8,.5]])
        self.assertEqual(saved['bbox'],saved['write_box'])
        self.assertNotIn('teacher_fill_levels',saved)

    def test_single_box_rejects_invalid_or_stale_input_and_rolls_back_failed_save(self):
        self.grade()
        original = deepcopy(self.p)
        request = dict(action='adjust',ids=['a'],field='write_box',box=[.2,.1,.8,.3],sync_marks_only=True)
        for override in [dict(ids=['a','b']),dict(field='answer'),dict(sync_marks_only=False),
                         dict(box=[.2,.3,1.2,.6]),dict(box=[0,0,0,.1]),dict(layout_token='old')]:
            with self.subTest(override=override), self.assertRaises(ValueError):
                self.edit(**{**request,**override})
        with patch.object(self.session,'checkpoint',side_effect=OSError('write failed')),self.assertRaises(OSError):
            self.edit(**request)
        self.assertEqual(self.p,original)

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
            # 学生选 B，错题外接椭圆只围住移动后的 B 格，不包住整行。
            x,y,u,v = moved['mark_box']
            np.testing.assert_allclose([(x+u)/2, (y+v)/2], [.57,.34])
            np.testing.assert_allclose([u-x,v-y], [.1*2**.5, .1*2**.5])
            self.assertNotIn('corner_target', moved)
            self.assertEqual((moved['verdict'], moved['transcription'], moved['reviewed']), ('incorrect', 'B', True))
            self.assertEqual(untouched, original[0]['results'][2])
        self.assertEqual([bool(j.get('stale')) for j in self.p['print_jobs']], [True, True, False])
        self.edit(action='undo', undo_id=undo_id)
        self.assertEqual(self.p['runs'], original)

    def test_moved_card_keeps_teacher_position_and_guards_unknown_fill(self):
        self.grade()
        first = self.p['runs'][0]['results'][1]
        first.update(manual_mark=True,mark_box=[.4,.35,.48,.41])
        other = self.p['runs'][1]['results'][1]
        other['transcription']='?'
        before = deepcopy(self.p)
        with self.assertRaisesRegex(ValueError,'无法映射'):
            self.edit(sync_marks_only=True)
        self.assertEqual(self.p,before)
        other['transcription']='B'
        self.edit(sync_marks_only=True)
        row = self.p['runs'][0]['results'][1]
        self.assertTrue(row['manual_mark'])
        self.assertEqual(row['mark_box'],[.4,.35,.48,.41])

    def test_undo_cannot_replace_new_teacher_decision(self):
        self.grade()
        undo_id = self.edit(sync_marks_only=True)
        self.p['runs'][1]['results'][1].update(teacher_verdict=True, verdict='partial')
        with self.assertRaisesRegex(ValueError, '覆盖教师'):
            self.edit(action='undo', undo_id=undo_id)
        self.assertEqual(self.p['runs'][1]['results'][1]['verdict'], 'partial')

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
