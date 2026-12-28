"""Resume real grading tasks with synthetic scans and an offline transport."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from core.geometry import encode
from server import workflow_ops
from server.review_print_ops import run_face_pdf, update_review_item
from server.session import WorkspaceSession
from server.tasks import TaskManager


class GradeResumeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.session = WorkspaceSession(self.root)
        self.enterContext(patch.object(self.session.local_preferences, 'save_models'))
        self.tasks = TaskManager()
        self.addCleanup(self.tasks.shutdown)
        sheet = np.full((891, 630, 3), 255, dtype=np.uint8)
        blank = dict(encode(sheet), paper_reference='physical_blank_v093', pdf_mm=[210, 297])
        sheet[190:203, 100:165] = 0
        page = encode(sheet, '答卷')
        self.session.project.update(blank=[blank], settings={'paper': [210, 297]},
                                    pending_scan={'fronts': [page]}, layout_engine_version=86)
        workflow_ops.add_question(self.session, {
            'id': 'Q1', 'type': '问答', 'prompt': '为什么要节约用水？',
            'answer': '水资源有限', 'rubric': '说明资源有限即可', 'confirm': True,
            'write_box': [.14, .20, .60, .24],
        })
        workflow_ops.approve_question_layout(self.session)
        self.batch = workflow_ops.commit_pending_batch(self.session, name='续批')['batch_id']
        self.enterContext(patch('core.scan_alignment.prepare_submission', return_value={
            1: (page, {'alignment_checked': True}),
        }))
        self.enterContext(patch('core.ink.analyze_ink', return_value={
            'Q1': {'ink_state': 'ink', 'ink_bbox': [.158, .213, .262, .228], 'ink_core_fraction': 1.0},
        }))
        self.calls = []
        self.enterContext(patch('core.engine._call_model_network', side_effect=self.transport))

    def transport(self, config, prompt, pages):
        model = config['model']
        self.calls.append((model, 'read' if pages else 'score'))
        if model == 'offline-reviewer':
            return '', {'error': '复核服务连接中断', 'transport_failure': '连接中断或接收失败'}
        if pages:
            item = dict(id='Q1', transcription='可用的淡水有限', is_blank=False, uncertain=False, note='')
        else:
            verdict = 'incorrect' if model in ('judge-new', 'review-disagrees') else 'correct'
            item = dict(id='Q1', verdict=verdict, reason=model)
        return json.dumps({'items': [item]}), {'http_status': 200, 'finish_reason': 'stop',
                                               'usage': {'total_tokens': 10}, 'seconds': .01}

    def grade(self, limit, *, judge='arbiter', reviewer='review-disagrees', direct=False, full=False, selected=None):
        def stage(model):
            return {'vendor': 'ollama', 'model': model, 'thinking': 'off',
                    'vision': 'no' if model.startswith('judge-') else 'yes'}

        self.session.save_model_settings({
            'fields': {'call_limit': str(limit), 'parallel_limit': '1'},
            'hub': {'enabled': True, 'preset': 'single_direct' if direct else 'custom_stages',
                    'active_vendor': 'ollama', 'vendors': {'ollama': {'enabled': True, 'model': 'primary'}},
                    'stages': {'primary': stage('primary'), 'review': stage(reviewer), 'judge': stage(judge)}},
        })
        task = workflow_ops.start_grade_task(self.session, self.tasks, self.batch, mode='precise', full=full,
                                             submission_index=selected)
        for _ in self.tasks.iter_events(task['id']):
            pass
        snap = self.tasks.get(task['id'])
        self.assertEqual(snap['status'], 'done', snap)
        self.assertEqual(snap['result']['failures'], [])
        return snap['result']

    def export(self):
        return run_face_pdf(self.session, batch_id=self.batch, side=1, action='export', folder=str(self.root))

    def test_trial_uses_only_this_task_and_does_not_extrapolate_cache_hits(self):
        project = self.session.project
        project.setdefault('records', []).append({'usage': {'total_tokens': 99999}})
        for i in range(1, 4):
            sub = copy.deepcopy(project['submissions'][0])
            sub.update(id=f'sample-{i}', name=f'匿名卷{i}')
            project['submissions'].append(sub)
        first = self.grade(20, direct=True, selected=0)['trial']
        self.assertEqual(first['project_id'], project['project_id'])
        self.assertEqual(first['batch_id'], self.batch)
        self.assertEqual(first['remaining_sheets'], 3)
        self.assertEqual(first['known_tokens'], len(self.calls) * 10)
        self.assertEqual(first['estimated_tokens'], first['known_tokens'] * 3)
        self.assertNotIn('trial', project['runs'][0])
        second = self.grade(20, direct=True, selected=1)['trial']
        self.assertEqual(second['remaining_sheets'], 2)
        self.assertGreater(second['cached'], 0)
        self.assertIsNone(second['known_tokens'])
        self.assertIsNone(second['estimated_tokens'])
        self.assertNotIn('trial', self.grade(20, direct=True))

    def test_partial_and_resumed_trials_are_not_fresh_samples(self):
        project = self.session.project
        duplicate = copy.deepcopy(project['submissions'][0])
        duplicate.update(id='another', name='匿名卷')
        project['submissions'].append(duplicate)
        for limit in (2, 20):
            result = self.grade(limit, selected=0)
            trial = result['trial']
            self.assertFalse(trial['complete_sample'])
            self.assertEqual(trial['pending'], result['current_remaining'])
            self.assertIsNone(trial['estimated_tokens'])
            self.assertIsNone(trial['estimated_pending'])

    def test_changed_text_judge_cannot_pass_using_the_previous_score(self):
        self.assertEqual(self.grade(2, judge='judge-old', reviewer='review-agrees')['partial'], 1)
        self.session.open_project(str(self.session.path))
        resumed = self.grade(10, judge='judge-new', reviewer='review-agrees')
        self.assertIn(('judge-new', 'score'), self.calls)
        self.assertEqual(self.calls.count(('primary', 'read')), 1)
        self.assertEqual(resumed['remaining'], 1)
        run = self.session.project['runs'][0]
        self.assertEqual(run['original_results'][0]['verdict'], 'incorrect')
        self.assertEqual(run['results'][0]['verdict'], 'needs_review')
        with self.assertRaises(ValueError):
            self.export()
        fresh = self.grade(10, judge='judge-new', reviewer='review-agrees', full=True)
        self.assertEqual(fresh['remaining'], resumed['remaining'])
        with self.assertRaises(ValueError):
            self.export()

    def test_new_reviewer_agreement_retires_missing_arbitration(self):
        self.assertEqual(self.grade(4)['partial'], 1)
        self.assertEqual(self.session.project['runs'][0]['precision_review']['items']['Q1']['state'], 'missing')
        resumed = self.grade(2, reviewer='review-agrees')
        self.assertEqual(self.calls[4:], [('review-agrees', 'read'), ('review-agrees', 'score')])
        self.assertEqual(resumed['fully_completed'], 1)
        self.assertEqual(resumed['remaining'], 0)
        self.session.open_project(str(self.session.path))
        run = self.session.project['runs'][0]
        self.assertEqual(run['dual_review']['items']['Q1']['state'], 'agreed')
        self.assertNotIn('Q1', run.get('precision_review', {}).get('items', {}))
        self.assertTrue(run['results'][0]['reviewed'])
        self.assertTrue(Path(self.export()['path']).is_file())

    def test_legacy_project_reuses_exact_cached_reads_after_upgrade(self):
        from core.spending import guarded_call

        def previous_version(config, prompt, pages, transport):
            namespace = 'beta21:precise:primary,review-disagrees,arbiter,语义判分:arbiter'
            return guarded_call({**config, '_cache_namespace': namespace}, prompt, pages, transport)

        with patch('core.spending.guarded_call', previous_version):
            self.assertEqual(self.grade(3)['partial'], 1)
        run = self.session.project['runs'][0]
        run['original_results'][0].pop('initial_signature', None)
        run['dual_review']['items']['Q1'].pop('review_signature', None)
        self.session.checkpoint()
        self.session.open_project(str(self.session.path))
        self.assertEqual(self.grade(1)['partial'], 1)
        self.assertEqual(self.calls[3:], [('review-disagrees', 'score')])
        self.assertEqual(self.grade(2)['remaining'], 0)
        self.assertEqual(len(self.calls), 6)

    def test_switching_to_single_direct_finishes_without_old_audits(self):
        self.assertEqual(self.grade(4)['partial'], 1)
        resumed = self.grade(10, direct=True)
        self.assertEqual(resumed['fully_completed'], 1)
        self.assertEqual(self.calls[4:], [('primary', 'score')])
        run = self.session.project['runs'][0]
        self.assertEqual(run['results'][0]['verdict'], 'correct')
        for field in ('dual_review', 'precision_review'):
            self.assertNotIn('Q1', run.get(field, {}).get('items', {}))

    def test_each_saved_review_read_counts_as_partial_until_scored(self):
        rounds = []
        for i in range(6):
            if i in (3, 5):
                self.session.open_project(str(self.session.path))
            report = self.grade(1)
            rounds.append((report['fully_completed'], report['partial'], report['unprocessed']))
            if i < 5:
                self.assertEqual(report['stop_reason'], 'budget_reached')
                with self.assertRaises(ValueError):
                    self.export()
        self.assertEqual(self.calls, [('primary', 'read'), ('arbiter', 'score'),
                                     ('review-disagrees', 'read'), ('review-disagrees', 'score'),
                                     ('arbiter', 'read'), ('arbiter', 'score')])
        self.assertEqual(rounds[1:5], [(0, 1, 0)] * 4)
        self.assertEqual(rounds[5], (1, 0, 0))
        self.assertTrue(Path(self.export()['path']).is_file())

    def test_position_only_edit_does_not_cancel_pending_review_or_arbitration(self):
        self.assertEqual(self.grade(2)['partial'], 1)
        box = [.23, .20, .26, .23]
        update_review_item(self.session, 0, 'Q1', {'mark_box': box, 'confirm_position': True})
        self.assertEqual(self.grade(2)['partial'], 1)
        with self.assertRaises(ValueError):
            self.export()
        self.assertEqual(self.grade(2)['remaining'], 0)
        self.assertEqual(self.calls[2:], [('review-disagrees', 'read'), ('review-disagrees', 'score'),
                                        ('arbiter', 'read'), ('arbiter', 'score')])
        row = self.session.project['runs'][0]['results'][0]
        self.assertEqual(row['mark_box'], box)
        self.assertTrue(row.get('teacher_position'))
        self.assertFalse(row.get('teacher_verdict'))

    def test_network_failure_reports_partial_without_budget_pause(self):
        result = self.grade(10, reviewer='offline-reviewer')
        self.assertEqual(result['partial'], 1)
        self.assertIsNone(result['stop_reason'])
        self.assertIn('部分完成', result['summary_message'] or '')
        self.assertNotIn('预算', result['summary_message'])
        with self.assertRaises(ValueError):
            self.export()
