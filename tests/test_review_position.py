"""第 4 步定位复核。所有卷面与判分均为合成记录。"""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from core.auto_review import grade_with_review, merge_auto_review
from core.dual_review import _merge, verify
from core.layout import approve_clear, output_issue, review_issue
from core.project_store import load_project, write_project, write_review_edits
from core.review_cleanup import repair_saved_review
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

    def test_class_identity_in_run_summary_does_not_change_indices_or_pairing(self):
        project = self.session.project
        project['batches'] = [dict(id=key,name='同名练习',classroom=dict(id=key,name='同名班'))
                              for key in ('a','b')] + [dict(id='c')]
        project['submissions'] = [dict(batch_id=k,mapping=[1],student_name='示例同名') for k in 'abc']
        project['runs'] = [dict(deepcopy(self.run),submission=i) for i in range(3)]
        before = deepcopy(project['submissions'])
        result = get_review_state(self.session)
        self.assertEqual([(r['run_index'],r['class_id'],r['class_name']) for r in result['runs']],
                         [(0,'a','同名班'),(1,'b','同名班'),(2,'','')])
        self.assertEqual([it['run_index'] for it in result['issues']],[0,1,2])
        self.assertEqual(project['submissions'],before)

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

    def rewrites(self):
        self.q.update(confirmed=True, layout_confirmed=True)
        self.run['registrations'] = {'1': dict(accepted=True, alignment_checked=True)}
        def reading(box):
            return dict(self.row, review_sample='synthetic', revision_state='replaced', final_answer_bbox=box, ink_bbox=box,
                        answer_bbox=box, mark_box=box, geometry_review=False, position_pending=False)
        return reading([.22, .32, .26, .34]), reading([.35, .32, .39, .34])

    def assert_position_hold(self, row):
        self.assertTrue(row.get('final_source_conflict'))
        self.assertTrue(row['geometry_review'])
        self.assertFalse(row['reviewed'])
        self.assertFalse(row.get('auto_approved'))
        self.assertTrue(review_issue(row))
        self.assertEqual(output_issue(row), '位置待确认')

    def test_两处补写只改分不能居中或沿用初读框(self):
        first, second = self.rewrites()
        for reply in (second, dict(second, transcription='12', verdict='correct')):
            auto, count = merge_auto_review([first], [reply], [self.q], {'Q1': 'rewrite'})
            self.assertEqual(count, 0)
            for row in (auto[0], _merge(first, reply, self.q)[0], _merge(first, reply, self.q, precise=True)[0]):
                self.row.clear()
                self.row.update(row)
                self.assert_position_hold(self.row)
                self.assert_position_hold(self.grade()['results'][0])
                item, = get_review_state(self.session)['issues']
                self.assertTrue(item['geometry_review'])
                self.assertFalse(item['can_keep_grade'])
                self.assertIn('两遍', item['geometry_note'])
                before = deepcopy(self.row)
                result = self.edit(verdict='correct', reviewed=True, review_token=item['review_token'])
                self.assertEqual(self.row['verdict'], 'correct')
                self.assertEqual(self.row['mark_box'], first['mark_box'])
                self.assertEqual(result['review']['total_issues'], 1)
                self.assert_position_hold(self.row)
                self.assertEqual(approve_clear(self.session.project, 'B', require_calibration=False), 0)
                self.assert_position_hold(self.reopen()['results'][0])
                restore_review_item(self.session, 0, 'Q1', result['before'])
                self.assertEqual(before, self.row)

    def test_冲突保留到教师明确确认或移位且撤销和重开一致(self):
        first, second = self.rewrites()
        self.run['dual_review'] = dict(items={'Q1': dict(first=first, second=second, state='uncertain')})
        self.row.update(_merge(first, second, self.q)[0])
        path = self.path / 'synthetic.json'
        write_project(path, self.session.project)
        def saved():
            write_review_edits(path, self.session.project, self.run, [self.row])
            return load_project(path)['runs'][0]['results'][0]
        self.edit(verdict='partial', reviewed=True)
        self.assert_position_hold(saved())
        for payload in (dict(confirm_position=True), dict(mark_box=second['mark_box'])):
            result = self.edit(**payload)
            item = saved()
            self.assertTrue(item['reviewed'])
            self.assertIsNone(output_issue(item))
            self.assertFalse(item.get('final_source_conflict'))
            self.assertNotIn('两遍', item.get('geometry_note', ''))
            self.assertEqual(item['score_ratio'], .5)
            self.assertEqual(item['mark_box'], payload.get('mark_box', first['mark_box']))
            self.assertEqual(result['review']['total_issues'], 0)
            restore_review_item(self.session, 0, 'Q1', result['before'])
            self.assert_position_hold(saved())
        self.edit(mark_box=second['mark_box'], confirm_position=True)
        self.edit(verdict='incorrect')
        self.assertEqual(saved()['mark_box'], second['mark_box'])
        self.assertIsNone(output_issue(saved()))

    def test_旧记录只认同题两处补写证据或原有专用提示(self):
        first, second = self.rewrites()
        note = '两遍对保留答案的定位范围不一致，请确认最终作答的落点'
        self.row.update(first, geometry_review=True, mapping_note=note, auto_review='unresolved')
        self.assert_position_hold(self.reopen()['results'][0])
        repair_saved_review(self.session.project)
        self.assert_position_hold(self.row)
        # 旧版只改过分，居中覆盖了提示，仍可从原复判记录查到两处不同补写。
        self.row.clear()
        self.row.update(first, teacher_verdict=True, reviewed=True, template_mark_fallback=True)
        self.run['dual_review'] = dict(items={'Q1': dict(first=first, second=second, state='conflict')})
        self.assert_position_hold(self.reopen()['results'][0])
        self.row.update(manual_mark=True, teacher_position=True)
        self.assertIsNone(output_issue(self.reopen()['results'][0]))

    def test_复判和独立仲裁均完成仍须确认不同补写位置(self):
        first, second = self.rewrites()
        initial = dict(self.run, results=[first], grading_mode='precise')
        with patch('core.pipeline.grade_template', side_effect=[dict(results=[second]), dict(results=[first])]):
            result = verify(dict(model='alpha', _grading_mode='precise', _tie_breaker=dict(model='gamma')),
                            dict(model='beta'), initial, [self.q], [], {}, [210, 297],
                            lambda _: None, lambda _: None, scope='all')
        self.assertEqual(result['precision_review']['items']['Q1']['state'], 'resolved')
        self.assert_position_hold(result['results'][0])
        self.assertEqual(result['auto_review_summary']['remaining'], 1)

    def test_缺少复判或只有一处证据不能推断两处冲突(self):
        first, second = self.rewrites()
        for reply in (None, dict(second, model_request_failed=True), dict(second, final_answer_bbox=None),
                      dict(second, final_answer_bbox=[.221, .321, .261, .341])):
            row, state = _merge(first, reply, self.q, precise=True)
            self.assertFalse(row.get('final_source_conflict'))
            self.row.clear()
            self.row.update(row, mark_box=None, position_pending=True, geometry_review=True)
            self.run.update(grading_mode='precise', dual_review=dict(items={'Q1': dict(
                state=state, first=first, second=reply)}))
            reopened = self.reopen()['results'][0]
            self.assertFalse(reopened.get('final_source_conflict'))
            if state == 'missing':
                self.assertTrue(reopened.get('incomplete_review_hold'))
                self.assertIsNotNone(output_issue(reopened))
            self.edit(verdict='incorrect')
            self.assertIsNone(output_issue(self.row))
            self.assertTrue(self.row.get('template_mark_fallback'))
            x, y, u, v = self.row['mark_box']
            self.assertAlmostEqual((x + u) / 2, .3)
            self.assertAlmostEqual((y + v) / 2, .35)

    def test_补写冲突又缺批注框时判空不能自动确认(self):
        first, second = self.rewrites()
        self.row.update(_merge(first, second, self.q)[0], mark_box=None)
        self.edit(is_blank=True)
        self.assertIsNone(self.row['mark_box'])
        self.assert_position_hold(self.row)
        self.edit(mark_box=second['mark_box'], confirm_position=True)
        self.assertIsNone(output_issue(self.reopen()['results'][0]))

    def test_旧版快刷只改分不能自动选点或假装手调(self):
        from core.review import ReviewPane
        first, second = self.rewrites()
        pane = SimpleNamespace(app=SimpleNamespace(project=self.session.project, paper_size=lambda: [210, 297]),
                               run=self.run, save_edits=lambda *_: True, _is_choice=lambda _: False)
        pane._apply_verdict = lambda *args: ReviewPane._apply_verdict(pane, *args)
        for missing in (False, True):
            self.row.clear()
            self.row.update(_merge(first, second, self.q)[0])
            if missing:
                self.row.update(mark_box=None, position_pending=True)
            self.assertTrue(ReviewPane.review_card(pane, self.run, self.row, 'correct'))
            self.assert_position_hold(self.row)
            self.assertFalse(self.row.get('manual_mark'))
            self.assertEqual(self.row['mark_box'], None if missing else first['mark_box'])
            self.assertEqual(ReviewPane.confirm_card_position(pane, self.run, self.row), not missing)
            if missing:
                self.assert_position_hold(self.row)
                self.assertTrue(ReviewPane.place_card_position(pane, self.run, self.row, .37, .33))
            self.assertTrue(self.row['manual_mark'])
            self.assertIsNone(output_issue(self.reopen()['results'][0]))

    def test_先手调不替代缺失复判或解除判分分歧(self):
        first, second = self.rewrites()
        self.row.update(_merge(first, dict(second, verdict='correct'), self.q)[0])
        self.run.update(grading_mode='precise', dual_review=dict(items={'Q1': dict(
            first=first, second=None, state='missing')}))
        self.edit(mark_box=second['mark_box'])
        row = self.reopen()['results'][0]
        self.assertTrue(row['incomplete_review_hold'])
        self.assertFalse(row.get('geometry_review'))
        self.assertFalse(row.get('final_source_conflict'))
        self.assertFalse(row['reviewed'])
        self.assertIsNotNone(output_issue(row))
        self.edit(verdict='incorrect')
        self.assertIsNone(output_issue(self.reopen()['results'][0]))
        self.assertEqual(self.row['mark_box'], second['mark_box'])

    def test_复判缺失错页错题和轻微框差不能补出冲突(self):
        first, second = self.rewrites()
        self.row.update(first, geometry_review=True, teacher_verdict=True)
        for state, other in (('missing', second), ('uncertain', dict(second, id='Q2')),
                             ('uncertain', dict(second, page=2)), ('uncertain', dict(second, model_request_failed=True)),
                             ('agreed', dict(second, final_answer_bbox=[.225, .321, .265, .341]))):
            self.run['dual_review'] = dict(items={'Q1': dict(first=first, second=other, state=state)})
            row = self.reopen()['results'][0]
            self.assertFalse(row.get('final_source_conflict'))
            self.assertIsNone(output_issue(row))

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
