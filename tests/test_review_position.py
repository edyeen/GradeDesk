"""第 4 步定位复核。所有卷面与判分均为合成记录。"""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from core.auto_review import grade_with_review
from core.layout import output_issue
from core.project_store import load_project
from server.review_print_ops import get_review_state, restore_review_item, update_review_item
from server.session import WorkspaceSession


class ReviewPositionTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        self.session = WorkspaceSession(data_dir=self.path)
        for mock in (patch('server.review_print_ops._checkpoint'),
                     patch.object(self.session, 'state_summary', return_value={})):
            mock.start()
            self.addCleanup(mock.stop)
        self.q = dict(id='Q1', page=1, type='填空', answer='12', write_box=[.2, .3, .4, .4])
        self.row = dict(id='Q1', page=1, verdict='incorrect', transcription='13', reason='原判说明',
                        uncertain=False, reviewed=False, geometry_review=True, position_pending=True,
                        mark_box=[.27, .33, .33, .37], answer_bbox=[.275, .335, .325, .365],
                        ink_bbox=[.275, .335, .325, .365], ink_state='ink')
        self.run = dict(submission=0, revision=1, coordinate_space='template', results=[self.row],
                        auto_review_summary={'remaining': 1})
        self.session.project.update(revision=1, questions=[self.q], runs=[self.run],
                                    submissions=[dict(batch_id='B', mapping=[1])], batches=[dict(id='B')])

    def edit(self, **changes):
        return update_review_item(self.session, 0, 'Q1', changes)

    def grade(self):
        with patch('core.auto_review._grade_run', return_value=deepcopy(self.run)):
            return grade_with_review({}, [self.q], [], {}, [210, 297], None)

    def reopen(self):
        file = self.path / 'synthetic.json'
        file.write_text(json.dumps(dict(version=1, revision=1, runs=[self.run], questions=[self.q])),
                        encoding='utf-8')
        return load_project(file)['runs'][0]

    def test_reopen_and_new_grading_only_clear_verified_position(self):
        self.row.update(verdict='partial', score_ratio=.35)
        for run in (self.reopen(), self.grade()):
            saved = run['results'][0]
            self.assertIsNone(output_issue(saved))
            self.assertEqual(run['auto_review_summary']['remaining'], 0)
            for key in ('verdict', 'reason', 'score_ratio', 'mark_box', 'ink_bbox', 'reviewed'):
                self.assertEqual(saved[key], self.row[key])
            self.assertNotIn('manual_mark', saved)

    def test_fast_preview_grade_and_undo_do_not_need_a_second_position_click(self):
        self.row.update(verdict='needs_review', uncertain=True, review_sample='synthetic')
        original = deepcopy(self.row)
        item, = get_review_state(self.session)['issues']
        self.assertEqual(original, self.row)
        self.assertTrue(item['issue'])
        self.assertFalse(item['position_pending'] or item['geometry_review'])
        self.assertFalse(item['can_keep_grade'])
        for verdict in ('correct', 'incorrect', 'partial'):
            with self.subTest(verdict=verdict):
                result = self.edit(verdict=verdict, is_blank=False, reviewed=True,
                                   review_token=item['review_token'])
                self.assertTrue(self.row['reviewed'])
                self.assertEqual(self.row['verdict'], verdict)
                self.assertFalse(result['run']['items'][0]['issue'])
                self.assertEqual(result['review']['total_issues'], 0)
                x, y, u, v = self.row['mark_box']
                self.assertAlmostEqual((x + u) / 2, .3)
                self.assertAlmostEqual((y + v) / 2, .35)
                restore_review_item(self.session, 0, 'Q1', result['before'])
                self.assertEqual(original, self.row)

    def test_keep_original_grade_without_replacing_the_teacher_or_score(self):
        self.row.update(verdict='partial', score_ratio=.4, teacher_verdict=True,
                        manual_mark=True, mark_region_version=0)
        original = deepcopy(self.row)
        self.edit(reviewed=True)
        self.assertTrue(self.row['reviewed'])
        for key in ('reason', 'score_ratio', 'teacher_verdict', 'mark_box', 'verdict'):
            self.assertEqual(self.row[key], original[key])
        self.assertNotIn('auto_approved', self.row)
        self.edit(verdict='correct')
        self.assertEqual(self.row['mark_box'], original['mark_box'])

    def test_actual_paper_frame_is_applied_once_only(self):
        self.run['registrations'] = {'1': dict(print_frame=dict(
            matrix=[[1, 0, 300], [0, 1, 0]], source_size=[1000, 1000], target_size=[1000, 1000]))}
        self.assertIsNotNone(output_issue(self.reopen()['results'][0]))
        self.row.update(mark_box=[.57, .33, .63, .37], answer_bbox=[.575, .335, .625, .365])
        saved = self.reopen()['results'][0]
        self.assertIsNone(output_issue(saved))
        self.assertEqual(saved['ink_bbox'], self.row['ink_bbox'])
        self.assertEqual(saved['mark_box'], self.row['mark_box'])

    def test_position_only_keep_and_explicit_confirm_have_distinct_ownership(self):
        self.row.pop('uncertain')  # 旧记录未保存置信标记，教师可以保留原判。
        self.assertTrue(get_review_state(self.session)['issues'][0]['can_keep_grade'])
        self.assertIsNotNone(output_issue(self.reopen()['results'][0]))
        self.row.update(review_sample='synthetic')
        original = deepcopy(self.row)
        result = self.edit(reviewed=True)
        self.assertEqual(result['review']['total_issues'], 0)
        self.assertTrue(self.row['reviewed'])
        self.assertNotIn('manual_mark', self.row)
        self.assertNotIn('teacher_verdict', self.row)
        restore_review_item(self.session, 0, 'Q1', result['before'])
        self.edit(confirm_position=True, action='position')
        self.assertTrue(self.row['teacher_position'])
        self.assertEqual(self.row['mark_box'], original['mark_box'])
        self.assertEqual(self.row['reason'], original['reason'])
        self.assertNotIn('teacher_verdict', self.row)

    def test_missing_mark_without_flags_is_queued_and_never_synthesized(self):
        for key in ('mark_box', 'position_pending', 'geometry_review'):
            self.row.pop(key)
        item, = get_review_state(self.session)['issues']
        self.assertTrue(item['position_pending'])
        self.assertIsNone(item['mark_box'])
        self.assertNotIn('mark_box', self.row)
        self.assertIsNotNone(output_issue(self.reopen()['results'][0]))
        self.assertEqual(self.edit(verdict='correct')['review']['total_issues'], 1)
        self.assertFalse(self.row['reviewed'])

    def test_only_visible_mark_inside_teacher_slot_can_be_kept_without_ink_trace(self):
        self.q.update(layout_confirmed=True)
        self.row.update(position_pending=False)
        for key in ('ink_bbox', 'answer_bbox', 'ink_state'):
            self.row.pop(key)
        mark = self.row['mark_box'][:]
        self.assertIsNotNone(output_issue(self.reopen()['results'][0]))
        self.assertIsNotNone(output_issue(self.grade()['results'][0]))
        self.row['candidate_source'] = 'printed_anchor'
        self.assertEqual(self.edit(reviewed=True)['review']['total_issues'], 1)
        self.row.pop('candidate_source')
        self.assertEqual(self.edit(verdict='correct')['review']['total_issues'], 0)
        self.assertEqual(mark, self.row['mark_box'])
        self.assertNotIn('manual_mark', self.row)

    def test_position_only_confirm_cannot_hide_failed_read(self):
        self.row.update(model_request_failed=True, position_pending=False)
        original = deepcopy(self.row)
        with self.assertRaisesRegex(ValueError, '判分疑点'):
            self.edit(confirm_position=True, action='position')
        self.assertEqual(original, self.row)
        moved = [.29, .34, .31, .36]
        self.assertEqual(self.edit(mark_box=moved, confirm_position=True)['review']['total_issues'], 1)
        self.assertFalse(self.row['reviewed'])
        self.assertEqual(self.row['mark_box'], moved)
        self.assertEqual(self.edit(verdict='partial', reviewed=True)['review']['total_issues'], 0)
        self.assertEqual(self.row['mark_box'], moved)

    def test_only_stale_position_is_cleared_in_mixed_queue(self):
        other = dict(self.row, id='Q2', position_pending=False, source_location_conflict=True)
        self.session.project['questions'].append(dict(self.q, id='Q2'))
        self.run['results'].append(other)
        self.run['auto_review_summary']['remaining'] = 2
        self.run['original_results'] = deepcopy(self.run['results'])
        saved = self.reopen()
        self.assertEqual(saved['auto_review_summary']['remaining'], 1)
        self.assertEqual(saved['results'][1], other)
        self.assertEqual(saved['original_results'], self.run['original_results'])
        self.session.project['runs'][0] = saved
        state = get_review_state(self.session)
        self.assertEqual([r['id'] for r in state['issues']], ['Q2'])
        self.assertEqual(state['total_issues'], 1)

    def test_fully_confirmed_blank_and_corrected_answer_need_matching_evidence(self):
        self.q['number_bbox'] = [.11, .31, .14, .34]
        self.row.update(is_blank=True, transcription='', ink_bbox=None, answer_bbox=None, ink_state='no_ink',
                        print_number_bbox=self.q['number_bbox'], mark_box=[.11, .31, .14, .34])
        self.assertIsNone(output_issue(self.grade()['results'][0]))
        self.row.update(ink_bbox=[.27, .33, .33, .37])
        self.assertIsNotNone(output_issue(self.grade()['results'][0]))
        self.row.update(is_blank=False, transcription='11', revision_state='replaced',
                        final_answer_bbox=self.row['ink_bbox'], mark_box=[.27, .33, .33, .37], ink_state='ink')
        self.assertIsNone(output_issue(self.grade()['results'][0]))
        self.row.update(final_source_conflict=True)
        self.assertIsNotNone(output_issue(self.grade()['results'][0]))

    def test_old_or_comparison_run_and_changed_region_are_not_repaired(self):
        for change in (dict(revision=0), dict(comparison_only=True), dict(coordinate_space='scan')):
            self.run.update(revision=1, comparison_only=False)
            self.run.update(change)
            self.assertIsNotNone(output_issue(self.reopen()['results'][0]))
        self.run['coordinate_space'] = 'template'
        self.row.update(region_version=2)
        self.assertIsNotNone(output_issue(self.reopen()['results'][0]))

    def test_manual_off_target_never_moves_or_auto_passes(self):
        box = [.6, .31, .64, .35]
        self.row.update(manual_mark=True, teacher_position=True, mark_box=box[:])
        self.assertIsNotNone(output_issue(self.reopen()['results'][0]))
        self.assertEqual(self.edit(verdict='correct')['review']['total_issues'], 1)
        self.assertEqual(self.row['mark_box'], box)

    def test_conflicts_survive_keep_and_verdict_until_actual_reposition(self):
        original = deepcopy(self.row)
        for change in (dict(mark_box=None), dict(mark_box=[.48, .48, .52, .52]),
                       dict(mark_box=[.36, .33, .39, .37]), dict(mark_box=[.7, .7, .8, .8]),
                       dict(mark_box=[0, 0, 1, 1]), dict(ink_bbox=[.1, .12, .15, .18]),
                       dict(ink_state='uncertain'), dict(ink_review_reason='overlap'),
                       dict(source_location_conflict=True), dict(candidate_bbox=original['mark_box']),
                       dict(crop_suspect=True), dict(other_choice_box=True), dict(region_stale=True),
                       dict(mark_region_version=2), dict(page=2), dict(revision_state='ambiguous'),
                       dict(revision_state='replaced'), dict(answer_stale=True)):
            with self.subTest(change=change):
                self.row.clear()
                self.row.update(deepcopy(original), **change)
                self.assertIsNotNone(output_issue(self.grade()['results'][0]))
                for payload in (dict(reviewed=True), dict(verdict='correct', reviewed=True)):
                    result = self.edit(**payload)
                    self.assertTrue(result['run']['items'][0]['issue'])
                    self.assertFalse(self.row['reviewed'])
        self.row.update(original, source_location_conflict=True, answer_stale=False)
        self.edit(mark_box=[.29, .34, .31, .36], confirm_position=True, verdict='correct')
        self.assertTrue(self.row['teacher_position'])
        self.assertTrue(self.row['reviewed'])

    def test_no_grade_is_implied_by_a_good_position(self):
        original = deepcopy(self.row)
        for change in (dict(uncertain=True), dict(model_request_failed=True), dict(transcription=''),
                       dict(transcription_needs_verdict=True), dict(verdict='needs_review'),
                       dict(is_blank=True), dict(incomplete_review_hold=True), dict(verdict='invalid')):
            with self.subTest(change=change):
                self.row.clear()
                self.row.update(original, **change)
                self.assertIsNotNone(output_issue(self.grade()['results'][0]))
                self.assertEqual(self.edit(reviewed=True)['review']['total_issues'], 1)
                self.assertFalse(self.row['reviewed'])

    def test_disputed_or_missing_second_read_stays_pending(self):
        for status in ('conflict', 'missing', 'uncertain'):
            with self.subTest(status=status):
                self.run['dual_review'] = {'items': {'Q1': dict(state=status)}}
                self.assertIsNotNone(output_issue(self.grade()['results'][0]))
                self.assertEqual(self.edit(reviewed=True)['review']['total_issues'], 1)
                self.assertFalse(self.row['reviewed'])

    def test_bad_move_with_a_verdict_leaves_original_intact(self):
        original = deepcopy(self.row)
        with self.assertRaises(ValueError):
            self.edit(verdict='correct', mark_box=[0, 0, 0, 0])
        self.assertEqual(original, self.row)
