import copy
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from core.batching import latest_runs
from core.dual_review import _merge, verify
from core.geometry import decode
from core.grading_modes import ink_near_crop_edge
from core.ink import analyze_ink
from core.layout import review_issue
from core.ownership import separate_choice_ink
from core.pipeline import read_group
from core.project_store import load_project
from core.review_cleanup import repair_saved_review


class GuardTests(unittest.TestCase):
    def test_timeout_and_5xx_wait_for_explicit_retry(self):
        valid = json.dumps({'items': [{'id': 'q', 'transcription': 'A', 'uncertain': False}]})
        failures = [TimeoutError(), ('', {'http_status': 503, 'error': 'busy'})]
        logs = []
        with patch('core.engine.call_model', side_effect=[*failures, (valid, {})]) as api:
            for attempts, reason in enumerate(('等待超时','HTTP 503'), 1):
                with self.assertRaisesRegex(ValueError, reason):
                    read_group({'_grading_mode': 'fast'}, 'read', [], ['q'], '学生识别', logs.append)
                self.assertEqual(api.call_count, attempts)
            rows, missing = read_group({'_grading_mode': 'fast'}, 'read', [], ['q'], '学生识别', logs.append)
        self.assertEqual(rows[0]['transcription'], 'A')
        self.assertFalse(missing)
        self.assertEqual(api.call_count, 3)
        self.assertEqual([r['attempt'] for r in logs], [1, 1, 1])

    def test_empty_reply_and_auth_error_stop(self):
        with patch('core.engine.call_model', return_value=('', {'http_status': 200})) as api:
            with self.assertRaises(ValueError):
                read_group({}, 'read', [], ['q'], '拼写转录', lambda _: None)
        api.assert_called_once()
        with patch('core.engine.call_model', return_value=('', {'http_status': 401, 'error': 'invalid'})) as api:
            with self.assertRaises(ValueError):
                read_group({}, 'read', [], ['q'], '学生识别', lambda _: None)
        api.assert_called_once()

    def test_crop_risk_depends_on_owned_overflow_in_either_axis(self):
        q = dict(write_box=[.4, .4, .6, .5])
        crop = [.38, .38, .9955, .52]
        in_box = dict(ink_bbox=[.44, .42, .54, .49], ink_core_fraction=1)
        self.assertFalse(ink_near_crop_edge(q, in_box, crop, 1106, 1531))
        self.assertTrue(ink_near_crop_edge(q, dict(ink_bbox=[.44, .42, .55, .518],
                                                   ink_core_fraction=.8), crop, 1106, 1531))
        self.assertFalse(ink_near_crop_edge(q, dict(ink_bbox=[.44, .42, .64, .49],
                                                    ink_core_fraction=.8), crop, 1106, 1531))

    def test_equal_crop_can_clear_stale_flag_with_checked_ink(self):
        box = [.2, .2, .3, .3]
        read = dict(id='q', verdict='correct', transcription='A', uncertain=False,
                    ink_bbox=box, read_box=box, mark_box=box, crop_ink_checked=True)
        initial = dict(read, verdict='needs_review', geometry_review=True, crop_suspect=True)
        self.assertEqual(_merge(initial, read, {})[1], 'resolved')
        self.assertEqual(_merge(initial, dict(read, crop_ink_checked=False), {})[1], 'uncertain')

    def test_failed_first_pass_requires_two_independent_results(self):
        box = [.2, .2, .3, .3]
        base = dict(id='q', verdict='needs_review', model_request_failed=True)
        result = dict(id='q', verdict='incorrect', transcription='B', uncertain=False,
                      is_blank=False, mark_box=box, ink_bbox=box, reason='不匹配')
        self.assertEqual(_merge(base, result, {})[1], 'missing')
        self.assertEqual(_merge(base, result, {}, recovery=dict(result))[1], 'resolved')
        self.assertEqual(_merge(base, result, {}, recovery=dict(result, transcription='C'))[1], 'conflict')
        self.assertEqual(_merge(base, result, {}, recovery=dict(result, other_choice_box=box))[1], 'uncertain')


