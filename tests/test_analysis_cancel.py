"""Local task cancellation and transport races, without external requests."""
import json
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from core import engine
from core.geometry import encode
from core.spending import guarded_call, SpendingStop
from core.vision_layout import ENDPOINT
from server import workflow_ops
from server.tasks import TaskManager


class AnalysisCancellation(unittest.TestCase):
    def test_parallel_analysis_stops_without_late_commit(self):
        release = threading.Event()
        stopped = threading.Event()
        both = threading.Barrier(3)
        calls = []
        pending = []

        def answer(symbol):
            question = dict(id='Q1', label='1', page=1, type='填空题', prompt='1/5 ○ 3/5',
                            answer=symbol, rubric='比较大小', needs_context=False, bbox=[.3,.2,.4,.3])
            return json.dumps({'items': [], 'questions': [question]}), {'http_status':200}

        def stall(config, prompt, pages):
            if config['model'] == 'retry':
                return answer('<')
            calls.append(config['model'])
            pending.append(threading.current_thread())
            both.wait(4)
            release.wait(4)
            return answer('>')

        project = {'blank':[encode(np.full((500,400,3),255,'uint8'))],
                   'teacher_answer_source':True, 'questions':[{'id':'keep'}],
                   'runs':[{'results':[{'teacher_verdict':True}]}]}
        session = SimpleNamespace(project=project, _lock=threading.RLock(), project_generation=1,
                                  register_project_task=Mock(), unregister_project_task=lambda _:stopped.set(),
                                  same_project_target=lambda *a: True)
        config = dict(provider='Qwen', model='qwen3.8-max', url=ENDPOINT, key='test')
        tasks = TaskManager()
        self.addCleanup(tasks.shutdown)
        retry = dict(config, url='https://example.invalid', model='retry')
        with patch.object(workflow_ops,'_answer_config',side_effect=[config, retry]), \
             patch.object(workflow_ops,'validate_connection'), \
             patch.object(workflow_ops,'_checkpoint') as checkpoint, \
             patch('core.vision_layout.primary_layout',side_effect=lambda qs,*args:(qs,[],'')), \
             patch.object(engine,'_call_model_network',side_effect=stall):
            task = workflow_ops.start_analyze_task(session,tasks)
            key = task['id']
            try:
                both.wait(4)
                events = tasks.iter_events(key)
                next(events)
                start = time.monotonic()
                tasks.cancel(key)
                self.assertTrue(stopped.wait(.6))
                self.assertIn('cancelled', next(events))
                self.assertLess(time.monotonic()-start, .8)
                self.assertEqual(tasks.get(key)['status'], 'cancelled')
                self.assertEqual(project['questions'], [{'id':'keep'}])
                self.assertNotIn('drafts', project)
                self.assertNotIn('records', project)
                checkpoint.assert_not_called()
                stopped.clear()
                fresh = workflow_ops.start_analyze_task(session,tasks)
                self.assertTrue(stopped.wait(2))
                result = tasks.get(fresh['id'])
                self.assertEqual(result['status'], 'done', result)
                self.assertEqual(project['questions'][0]['answer'], '<')
            finally:
                release.set()
            for thread in pending:
                thread.join(2)
                self.assertFalse(thread.is_alive())
            self.assertCountEqual(calls, ['qwen4-max','qwen3.8-max'])
            self.assertEqual(project['questions'][0]['answer'], '<')
            self.assertTrue(project['runs'][0]['results'][0]['teacher_verdict'])
            self.assertEqual([d['model'] for d in project['drafts']], ['retry'])
            self.assertEqual(len(project['records']), 1)
            self.assertEqual(config['_cache'], {})
            self.assertEqual(config['_inflight'], {})
            checkpoint.assert_called_once()

    def test_cancel_before_dispatch_and_normal_response(self):
        stop = threading.Event()
        config = dict(_cancel_event=stop, model='dummy')
        transport = Mock(return_value=('{"items":[]}', {'http_status':200}))
        self.assertEqual(guarded_call(config,'first',[],transport)[0], '{"items":[]}')
        stop.set()
        for text in ('first', 'new'):
            with self.assertRaises(SpendingStop):
                guarded_call(config,text,[],transport)
        transport.assert_called_once()
        self.assertEqual(config['_meter']['calls'], 1)

    def test_cancel_before_key_failover(self):
        stop = threading.Event()
        config = dict(_cancel_event=stop, key='dummy1\ndummy2')
        def fail(*args):
            stop.set()
            return '', {'http_status':429}
        with self.assertRaises(SpendingStop):
            guarded_call(config,'first',[],fail)
        self.assertEqual(config['_meter']['calls'], 1)
        self.assertFalse(config['_cache'])

    def test_cancel_during_key_cooldown(self):
        from concurrent.futures import ThreadPoolExecutor
        stop = threading.Event()
        config = dict(_cancel_event=stop, key='dummy')
        transport = Mock(return_value=('', {'http_status':429}))
        guarded_call(config, 'first', [], transport)
        pool, = config['_api_pools'].values()
        pool.until['dummy'] = time.monotonic() + 1.2
        waiting = threading.Event()
        acquire = pool.acquire

        def observe(*args, **kwargs):
            waiting.set()
            return acquire(*args, **kwargs)

        with patch.object(pool, 'acquire', side_effect=observe), ThreadPoolExecutor(1) as worker:
            future = worker.submit(guarded_call, config, 'next', [], transport)
            self.assertTrue(waiting.wait(.6))
            stop.set()
            with self.assertRaises(SpendingStop):
                future.result(timeout=.6)
        transport.assert_called_once()
        self.assertFalse(config['_inflight'])
        self.assertFalse(config['_cache'])

    def test_cancel_between_local_registration_samples(self):
        from core.teacher_layout import aligned_samples
        stop = threading.Event()
        page = encode(np.full((400, 300, 3), 255, 'uint8'))
        project = {'blank':[page], 'submissions':[dict(pages=[page], mapping=[1]) for _ in range(8)]}
        def register(*args):
            stop.set()
            raise ValueError('skip')
        with patch('core.scan_alignment.prepare_submission', side_effect=register) as prepare:
            self.assertEqual(aligned_samples(project, cancel=stop), {})
            prepare.assert_called_once()
