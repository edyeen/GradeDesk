import os
import unittest
from pathlib import Path

from core.project_store import load_project
from core.answer_location import ink_row_center
from core.layout import output_issue, place_mark, review_issue
from core.reference_migration import _question
from core.review_cleanup import repair_saved_review


class SafeMarkTests(unittest.TestCase):
    def setUp(self):
        self.question = {'id': 'q', 'type': '选择题', 'answer': 'A',
                         'write_box': [.20, .20, .30, .22]}
        self.paper = [195, 270]

    def test_row_center_validation_and_migration(self):
        for value in (.30, None, float('nan'), '0.3'):
            q = dict(self.question, ink_row_y=value)
            self.assertAlmostEqual(ink_row_center(q), .21)
        self.assertAlmostEqual(ink_row_center(dict(self.question, ink_row_y=.215)), .215)

        frame = dict(matrix=[[1, 0, 0], [0, 1, 50]], source_size=[1000, 1000],
                     target_size=[1000, 1000])
        migrated = _question(dict(self.question, ink_row_y=.30), frame)
        self.assertAlmostEqual(migrated['ink_row_y'], .26)

    def test_clear_verdict_receives_bounded_template_mark(self):
        for verdict in ('correct', 'incorrect'):
            for evidence in ({'ink_core_fraction': .8}, {'ink_review_reason': 'scan_quality'},
                             {'ink_review_reason': 'ownership'}):
                with self.subTest(verdict=verdict, evidence=evidence):
                    row = dict(id='q', verdict=verdict, uncertain=False,
                               geometry_review=True, position_pending=True, **evidence)
                    place_mark(row, self.question, self.paper)
                    self.assertFalse(review_issue(row))
                    self.assertTrue(row['template_mark_fallback'])
                    x, y, u, v = row['mark_box']
                    self.assertTrue(.20 <= x < u <= .30 and .20 <= y < v <= .22)
                    self.assertEqual(row['verdict'], verdict)
                    self.assertFalse(row['reviewed'])
                    self.assertIsNone(output_issue(row))

    def test_answer_uncertainty_and_conflicts_remain_queued(self):
        base = dict(id='q', verdict='correct', uncertain=False, geometry_review=True,
                    ink_bbox=[.225, .203, .245, .218], ink_core_fraction=.9)
        for flags in ({'verdict': 'needs_review'}, {'is_blank': True}, {'uncertain': True},
                      {'revision_state': 'replaced'}, {'revision_state': 'ambiguous'},
                      {'source_location_conflict': True}, {'crop_suspect': True}):
            with self.subTest(flags=flags):
                row = dict(base, **flags)
                place_mark(row, self.question, self.paper)
                self.assertTrue(review_issue(row))
                self.assertFalse(row.get('template_mark_fallback'))

    def test_missing_ink_coordinate_defaults_to_answer_box_corner(self):
        q = {'id': 'q', 'write_box': [.20, .30, .60, .34], 'number_bbox': [.12, .30, .17, .34]}
        for verdict in ('correct', 'incorrect'):
            row = dict(id='q', verdict=verdict, uncertain=False, ink_state='no_ink',
                       ink_bbox=None, is_blank=False, position_pending=True, geometry_review=True)
            place_mark(row, q, self.paper)
            self.assertFalse(row['position_pending'])
            self.assertFalse(row['geometry_review'])
            self.assertTrue(row['template_mark_fallback'])
            self.assertAlmostEqual(row['mark_box'][2], .60, places=4)
            self.assertAlmostEqual(row['mark_box'][3], .34, places=4)
            self.assertGreater(row['mark_box'][0], .50)
        blank = dict(id='q', verdict='incorrect', uncertain=False, ink_state='no_ink',
                     ink_bbox=None, is_blank=True)
        place_mark(blank, q, self.paper)
        self.assertFalse(blank['position_pending'])
        self.assertAlmostEqual(blank['mark_box'][2], .60, places=4)
        self.assertGreater(blank['mark_box'][0], .50)
        # Review holds still require the teacher to decide; note is accurate.
        held = dict(id='q', verdict='needs_review', uncertain=False, ink_state='uncertain',
                    ink_bbox=None, is_blank=False)
        place_mark(held, q, self.paper)
        self.assertTrue(held['position_pending'])
        self.assertTrue(review_issue(held))
        self.assertIn('答题框右下角', held['geometry_note'])


@unittest.skipUnless(os.environ.get('GRADEDESK_U4_SAMPLE'), '需要本地 U4 Extend 原项目')
class U4SavedMarkTests(unittest.TestCase):
    def test_original_ink_and_saved_cases_keep_unlocated_revisions(self):
        from core.geometry import decode
        from core.ink import analyze_ink
        paper_ids = {
            3: [3], 6: [1], 12: [3], 13: [3], 14: [3], 15: [3],
            17: [4], 27: [2, 4], 31: [4],
        }
        path = Path(os.environ['GRADEDESK_U4_SAMPLE'])
        project = load_project(path)
        latest = {r['submission']+1:r for r in project['runs']
                  if r['revision']==project['revision'] and not r.get('comparison_only')}
        qid = 'P1:P1-Q1-3'
        peers = [q for q in project['questions'] if q['page']==1]
        run = latest[3]
        evidence = analyze_ink(decode(project['blank'][0]), decode(run['review_pages']['1']),
                               peers, run['registrations']['1'])
        self.assertEqual(evidence[qid]['ink_state'], 'ink')
        self.assertNotEqual(evidence[qid]['ink_review_reason'], 'ownership')
        before = {(n,r['id']):r['verdict'] for n,run in latest.items() for r in run['results']}
        repair_saved_review(project)
        for n, items in paper_ids.items():
            rows = {r['id']:r for r in latest[n]['results']}
            for item in items:
                key = f'P1:P1-Q1-{item}'
                with self.subTest(paper=n, question=key):
                    self.assertFalse(review_issue(rows[key]))
                    self.assertIsNotNone(rows[key]['mark_box'])
                    self.assertEqual(rows[key]['verdict'], before[n,key])
        for paper,number in ((18,2),(21,4)):
            row=next(r for r in latest[paper]['results'] if r['id']==f'P1:P1-Q1-{number}')
            self.assertTrue(review_issue(row))
            self.assertEqual(row['revision_state'],'replaced')
            self.assertIsNone(row['final_answer_bbox'])
        for n,run in latest.items():
            for row in run['results']:
                prior=before[n,row['id']]
                if prior in ('correct','incorrect'):
                    self.assertEqual(row['verdict'],prior)
        self.assertEqual(repair_saved_review(project)[0], 0)