@unittest.skipUnless(os.environ.get('GRADEDESK_U4_SAMPLE'), '需要本地 U4 Extend 原项目')
class U4GuardRegressions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.project = load_project(Path(os.environ['GRADEDESK_U4_SAMPLE']))
        cls.runs = latest_runs(cls.project, cls.project['submissions'][0]['batch_id'])

    def test_real_spots_print_and_previous_row_strokes(self):
        # Paper 004, row 3 has no second glyph. The other listed rows do.
        cases = [
            (15, 1, 1, [2, 4], []), (4, 1, 1, [2], []), (39, 2, 3, [2, 5], []),
            (7, 2, 3, [3], []), (21, 2, 3, [1, 4, 5], [1, 4]),
            (4, 2, 3, list(range(1, 11)), [1, 2, 4, 5, 6, 7, 8, 9, 10]),
        ]
        for number, page, group, items, flagged in cases:
            run = self.runs[number-1]
            peers = [q for q in self.project['questions'] if q['page']==page]
            ref = decode(self.project['blank'][page-1])
            scan = decode(run['review_pages'][str(page)])
            ink = analyze_ink(ref, scan, peers, run['registrations'][str(page)])
            questions = {q['id']: q for q in peers}
            for item in items:
                key = f'P{page}:P{page}-Q{group}-{item}'
                with self.subTest(paper=number, id=key):
                    self.assertEqual(bool(separate_choice_ink(questions[key], peers, scan, ref, ink)), item in flagged)

    def test_repair_saved_false_holds_and_preserve_real_ambiguity(self):
        project = copy.deepcopy(self.project)
        runs = latest_runs(project, project['submissions'][0]['batch_id'])
        def row(n,key):
            return next(r for r in runs[n-1]['results'] if r['id']==key)
        manual = row(1,'P1:P1-Q1-1')['mark_box'][:]
        repair_saved_review(project)
        for number,key in ((15,'P1:P1-Q1-2'),(15,'P1:P1-Q1-4'),(39,'P2:P2-Q3-5'),
                           (1,'P1:P1-Q1-1'),(3,'P1:P1-Q1-2'),(4,'P1:P1-Q1-2'),
                           (39,'P2:P2-Q3-2'),(21,'P2:P2-Q3-5'),(7,'P2:P2-Q3-3')):
            with self.subTest(paper=number, id=key):
                self.assertFalse(review_issue(row(number,key)))
        self.assertEqual(row(1,'P1:P1-Q1-1')['mark_box'], manual)
        self.assertTrue(review_issue(row(14,'P1:P1-Q1-1')))
        for n in (1,4,5,10):
            self.assertTrue(review_issue(row(4,f'P2:P2-Q3-{n}')))

    def test_p007_failed_rows_use_recorded_review_and_a_second_independent_read(self):
        # Replay the stored A/B/A against real scan geometry and exercise
        # two independent calls through the pipeline with a fake transport.
        ids = {f'P1:P1-Q2-{n}' for n in (1,2,4)}
        run = copy.deepcopy(self.runs[6])
        run['results'] = [r for r in run['results'] if r['id'] in ids]
        run['original_results'] = [r for r in run['original_results'] if r['id'] in ids]
        stored = {key:run['dual_review']['items'][key]['second']['transcription'] for key in ids}
        reviewer = {'model':'review', 'provider':'test', 'url':'https://example.invalid'}
        grader = {**reviewer, 'model':'primary', '_grading_mode':'fast'}
        prepared = {int(k):(v,run['registrations'][k]) for k,v in run['review_pages'].items()}
        def answer(config,prompt,images):
            self.assertEqual({im['name'] for im in images},ids)
            return json.dumps({'items':[{'id':im['name'],'transcription':stored[im['name']],
                                         'uncertain':False,'is_blank':False}
                                        for im in images]}), {}
        with patch('core.engine.call_model',side_effect=answer) as call:
            result = verify(grader,reviewer,run,self.project['questions'],self.project['blank'],
                            self.project['submissions'][6],[195,270],lambda _:None,lambda _:None,
                            prepared=prepared)
        self.assertEqual(call.call_count,2)
        self.assertEqual(call.call_args_list[1].args[0]['model'],'primary')
        self.assertIn('独立补读',call.call_args_list[1].args[1])
        self.assertEqual({r['id']:r['transcription'] for r in result['results']},stored)
        self.assertTrue(all(r['verdict']=='incorrect' and not review_issue(r) for r in result['results']))
