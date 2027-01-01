"""Self-written composition examples, synthetic page, no model or scanner required."""
import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import numpy as np

from core import subjects
from core.essay_evidence import essay_questions, hold_unsupported_essays
from core.geometry import encode
from core.grading_modes import connections
from core.project_store import load_project, write_project
from server import workflow_ops
from server.review_print_ops import update_review_item
from server.session import WorkspaceSession
from server.tasks import TaskManager


QUESTION = dict(id='Q1', type='习作', confirmed=True, prompt='写一段秋景。', answer='略',
                rubric='须描写风声和景色，只满足一项给半对。')
TEXT = '一片红叶落在伞上。'
GOOD = '【须描写风声】「红叶落在伞上」只写了景色，全文未提声音。'
FAKE = GOOD.replace('伞上', '水面')


def preset():
    return next(p.copy() for p in subjects.BUILTINS if p['name'] == '语文' and p['version'] == '1.2')


def vote(**fields):
    return {**dict(id='Q1', transcription=TEXT, verdict='incorrect', reason=GOOD,
                   reviewed=False, is_blank=False, uncertain=False), **fields}


class EssayEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.pack = preset()
        self.project = {'subject_pack': self.pack}
        self.essays = essay_questions(self.project, [QUESTION])

    def check(self, row, held, **fields):
        original = deepcopy(row)
        run = dict(results=[row], original_results=[row], **fields)
        self.assertEqual(hold_unsupported_essays(run, self.essays, {'Q1'}), int(held))
        self.assertEqual(run['original_results'][0], original)
        result = run['results'][0]
        if held:
            self.assertEqual(result['verdict'], 'needs_review')
            self.assertFalse(result['reviewed'])
            self.assertFalse({'auto_approved', 'score_basis', 'score_ratio'} & result.keys())
            self.assertEqual(hold_unsupported_essays(run, self.essays, {'Q1'}), 0)
        else:
            self.assertEqual(result, original)
        return result

    def test_exact_opt_in_only(self):
        for p in ({}, {'subject_pack': dict(self.pack, version='1.0')},
                  {'subject_pack': dict(self.pack, name='数学')}, {'subject_pack': dict(self.pack, rule='自定义')}):
            self.assertFalse(essay_questions(p, [QUESTION]))
        for t in ('作文', '习作', '命题作文', '语文作文题', '单元习作', '半命题作文'):
            self.assertTrue(essay_questions(self.project, [dict(QUESTION, type=t)]))
        for t in ('阅读理解', '作文选材选择题', '仿写', '写作', '开放问答', '英语作文'):
            self.assertFalse(essay_questions(self.project, [dict(QUESTION, type=t, prompt='读下面这篇作文。')]))
        augmented = subjects.apply_rules(self.project, [QUESTION])
        self.assertEqual(essay_questions(self.project, augmented), self.essays)
        run = dict(results=[vote(reason=FAKE)])
        self.assertFalse(hold_unsupported_essays(run, self.essays, {'Q2'}))
        self.assertEqual(run['results'][0]['verdict'], 'incorrect')

    def test_each_quote_must_be_traceable_to_one_source(self):
        self.check(vote(), False)
        self.check(vote(verdict='partial', reason=GOOD), False)
        self.check(vote(reason='【写一段秋景】「红叶」与「伞上」均为景物，未写声音。'), False)
        for why in ('', FAKE, GOOD.replace('红叶落在', '红叶在'), GOOD.replace('红叶', '红红叶'),
                    GOOD.replace('红叶', '红叶，'), GOOD + '还写了「落到地上」。',
                    GOOD.replace('须描写风声', '须用拟人'), GOOD.replace('须描写风声', '略'),
                    '【风声】「红叶」', '疑点终审：【风声】「红叶」', '【风声】「 」未写声音。', '【风声】「红叶未写声音。',
                    '只写景色。', '【风声】没有声音。', '「红叶」缺声音。'):
            with self.subTest(reason=why):
                self.check(vote(reason=why, reviewed=True, auto_approved=True, score_ratio=0), True)
        self.check(vote(verdict='partial', reason=FAKE, score_ratio=.5), True)
        self.essays = essay_questions(self.project, [dict(QUESTION, rubric='须描写风声')])
        self.check(vote(verdict='partial', score_ratio=.5), True)

    def test_reading_risk_is_not_inferred_from_student_prose(self):
        for note in ('疑似缺少续页', '作文疑似缺页，待核。', '残篇', '关键字迹难辨', '字迹不清', '涂改去留不清'):
            for verdict in ('correct', 'partial', 'incorrect'):
                self.check(vote(verdict=verdict, note=note), True)
        self.check(vote(verdict='correct', uncertain=True), True)
        self.check(vote(verdict='correct', reason='疑似缺页，先给分。'), True)
        correct = vote(verdict='correct', reason='符合题意。')
        pair = dict(state='agreed', first=correct, second=dict(correct, note='续页待核'))
        self.check(correct, True, dual_review={'items': {'Q1': pair}})
        self.check(vote(verdict='correct', transcription='一本书缺页了，', note='无缺页，涂改已确认',
                        reason='题定片段，写了「缺页」的书。'), False)
        self.check(vote(note='末尾逗号，保留字清楚'), False)
        self.check(vote(is_blank=True, transcription='', reason='空白'), False)
        held = self.check(vote(is_blank=True, transcription='', note='疑似缺页'), True)
        self.assertFalse(held['is_blank'])
        self.check(vote(is_blank=True), True)

    def test_keep_teacher_and_existing_holds(self):
        for flags in (dict(teacher_verdict=True), dict(manual_mark=True), dict(reviewed=True),
                      dict(verdict='needs_review'), dict(model_request_failed=True)):
            self.check(vote(reason=FAKE, **flags), False)
        self.check(vote(reason=FAKE, reviewed=True, card_judge={'accepted': True}, auto_review='resolved'), True)

    def test_both_wrong_needs_two_supported_readings(self):
        final = vote(reason='两遍均判错', score_basis='both_wrong', score_ratio=0)
        self.check(final, True)
        for other in (None, vote(id='Q2'), vote(reason=FAKE), vote(note='疑似缺页'), vote(verdict='correct'),
                      vote(transcription=TEXT + '一阵风呼呼吹过。'), vote(uncertain=True), vote()):
            for side in ('first', 'second'):
                votes = dict(first=vote(), second=vote(), state='resolved')
                votes[side] = other
                before = deepcopy(votes)
                self.check(final, other != vote(), dual_review={'items': {'Q1': votes}})
                self.assertEqual(votes, before)

    def test_agreed_half_cannot_borrow_the_first_quote(self):
        half = vote(verdict='partial', score_ratio=.5)
        pair = dict(state='agreed', first=half, second=dict(half, reason=FAKE))
        self.check(half, True, dual_review={'items': {'Q1': pair}})
        pair['second'] = vote(verdict='partial', reason='【风声】「一片红叶」未涉及风声。')
        self.check(half, False, dual_review={'items': {'Q1': pair}})


class EssayWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.session = WorkspaceSession(self.root)
        self.tasks = TaskManager()
        self.addCleanup(self.tasks.shutdown)
        raster = np.full((891, 630, 3), 255, np.uint8)
        blank = dict(encode(raster), paper_reference='physical_blank_v093', pdf_mm=[210, 297])
        raster[190:203, 100:165] = 0
        page = encode(raster)
        self.project = self.session.project
        self.project.update(subject_pack=preset(), blank=[blank], settings={'paper': [210, 297]},
                            pending_scan={'fronts': [page]}, layout_engine_version=86)
        workflow_ops.add_question(self.session, dict(QUESTION, confirm=True, write_box=[.14, .20, .60, .24]))
        workflow_ops.approve_question_layout(self.session)
        self.batch = workflow_ops.commit_pending_batch(self.session, name='合成作文')['batch_id']
        self.enterContext(patch('core.scan_alignment.prepare_submission', return_value={
            1: (page, {'alignment_checked': True})}))
        self.enterContext(patch('core.ink.analyze_ink', return_value={
            'Q1': dict(ink_state='ink', ink_bbox=[.158, .213, .262, .228], ink_core_fraction=1.0)}))
        self.enterContext(patch.object(workflow_ops, '_build_grade_connections', side_effect=lambda session, mode:
                                     connections({'timeout_seconds': 60}, 'offline', '', '', mode, official=True)))
        self.enterContext(patch('core.engine._call_model_network', side_effect=AssertionError('禁止联网')))
        self.calls = []
        self.reasons = [FAKE, GOOD]
        self.enterContext(patch('core.engine.call_model', side_effect=self.reply))

    def reply(self, config, prompt, images):
        if images:
            row = dict(id='Q1', transcription=TEXT, uncertain=False, is_blank=False)
        else:
            row = dict(id='Q1', verdict='incorrect', reason=self.reasons[self.calls.count('score') % 2])
        self.calls.append('read' if images else 'score')
        return json.dumps({'items': [row]}), {'usage': {'total_tokens': 10}}

    def grade(self, mode='fast', **kwargs):
        task = workflow_ops.start_grade_task(self.session, self.tasks, self.batch, mode=mode, **kwargs)
        for _ in self.tasks.iter_events(task['id']):
            pass
        snap = self.tasks.get(task['id'])
        self.assertEqual(snap['status'], 'done', snap)
        self.assertEqual(snap['result']['failures'], [])
        return snap['result'], self.project['runs'][-1]

    def test_fast_holds_before_approval_and_preserves_teacher_on_regrade(self):
        result, run = self.grade()
        self.assertEqual(self.calls, ['read', 'score'])
        self.assertEqual(result['remaining'], 1)
        self.assertEqual(run['results'][0]['verdict'], 'needs_review')
        self.assertEqual(run['original_results'][0]['reason'], FAKE)
        update_review_item(self.session, 0, 'Q1', {'verdict': 'partial'})
        _, run = self.grade(full=True)
        row = run['results'][0]
        self.assertTrue(row['teacher_verdict'])
        self.assertEqual((row['verdict'], row['score_ratio']), ('partial', .5))

    def test_precise_hold_survives_save_and_local_score_replay(self):
        result, run = self.grade('precise')
        self.assertEqual(self.calls, ['read', 'score'] * 2)
        self.assertEqual((result['remaining'], result['resolved']), (1, 0))
        self.assertEqual(run['results'][0]['verdict'], 'needs_review')
        pair = deepcopy(run['dual_review']['items']['Q1'])
        self.assertEqual([pair[k]['reason'] for k in ('first', 'second')], self.reasons)
        path = self.root / 'sample.json'
        write_project(path, self.project)
        self.assertEqual(load_project(path)['runs'][0]['results'][0]['verdict'], 'needs_review')
        result, run = self.grade('precise')
        self.assertEqual(self.calls, ['read', 'score'] * 2)
        self.assertEqual((result['remaining'], result['resolved']), (1, 0))
        self.assertEqual(run['dual_review']['items']['Q1'], pair)
        self.assertEqual(run['results'][0]['verdict'], 'needs_review')
        self.assertNotIn('score_ratio', run['results'][0])

    def test_precise_both_supported_and_custom_pack_keep_normal_approval(self):
        self.reasons = [GOOD, GOOD]
        _, run = self.grade('precise')
        self.assertEqual(run['results'][0]['score_basis'], 'both_wrong')
        self.assertTrue(run['results'][0]['auto_approved'])
        self.project['subject_pack'] = dict(self.project['subject_pack'], rule='自定义')
        self.reasons = [FAKE, FAKE]
        _, run = self.grade(full=True)
        self.assertEqual(run['results'][0]['verdict'], 'incorrect')
        self.assertTrue(run['results'][0]['auto_approved'])

    def test_partial_resume_replays_held_essay_without_sending_it_again(self):
        # Simulate an interrupted batch with a saved pair for Q1 and a missing Q2.
        self.grade('precise')
        self.project['questions'].append(dict(self.project['questions'][0], id='Q2', label='Q2',
                                              write_box=[.14, .46, .60, .50]))
        workflow_ops.approve_question_layout(self.session)
        new = vote(id='Q2', page=1, verdict='correct', reason='符合题意。', mark_box=[.15, .47, .19, .49])
        raw = dict(results=[new], original_results=[dict(new)], coordinate_space='template',
                   grading_mode='precise', auto_review_summary=dict(attempted=0, resolved=0))
        with patch.object(workflow_ops, 'grade_with_review', return_value=raw) as grade:
            result, run = self.grade('precise')
        self.assertEqual(grade.call_args.kwargs['only_ids'], {'Q2'})
        self.assertEqual((result['remaining'], result['resolved']), (1, 0))
        self.assertEqual([r['verdict'] for r in run['results']], ['needs_review', 'correct'])
        self.assertNotIn('auto_approved', run['results'][0])
