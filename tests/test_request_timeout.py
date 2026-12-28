"""Synthetic papers and stubbed HTTP only. Never contact a model service."""
import io
import json
import unittest
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock, patch
from urllib.error import HTTPError

import numpy as np

from core.auto_review import grade_with_review, recheck_completed
from core.engine import call_model
from core.geometry import encode
from core.layout import enforce_run_review_holds
from core.regrade import retry_ids
from core.review_fast import _reading_text
from core.spending import guarded_call


PAPER = [195, 270]
Q = dict(id='q', page=1, label='1', type='单项选择', prompt='Select one.',
         answer='D', rubric='选D', confirmed=True, write_box=[.2, .2, .24, .24])


def reading(letter):
    reply = dict(id='q', transcription=letter, is_blank=False, uncertain=False, answer_bbox=[.3,.3,.6,.6])
    return json.dumps({'items': [reply]}), dict(http_status=200, usage={'total_tokens': 7})


def route(model):
    return dict(model=model, url='https://mock.invalid/v1', key='example-key')


class RequestFailureTests(unittest.TestCase):
    def grade(self, mode, questions=None):
        page = encode(np.full((540, 390, 3), 255, np.uint8))
        page.update(pdf_mm=PAPER, paper_reference='physical_blank_v093')
        config = dict(route('primary'), _grading_mode=mode, _tie_breaker=route('arbiter'))
        reviewer = route('reviewer') if mode == 'precise' else None
        self.logs = []
        ink = {'q': dict(ink_state='ink', ink_bbox=[.21,.21,.23,.23])}
        with patch('core.pdf_reference.register_clean', return_value=(page, {'mode':'clean_affine'})), \
             patch('core.ink.analyze_ink', return_value=ink):
            return grade_with_review(config, questions or [Q], [page], {'mapping':[1], 'pages':[page]},
                                     PAPER, self.logs.append, reviewer=reviewer, scope='all')

    def test_real_transport_failure_does_not_trigger_automatic_grading_or_review(self):
        for mode in ('fast','precise'):
            for error in ('等待超时','HTTP 403'):
                with self.subTest(mode=mode, error=error), patch('urllib.request.build_opener') as opener:
                    forbidden = HTTPError('https://mock.invalid', 403, 'Forbidden', {}, io.BytesIO(b'private-body'))
                    send = opener.return_value.open
                    send.side_effect = forbidden if error == 'HTTP 403' else TimeoutError()
                    run = self.grade(mode)
                    send.assert_called_once()
                    self.assertEqual([r['stage'] for r in self.logs], ['学生识别'])
                    row, = run['results']
                    self.assertTrue(row['model_request_failed'])
                    self.assertFalse(row['is_blank'])
                    self.assertEqual(row['verdict'], 'needs_review')
                    message = _reading_text(run, row, run['original_results'][0])
                    self.assertIn(error, message)
                    self.assertIn('网关拒绝' if error == 'HTTP 403' else '计费', message)
                    for invalid in ('private-body','看不清','未作答','上限不足'):
                        self.assertNotIn(invalid, message)
                    self.assertEqual(retry_ids(run, [Q], [1]), {'q'})
                    row.update(teacher_verdict=True, reviewed=True, verdict='correct')
                    enforce_run_review_holds(run)
                    self.assertEqual(row['verdict'], 'correct')
                    self.assertEqual(retry_ids(run, [Q], [1]), set())

    def test_grade_failure_keeps_reading_and_redacts_secret_per_stage(self):
        q = dict(Q, type='问答', answer='sunny', prompt='Weather?', rubric='answer weather')
        other = dict(q, id='r', label='2', write_box=[.2,.4,.24,.44])
        error = 'HTTP 403 Authorization: Bearer mock-private-credential'
        with patch('core.engine._call_model_network', side_effect=[reading('A'), ('',dict(error=error))]) as api:
            run = self.grade('precise', [q,other])
        self.assertEqual(api.call_count, 2)
        self.assertEqual([r['stage'] for r in self.logs], ['学生识别','判分'])
        first, missing = run['results']
        self.assertEqual(first['transcription'], 'A')
        self.assertIn('HTTP 403', first['reason'])
        self.assertNotIn('mock-private-credential', str(first))
        self.assertIn('缺题', missing['reason'])
        self.assertNotIn('403', missing['reason'])
        for row in (first,missing):
            self.assertTrue(row['model_request_failed'])
            self.assertEqual(row['verdict'], 'needs_review')
            self.assertFalse(row['is_blank'])

    def test_failed_independent_review_does_not_confirm_first_deduction_or_call_arbiter(self):
        with patch('core.engine._call_model_network', side_effect=[reading('A'), ('',dict(http_status=403))]) as api:
            run = self.grade('precise')
        self.assertEqual(api.call_count, 2)
        row, = run['results']
        original, = run['original_results']
        self.assertEqual(original['verdict'], 'incorrect')
        self.assertEqual(row['verdict'], 'needs_review')
        self.assertTrue(row['incomplete_review_hold'])
        self.assertIn('HTTP 403', row['reason'])
        self.assertIn('请求失败', _reading_text(run, row, original))
        self.assertEqual(run['dual_review']['items']['q']['state'], 'missing')
        self.assertEqual(retry_ids(run, [Q], [1]), {'q'})

    def test_readable_response_with_unclear_or_blank_is_distinct_from_request_failure(self):
        for blank, expected in [(True,'未作答'), (False,'看不清')]:
            row = dict(id='q', is_blank=blank, transcription='', uncertain=not blank)
            self.assertIn(expected, _reading_text({}, row, row))
            self.assertNotIn('请求失败', _reading_text({}, row, row))

    def test_genuine_disagreement_can_reach_arbiter_but_timeout_keeps_it_pending(self):
        replies = [reading('A'), reading('D'), ('', dict(transport_failure='等待超时'))]
        with patch('core.engine._call_model_network', side_effect=replies) as api:
            run = self.grade('precise')
        self.assertEqual([c.args[0]['model'] for c in api.call_args_list], ['primary','reviewer','arbiter'])
        self.assertEqual(run['dual_review']['items']['q']['state'], 'conflict')
        self.assertEqual(run['precision_review']['items']['q']['state'], 'missing')
        self.assertIn('等待超时', run['precision_review']['error'])
        self.assertEqual(run['results'][0]['verdict'], 'needs_review')
        self.assertNotIn('score_ratio', run['results'][0])

    def test_failed_rewrite_reader_cannot_cascade_to_another_model(self):
        page = np.full((540,390,3), 255, np.uint8)
        row = dict(id='q', page=1, verdict='needs_review', transcription='B',
                   revision_state='replaced', ink_bbox=[.21,.21,.23,.23])
        initial = dict(results=[row], original_results=[row])
        with patch('core.engine._call_model_network', return_value=('',dict(http_status=403))) as api, \
             patch('core.revision_agent._page_inputs', return_value={1:(page,page,[Q])}):
            run = recheck_completed(dict(route('primary'), _grading_mode='precise'), initial, [Q],
                                    [], {}, PAPER, lambda _:None, lambda _:None, reviewer=route('reviewer'), scope='all')
        api.assert_called_once()
        self.assertTrue(run['results'][0]['model_request_failed'])
        self.assertIn('HTTP 403', run['results'][0]['reason'])

    def test_no_fallback_on_timeout_partial_output_or_billed_rate_limit(self):
        for record in [dict(transport_failure='等待超时', usage={'total_tokens':2}),
                       dict(http_status=408), dict(http_status=403), dict(http_status=429,usage={'total_tokens':2}),
                       dict(http_status=429,output='partial'), dict(http_status=503), dict(http_status=200,error='bad JSON')]:
            cfg = dict(route('relay'), key='one,two', _review_fallback=route('alternate'))
            with self.subTest(record=record), patch('core.engine._call_model_network', return_value=('',record)) as send:
                _, log = call_model(cfg, 'read', [])
                send.assert_called_once()
                self.assertNotIn('fallback_model', log)
                self.assertEqual(cfg['_meter']['tokens'], record.get('usage',{}).get('total_tokens',0))

    def test_repeated_5xx_cools_key_without_resending(self):
        cfg = dict(route('primary'), key='one,two')
        send = Mock(side_effect=lambda *_: ('',dict(http_status=503)))
        for i in range(3):
            guarded_call(cfg, str(i), [], send)
        self.assertEqual(send.call_count, 3)
        self.assertEqual(next(iter(cfg['_api_pools'].values())).summary()[1], 1)

    def test_concurrent_waiter_shares_failure_but_later_manual_call_can_succeed(self):
        cfg = route('primary')
        started, joined = Event(), Event()
        class Flight(Future):
            def result(self, *args, **kwargs):
                joined.set()
                return super().result(*args, **kwargs)
        def timeout(*args):
            started.set()
            self.assertTrue(joined.wait(3))
            return '{}', dict(transport_failure='等待超时', usage={'total_tokens':3})
        with patch('core.spending.Future', Flight), ThreadPoolExecutor(2) as pool:
            one = pool.submit(guarded_call, cfg, 'read', [], timeout)
            self.assertTrue(started.wait(3))
            two = pool.submit(guarded_call, cfg, 'read', [], timeout)
            self.assertEqual(one.result()[1]['transport_failure'], '等待超时')
            self.assertEqual(two.result()[1]['usage']['total_tokens'], 0)
        self.assertEqual(cfg['_meter'], {'calls':1,'tokens':3})
        self.assertFalse(cfg['_cache'])
        manual = Mock(return_value=('{"ok":true}',dict(http_status=200)))
        guarded_call(cfg, 'read', [], manual)
        self.assertTrue(guarded_call(cfg, 'read', [], manual)[1]['cached'])
        manual.assert_called_once()
