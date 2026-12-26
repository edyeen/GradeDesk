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

    def test_legacy_verdict_change_maps_only_template_anchors(self):
        run = self.runs[0]
        run['registrations'] = {'2': dict(print_frame=dict(
            matrix=[[.8, 0, 50], [0, .8, 50]], source_size=[1000, 1000], target_size=[1000, 1000]))}
        for i, verdict, expected in [(0, 'correct', [.6, .4]), (2, 'correct', [.53, .37]), (2, 'partial', [.53, .37])]:
            q = self.s.project['questions'][i]
            q.update(type='填空', answer='12', write_box=[.2, .2, .6, .4])
            row = run['results'][i]
            row.update(verdict='incorrect', mark_box=[.18, .23, .45, .36])
            update_review_item(self.s, 0, q['id'], dict(verdict=verdict))
            self.assertEqual(row['mark_box'][2:], expected)
            self.assertEqual(q['write_box'], [.2, .2, .6, .4])
        saved = [.3, .32, .36, .35]
        row.update(manual_mark=True, mark_box=saved[:], verdict='incorrect')
        update_review_item(self.s, 0, 'QB', dict(verdict='partial'))
        self.assertEqual(row['mark_box'], saved)

    def test_blank_uses_paper_number_before_mapped_template_fallback(self):
        self.runs[0]['registrations'] = {'1': dict(print_frame=dict(
            matrix=[[.8, 0, 50], [0, .8, 50]], source_size=[1000, 1000], target_size=[1000, 1000]))}
        for i, cx in enumerate((.37, .7)):
            q = self.s.project['questions'][i]
            q.update(number_bbox=[.38, .2, .42, .24])
            row = self.runs[0]['results'][i]
            row.pop('mark_box')
            if i:
                row['print_number_bbox'] = [.68, .21, .72, .25]
            update_review_item(self.s, 0, q['id'], dict(is_blank=True))
            x, _, u, _ = row['mark_box']
            self.assertAlmostEqual((x + u) / 2, cx)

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
