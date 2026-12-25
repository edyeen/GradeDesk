import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from server.review_print_ops import get_review_run, get_review_state, restore_review_item, update_review_item
from server.session import WorkspaceSession


class LiveReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.s = WorkspaceSession(data_dir=Path(temp.name))
        for mock in (patch('server.review_print_ops._checkpoint'), patch.object(self.s, 'state_summary', return_value={})):
            mock.start()
            self.addCleanup(mock.stop)
        questions = [dict(id=q, page=p, answer='B') for q, p in [('Q2', 1), ('Q10', 1), ('QB', 2)]]
        results = [dict(id=q['id'], page=q['page'], mark_box=[.2, .2, .3, .3],
                        transcription='A', verdict='needs_review') for q in questions]
        self.runs = [dict(submission=0, revision=0, coordinate_space='template', results=results)]
        self.s.project.update(
            revision=0, questions=questions, batches=[dict(id='a', name='甲班'), dict(id='b', name='乙班')],
            submissions=[dict(batch_id=bid, mapping=[1, 2]) for bid in ('a', 'b')], runs=self.runs,
        )

    def test_manual_mark_survives_verdict_round_trip(self):
        q = self.s.project['questions'][0]
        q.update(write_box=[.12, .44, .15, .47], answer='>')
        row = self.runs[0]['results'][0]
        row.update(answer_bbox=q['write_box'], verdict='correct', transcription='>')
        anchor = [.126, .418, .148, .432]
        update_review_item(self.s, 0, 'Q2', dict(mark_box=anchor))
        for verdict in ('incorrect', 'correct'):
            update_review_item(self.s, 0, 'Q2', dict(verdict=verdict))
            self.assertEqual(row['mark_box'], anchor)
            self.assertTrue(row['manual_mark'])

    def test_return_to_correct_with_ink_keeps_mark_center_and_pending_conflict(self):
        q = self.s.project['questions'][0]
        q.update(write_box=[.12, .44, .15, .47], answer='>')
        row = self.runs[0]['results'][0]
        row.update(ink_bbox=q['write_box'], verdict='incorrect', transcription='>',
                   mark_box=[.12, .41, .15, .43])
        update_review_item(self.s, 0, 'Q2', dict(verdict='correct'))
        x,y,u,v = row['mark_box']
        self.assertAlmostEqual((x+u)/2, .135)
        self.assertAlmostEqual((y+v)/2, .42)
        row.update(position_pending=True, geometry_review=True, verdict='incorrect')
        update_review_item(self.s, 0, 'Q2', dict(verdict='correct'))
        self.assertTrue(row['position_pending'])
        self.assertTrue(row['geometry_review'])
        self.assertFalse(row['reviewed'])

    def test_queue_keeps_page_order_and_identity_as_other_class_finishes(self):
        self.s.register_project_task('grading')
        state = get_review_state(self.s)
        self.assertTrue(state['working'])
        self.assertEqual([r['id'] for r in state['issues']], ['Q2', 'Q10', 'QB'])
        back = state['issues'][-1]
        self.runs.append(dict(copy.deepcopy(self.runs[0]), submission=1))
        self.s.unregister_project_task('grading')
        state = get_review_state(self.s)
        self.assertFalse(state['working'])
        self.assertEqual([r['batch_id'] for r in state['runs']], ['a', 'b'])
        self.assertEqual(back['review_token'], get_review_run(self.s, 0)['items'][-1]['review_token'])
        payload = dict(transcription='B', verdict='correct', is_blank=False, review_token=back['review_token'])
        edit = update_review_item(self.s, 0, 'QB', payload)
        self.assertEqual(edit['review']['total_issues'], 5)
        row = self.runs[0]['results'][-1]
        self.assertTrue(row['teacher_transcription'])
        self.assertEqual(row['transcription'], 'B')
        self.assertEqual(row['verdict'], 'correct')
        self.assertEqual(self.runs[1]['results'][-1]['transcription'], 'A')
        with self.assertRaises(ValueError):
            update_review_item(self.s, 0, 'QB', payload)
        self.s.project['print_jobs'] = jobs = [dict(batch_id=b, revision=0, side=p)
                                              for b, p in [('a', 1), ('a', 2), ('b', 2)]]
        restored = restore_review_item(self.s, 0, 'QB', edit['before'])
        self.assertEqual(restored['review']['total_issues'], 6)
        self.assertEqual(row['transcription'], 'A')
        self.assertNotIn('_after_token', row)
        self.assertEqual([job.get('stale', False) for job in jobs], [False, True, False])

    def test_regrade_protects_new_run_from_old_verdict_and_undo(self):
        entry = get_review_state(self.s)['issues'][0]
        edit = update_review_item(self.s, 0, 'Q2', dict(verdict='correct', review_token=entry['review_token']))
        self.runs.append(copy.deepcopy(self.runs[0]))
        with self.assertRaises(ValueError):
            restore_review_item(self.s, 0, 'Q2', edit['before'])
        self.runs.pop()
        self.runs[0] = copy.deepcopy(self.runs[0])
        with self.assertRaises(ValueError):
            restore_review_item(self.s, 0, 'Q2', edit['before'])
        with self.assertRaises(ValueError):
            update_review_item(self.s, 0, 'Q2', dict(verdict='incorrect',
                               review_token=edit['run']['items'][0]['review_token']))
        self.assertEqual(self.runs[0]['results'][0]['verdict'], 'correct')

    def test_teacher_verdict_auto_places_corner_mark_without_manual_click(self):
        q = self.s.project['questions'][0]
        q.update(write_box=[.20, .30, .60, .34], number_bbox=[.12, .30, .17, .34])
        row = self.runs[0]['results'][0]
        row.pop('mark_box', None)
        row.update(verdict='needs_review', position_pending=True, geometry_review=True,
                   ink_state='no_ink', ink_bbox=None, is_blank=False)
        self.s.mark_options = {'wrong': 'cross'}
        entry = get_review_state(self.s)['issues'][0]
        update_review_item(self.s, 0, 'Q2', dict(verdict='incorrect', reviewed=True,
                                                 is_blank=False, review_token=entry['review_token']))
        self.assertFalse(row['position_pending'])
        self.assertFalse(row['geometry_review'])
        self.assertTrue(row['reviewed'])
        box = row['mark_box']
        self.assertGreaterEqual(box[0], .20)
        self.assertLessEqual(box[2], .60)
        self.assertAlmostEqual(box[2], .60, places=4)
        self.assertAlmostEqual(box[3], .34, places=4)
        self.assertGreater(box[0], .60 - 5.2 / 195 - .002)
        # Teacher's manual position is never overwritten.
        manual = [.22, .31, .24, .33]
        update_review_item(self.s, 0, 'Q2', dict(mark_box=manual, confirm_position=True))
        update_review_item(self.s, 0, 'Q2', dict(verdict='correct', reviewed=True))
        self.assertTrue(row['manual_mark'])
        self.assertAlmostEqual(row['mark_box'][2], manual[2], places=4)
        self.assertAlmostEqual(row['mark_box'][3], manual[3], places=4)

    def test_teacher_verdict_keeps_existing_ink_mark_position(self):
        q = self.s.project['questions'][0]
        q.update(write_box=[.20, .30, .60, .34], number_bbox=[.12, .30, .17, .34])
        row = self.runs[0]['results'][0]
        ink_mark = [.26, .31, .30, .325]
        for verdict, blank in (('correct', False), ('incorrect', False), ('partial', False), ('incorrect', True)):
            with self.subTest(verdict=verdict, blank=blank):
                row.update(verdict='correct', is_blank=False, uncertain=False,
                           ink_state='ink', ink_bbox=[.265, .312, .295, .323],
                           answer_bbox=[.265, .312, .295, .323],
                           mark_box=ink_mark[:], geometry_review=True,
                           position_pending=False, template_mark_fallback=False,
                           reviewed=False, teacher_verdict=False)
                update_review_item(self.s, 0, 'Q2', dict(
                    verdict=verdict, is_blank=blank, reviewed=True, action='verdict'))
                box = row['mark_box']
                if verdict == 'incorrect' and not blank:
                    # A tick/cross switch may resize around the same ink center, never jump to the corner.
                    self.assertAlmostEqual((box[0] + box[2]) / 2, (ink_mark[0] + ink_mark[2]) / 2, places=3)
                    self.assertAlmostEqual((box[1] + box[3]) / 2, (ink_mark[1] + ink_mark[3]) / 2, places=3)
                    self.assertLess(box[2], .45)
                else:
                    self.assertEqual(box, ink_mark)
                self.assertFalse(row.get('template_mark_fallback'))
                self.assertFalse(row['position_pending'])
                self.assertFalse(row['geometry_review'])
                self.assertTrue(row['reviewed'])

    def test_wrong_then_correct_keeps_ink_mark_position(self):
        q = self.s.project['questions'][0]
        q.update(write_box=[.20, .30, .60, .34], number_bbox=[.12, .30, .17, .34])
        row = self.runs[0]['results'][0]
        ink = [.265, .312, .295, .323]
        row.update(verdict='correct', is_blank=False, uncertain=False,
                   ink_state='ink', ink_bbox=ink, answer_bbox=ink,
                   mark_box=[.26, .31, .30, .325], geometry_review=False,
                   position_pending=False, reviewed=False, teacher_verdict=False)
        update_review_item(self.s, 0, 'Q2', dict(verdict='incorrect', is_blank=False, reviewed=True))
        first = row['mark_box'][:]
        update_review_item(self.s, 0, 'Q2', dict(verdict='correct', is_blank=False, reviewed=True))
        second = row['mark_box'][:]
        self.assertLess(second[2], .45)
        self.assertAlmostEqual((first[0] + first[2]) / 2, (second[0] + second[2]) / 2, places=3)
        self.assertAlmostEqual((first[1] + first[3]) / 2, (second[1] + second[3]) / 2, places=3)
        self.assertFalse(row.get('template_mark_fallback'))

    def test_teacher_flip_display_stays_centered_on_original_mark(self):
        from core.marks import styled_box
        q = self.s.project['questions'][0]
        q.update(write_box=[.20, .30, .60, .34], number_bbox=[.12, .30, .17, .34])
        row = self.runs[0]['results'][0]
        ink = [.265, .312, .295, .323]
        row.update(verdict='correct', is_blank=False, uncertain=False,
                   ink_state='ink', ink_bbox=ink, answer_bbox=ink,
                   mark_box=[.26, .31, .30, .325], geometry_review=False,
                   position_pending=False, reviewed=False, teacher_verdict=False)
        paper = [195, 270]
        opts = {'wrong': 'cross'}
        original = styled_box(row, q, opts, paper)
        center = ((original[0] + original[2]) / 2, (original[1] + original[3]) / 2)
        for verdict in ('incorrect', 'correct'):
            with self.subTest(verdict=verdict):
                update_review_item(self.s, 0, 'Q2', dict(verdict=verdict, is_blank=False, reviewed=True))
                shown = styled_box(row, q, opts, paper)
                self.assertAlmostEqual((shown[0] + shown[2]) / 2, center[0], places=3)
                self.assertAlmostEqual((shown[1] + shown[3]) / 2, center[1], places=3)
                self.assertLess(shown[2], .45)

    def test_teacher_default_mark_scales_only_once_in_display(self):
        from core.layout import default_mark_box
        from core.marks import review_symbol, styled_box
        q = self.s.project['questions'][0]
        q.update(write_box=[.10, .60, .80, .80], bbox=[.08, .50, .90, .90])
        paper = (self.s.project.get('settings') or {}).get('paper') or self.s.equipment['paper']
        opts = {'check_pct': 150, 'wrong_pct': 150, 'wrong': 'cross'}
        self.s.mark_options = opts
        for verdict, blank, mm in (('correct', True, 5.2), ('correct', False, 6.0),
                                   ('incorrect', False, 5.2)):
            with self.subTest(verdict=verdict, blank=blank):
                saved_verdict = 'incorrect' if blank else verdict
                base = default_mark_box(q, saved_verdict, paper, opts)
                self.assertAlmostEqual((base[2] - base[0]) * paper[0], mm, delta=.05)
                row = self.runs[0]['results'][0]
                row.update(mark_box=None, position_pending=True, geometry_review=True,
                           ink_bbox=None, answer_bbox=None, final_answer_bbox=None,
                           is_blank=blank, verdict='needs_review', reviewed=False,
                           teacher_verdict=False, manual_mark=False, teacher_position=False)
                update_review_item(self.s, 0, 'Q2', dict(verdict=verdict, is_blank=blank, reviewed=True))
                self.assertTrue(row['teacher_verdict'])
                self.assertAlmostEqual(row['mark_box'][2] - row['mark_box'][0],
                                       base[2] - base[0], places=5)
                shown = styled_box(row, q, opts, paper)
                self.assertAlmostEqual((shown[2] - shown[0]) / (row['mark_box'][2] - row['mark_box'][0]),
                                       1.5, places=3)
                symbol = review_symbol(row, q, opts, paper)
                self.assertAlmostEqual((symbol['box'][2] - symbol['box'][0]) * paper[0],
                                       mm * 1.5, delta=.1)

    def test_disjoint_final_location_gate_survives_verdict_only_submit(self):
        from core.auto_review import merge_auto_review
        from core.layout import output_issue
        q = dict(self.s.project['questions'][0], answer='A', rubric='A得1分')
        initial = dict(id='Q2', page=1, verdict='correct', reviewed=False, mark_box=[.12, .12, .16, .16],
                       ink_bbox=[.1, .1, .3, .3], transcription='A', is_blank=False,
                       final_answer_bbox=[.1, .1, .2, .2])
        second = dict(initial, final_answer_bbox=[.5, .5, .6, .6])
        merged = merge_auto_review([initial], [second], [q], {'Q2': 'review'})[0][0]
        self.assertTrue(merged['geometry_review'])
        self.assertTrue(merged.get('source_location_conflict'))
        self.assertEqual(output_issue(merged), '位置待确认')
        row = self.runs[0]['results'][0]
        row.clear()
        row.update(merged)
        res = update_review_item(self.s, 0, 'Q2', dict(verdict='correct'))
        self.assertTrue(row['geometry_review'])
        self.assertTrue(row['source_location_conflict'])
        self.assertFalse(row['reviewed'])
        self.assertTrue(res['run']['items'][0]['output_issue'])
        # Explicitly confirming the position clears the gate.
        res = update_review_item(self.s, 0, 'Q2', dict(confirm_position=True))
        self.assertFalse(row['geometry_review'])
        self.assertFalse(row.get('source_location_conflict'))
        self.assertTrue(row['reviewed'])
        self.assertFalse(res['run']['items'][0]['output_issue'])

    def test_teacher_verdict_normalizes_wide_mark_size_without_moving_center(self):
        from core.marks import styled_box
        q = dict(self.s.project['questions'][0], write_box=[.10, .10, .30, .30])
        row = dict(id='Q2', verdict='correct', teacher_verdict=True, mark_box=[.10, .10, .35, .30])
        opts = {'check_pct': 150, 'wrong_pct': 150, 'placement': 'write_br', 'sizing': 'fixed'}
        box = styled_box(row, q, opts, [195., 270.])
        self.assertAlmostEqual((box[0] + box[2]) / 2, .225, places=5)
        self.assertAlmostEqual((box[1] + box[3]) / 2, .20, places=5)
        self.assertAlmostEqual((box[2] - box[0]) * 195., 9.0, delta=.05)
        self.assertAlmostEqual((box[3] - box[1]) * 270., 6.75, delta=.05)
