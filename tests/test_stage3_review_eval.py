"""第三阶段独立验收。仅使用自编题、合成页面与内存模型回复。"""
import json
from copy import deepcopy
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from core.auto_review import grade_with_review
from core.card_judge import judge_pending
from core.dual_review import verify
from core.engine import apply_rubric
from core.geometry import encode
from core.layout import enforce_run_review_holds, review_issue


PAPER = [195, 270]
TOP = [.19, .30, .48, .33]
BOTTOM = [.19, .39, .48, .42]
RULE = '内容达标但有明确语法错误给半对'
Q = dict(id='q', page=1, label='1', confirmed=True, type='英语简答题',
         prompt='What does the kite carry?', answer='It carries a star.',
         rubric=RULE, write_box=[.14, .26, .74, .45])
TEXT = 'It carries a star.'
MISS = 'It carry a star.'


def read(text=TEXT, verdict='correct', box=TOP, **extra):
    return {**dict(id='q', page=1, label='1', transcription=text, verdict=verdict,
                   is_blank=False, uncertain=False, mark_box=box, ink_bbox=box, answer_bbox=box,
                   reason='模拟判分', reviewed=False), **extra}


def audit(first, second, third=None, *, question=Q, scope='all'):
    """从两条模拟转录走实际复判计划、仲裁合并和最终拦截。"""
    grader = dict(model='alpha', _grading_mode='precise')
    if third is not None:
        grader['_tie_breaker'] = dict(model='gamma')
    initial = dict(results=[deepcopy(first)], original_results=[deepcopy(first)],
                   grading_mode='precise', coordinate_space='template')

    def return_rows(client, *args, **kwargs):
        candidate = {'beta': second, 'gamma': third}[client['model']]
        return dict(results=[deepcopy(candidate)] if candidate else [])

    with patch('core.engine.call_model', side_effect=AssertionError('禁止网络调用')), \
         patch('core.pipeline.grade_template', side_effect=return_rows) as calls:
        result = verify(grader, dict(model='beta'), initial, [question], [], {}, PAPER,
                        lambda _: None, lambda _: None, scope=scope)
    if third is not None:
        assert [c.args[0]['model'] for c in calls.call_args_list] == ['beta', 'gamma']
    return enforce_run_review_holds(result)


def card_decision(run, answer, verdict):
    """终审只返回既有协议的文字和结论，不提供新增落点或语法证据。"""
    sheet = np.full((800, 600, 3), 255, np.uint8)
    pair = run['dual_review']['items']['q']
    for y in sorted({round(800 * pair[k]['ink_bbox'][3]) for k in ('first','second')}):
        cv2.putText(sheet, answer, (116, y), cv2.FONT_HERSHEY_SIMPLEX, .5, (0, 0, 0), 1)
    run['review_pages'] = {'1': encode(sheet)}
    reply = dict(answer=answer, verdict=verdict, confidence='high', blank=False, reason='已核对')
    with patch('core.engine.call_model', return_value=(json.dumps(reply), {})) as call:
        judge_pending(dict(model='alpha', _tie_breaker=dict(model='gamma')), run, [Q],
                      PAPER, lambda _: None, lambda _: None)
    assert call.call_count <= 1
    return enforce_run_review_holds(run)['results'][0]


class ReviewControls(unittest.TestCase):
    def assert_pending(self, run):
        self.assertTrue(review_issue(run['results'][0]))
        self.assertEqual(run['auto_review_summary']['remaining'], 1)

    def test_same_wrong_score_with_disputed_overlapping_rewrites(self):
        a = read('A bell.', 'incorrect', revision_state='replaced', answer_bbox=None, ink_bbox=None,
                 source_answer_bbox=[.18, .30, .47, .35], read_box=[0, 0, 1, 1])
        b = read('A shell.', 'incorrect', revision_state='replaced', answer_bbox=None, ink_bbox=None,
                 source_answer_bbox=[.18, .33, .47, .38], read_box=[0, 0, 1, 1])
        self.assert_pending(audit(a, b))

    def test_same_text_different_lines_can_change_score(self):
        self.assert_pending(audit(read(MISS, 'needs_review'),
                                  read(MISS, 'incorrect', BOTTOM, revision_state='replaced',
                                       final_answer_bbox=BOTTOM)))

    def test_equal_scores_on_separate_lines_do_not_confirm_a_location(self):
        self.assert_pending(audit(read(), read(box=BOTTOM)))

    def test_resolved_score_still_needs_position_review(self):
        a = read('A bell.', 'incorrect', revision_state='replaced', final_answer_bbox=TOP)
        b = read('A bell.', 'incorrect', None, revision_state='replaced',
                 geometry_review=True, position_pending=True)
        self.assert_pending(audit(a, b))

    def test_single_letter_change_needs_review_when_arbiter_missing(self):
        q = dict(Q, type='单词拼写', answer='planet', rubric='拼写一致')
        self.assert_pending(audit(read('planer', 'incorrect'), read('planet'), {}, question=q))

    def test_inserted_word_and_void_are_not_interchangeable(self):
        a = read('It carries a red star.', revision_state='inserted', inserted_text='red')
        b = read('', 'incorrect', None, is_blank=True, revision_state='cancelled')
        self.assert_pending(audit(a, b, a))

    def test_independent_arbiter_agrees_at_same_place(self):
        run = audit(read(), read('A bell.', 'incorrect'), read())
        self.assertEqual(run['precision_review']['items']['q']['state'], 'resolved')
        self.assertFalse(review_issue(run['results'][0]))
        self.assertEqual(run['results'][0]['verdict'], 'correct')

    def test_duplicate_fallback_is_not_a_third_vote(self):
        self.assert_pending(audit(read(), read('A bell.', 'incorrect'),
                                  read(fallback_model='proxy/beta:free')))

    def test_teacher_verdict_survives_missing_review(self):
        run = audit(read(), None)
        self.assert_pending(run)
        row = run['results'][0]
        row.update(verdict='partial', score_ratio=.5, reviewed=True, teacher_verdict=True)
        enforce_run_review_holds(run)
        self.assertFalse(review_issue(row))
        self.assertEqual((row['verdict'], row['score_ratio']), ('partial', .5))

    def test_quoted_grammar_evidence_and_wrong_quote(self):
        score = dict(verdict='incorrect', reason='主谓不一致', meaning_correct=True, grammar_error='It carry')
        scored = apply_rubric(Q, read(MISS), score)
        self.assertEqual((scored['verdict'], scored['score_ratio']), ('partial', .5))
        for change in [dict(meaning_correct=False), dict(grammar_error='It carries')]:
            bad = apply_rubric(Q, read(MISS), dict(scored, **change))
            self.assertEqual(bad['verdict'], 'needs_review')
            self.assertNotIn('score_ratio', bad)


class ReviewRiskChecks(unittest.TestCase):
    """断言应有的安全行为。基线未满足时直接报告失败。"""

    def test_arbiter_points_to_a_third_unrelated_line(self):
        # 第三遍文字与初判一致，但落点与前两遍都无交集。
        middle = [.19, .345, .48, .375]
        run = audit(read(), read(box=BOTTOM), read(box=middle))
        self.assertTrue(review_issue(run['results'][0]), '三处不同落点被自动通过')

    def test_card_without_coordinates_cannot_resolve_disjoint_ink(self):
        run = audit(read('A bell.', 'incorrect'), read('A bell.', 'incorrect', BOTTOM), scope='risk')
        self.assertTrue(review_issue(run['results'][0]))
        result = card_decision(run, 'A bell.', 'incorrect')
        self.assertTrue(review_issue(result), '仅文字的终审清除了跨行定位冲突')

    def test_card_cannot_award_grammar_half_without_evidence(self):
        run = audit(read(MISS, 'needs_review'), read(MISS, 'needs_review'), scope='risk')
        self.assertTrue(review_issue(run['results'][0]))
        result = card_decision(run, MISS, 'partial')
        self.assertTrue(review_issue(result), '终审未确认内容达标、未引用错误片段即给半对')

    def test_grammar_rule_in_answer_with_nonempty_content_rubric(self):
        q = dict(Q, rubric='写明风筝携带的物体', answer=TEXT + '。' + RULE)
        result = apply_rubric(q, read(MISS), dict(verdict='partial', reason='已核对'))
        self.assertEqual(result['verdict'], 'needs_review')


class OfflineRounds(unittest.TestCase):
    """独立合成卷。只模拟模型传输，复用真实裁图、评分、复判与仲裁。"""

    def run_sheet(self, complete):
        texts = dict(clear=TEXT, wrong='A bell.', half=MISS, missing=TEXT,
                     conflict=TEXT, voided=TEXT, unquoted='A kite carry a star.')
        questions = []
        sheet = np.full((1350, 975, 3), 255, np.uint8)
        blank = dict(encode(sheet), paper_reference='physical_blank_v093', pdf_mm=PAPER)
        for index, (key, text) in enumerate(texts.items()):
            y = 280 + 140 * index
            questions.append(dict(Q, id=key, label=str(index + 1),
                                  write_box=[.15, (y - 37)/1350, .70, (y + 13)/1350]))
            cv2.putText(sheet, text, (180, y), cv2.FONT_HERSHEY_SIMPLEX, .75, (0, 0, 0), 2)
            if key == 'voided':
                cv2.line(sheet, (175, y-8), (392, y-9), (0, 0, 0), 2)
        page = dict(encode(sheet), pdf_mm=PAPER)
        calls = []

        def offline(config, prompt, images):
            model = config['model']
            calls.append((model, bool(images)))
            items = []
            for key, text in texts.items():
                if f'"{key}"' not in prompt or (model == 'beta' and key == 'missing' and not complete):
                    continue
                disputed = key == 'conflict' and model == 'beta'
                if images:
                    row = dict(id=key, transcription='It carries a stone.' if disputed else text,
                               uncertain=False, is_blank=False)
                    if key == 'voided' and model == 'beta':
                        row.update(revision='cancelled', is_blank=True, transcription='')
                else:
                    wrong = key == 'wrong' or disputed
                    row = dict(id=key, verdict='incorrect' if wrong else 'correct', reason='按内容判分')
                    if key == 'half':
                        row.update(meaning_correct=True, grammar_error='It carry', reason='主谓不一致')
                    if key == 'unquoted':
                        row.update(verdict='partial', reason='语法有误')
                items.append(row)
            return json.dumps(dict(items=items)), dict(http_status=200, finish_reason='stop')

        config = dict(model='alpha', _grading_mode='precise', max_calls=20)
        if complete:
            config['_tie_breaker'] = dict(model='gamma')
        with patch('core.engine._call_model_network', side_effect=offline):
            run = grade_with_review(config, questions, [blank], dict(mapping=[1], pages=[page]),
                                    PAPER, lambda _: None, reviewer=dict(model='beta'), scope='all',
                                    prepared={1: (page, {'alignment_checked': True})})
        results = {r['id']: r for r in run['results']}
        self.assertEqual(len(run['results']), len(texts))
        self.assertEqual(set(results), set(texts))
        pending = {key for key, row in results.items() if review_issue(row)}
        expected = {'voided', 'unquoted'} if complete else {'missing', 'conflict', 'voided', 'unquoted'}
        self.assertEqual(pending, expected)
        self.assertEqual(run['auto_review_summary']['remaining'], len(expected))
        for key in set(texts) - expected:
            self.assertEqual(results[key]['verdict'], {'half': 'partial', 'wrong': 'incorrect'}.get(key, 'correct'))
        self.assertEqual(results['half']['score_ratio'], .5)
        self.assertEqual(run['dual_review']['items']['missing']['state'], 'agreed' if complete else 'missing')
        if complete:
            self.assertEqual(run['precision_review']['items']['conflict']['state'], 'resolved')
        return calls

    def test_incomplete_pair(self):
        self.run_sheet(False)

    def test_completed_pair_with_arbiter(self):
        self.run_sheet(True)


class ReviewFixControls(unittest.TestCase):
    def test_arbiter_can_confirm_either_retained_line(self):
        for box in (TOP, BOTTOM):
            with self.subTest(box=box):
                run = audit(read(), read(box=BOTTOM), read(box=box))
                row = run['results'][0]
                self.assertFalse(review_issue(row))
                self.assertEqual((row['verdict'], row['answer_bbox']), ('correct', box))

    def test_cannot_combine_one_readers_text_with_anothers_location(self):
        for first in (read(), read(answer_bbox=None, ink_bbox=None),
                      read(answer_bbox=None, ink_bbox=None, source_answer_bbox=TOP, read_box=[0, 0, 1, 1])):
            with self.subTest(first=first):
                run = audit(first, read('A bell.', 'incorrect', BOTTOM), read(box=BOTTOM))
                self.assertTrue(review_issue(run['results'][0]))

    def test_stronger_spelling_model_still_needs_matching_location(self):
        from core.dual_review import reconcile_tie
        q = dict(Q, type='单词拼写', answer='planet', rubric='拼写一致')
        first = read('planer', 'incorrect')
        for box, expected in ((TOP, 'resolved'), (BOTTOM, 'uncertain')):
            _, state = reconcile_tie(read('planer', 'needs_review'), first, None,
                                     read('planet', box=box), q, arbiter_model='strong-max')
            self.assertEqual(state, expected)

    def test_compact_choice_preserves_tolerance_for_overlapping_confirmed_glyph(self):
        from core.dual_review import compact, reconcile_tie
        q = dict(Q, type='单项选择', answer='A', rubric='选择 A')
        first = compact(read('A', box=[.22, .30, .24, .32], single_choice=True))
        for left, expected in ((.214, 'resolved'), (.208, 'uncertain')):
            third = read('A', box=[left, .30, left + .01, .31], local_choice_confirmed=True)
            _, state = reconcile_tie(read('A', 'needs_review'), first, None, third, q)
            self.assertEqual(state, expected)

    def test_arbiter_with_own_location_conflict_cannot_settle_score(self):
        for flag in ('source_location_conflict', 'final_source_conflict'):
            run = audit(read(), read('A bell.', 'incorrect'), read(**{flag: True}))
            self.assertTrue(review_issue(run['results'][0]))
            self.assertEqual(run['precision_review']['items']['q']['state'], 'uncertain')

    def retry_card(self, run, question=Q, **evidence):
        reply = dict(answer=MISS, verdict='partial', confidence='high', blank=False,
                     reason='核对原答', **evidence)
        with patch('core.card_judge.card', return_value=('模拟原卷', [])), \
             patch('core.engine.call_model', return_value=(json.dumps(reply), {})) as call:
            judge_pending(dict(model='alpha', _tie_breaker=dict(model='qwen4-max')), run,
                          [question], PAPER, lambda _: None, lambda _: None)
        enforce_run_review_holds(run)
        return call

    def test_no_card_request_over_disputed_pair_or_previous_arbiter(self):
        for run in (audit(read(), read(box=BOTTOM)),
                    audit(read(), read('A bell.', 'incorrect'), read(box=BOTTOM)),
                    audit(read(), read('A bell.', 'incorrect', source_location_conflict=True))):
            self.retry_card(run).assert_not_called()
            self.assertTrue(review_issue(run['results'][0]))
            self.assertEqual(run['auto_review_summary']['remaining'], 1)

    def test_teacher_half_and_position_survive_retry(self):
        from core.dual_review import pending_ties
        run = audit(read(), read(box=BOTTOM))
        row = run['results'][0]
        row.update(teacher_verdict=True, reviewed=True, mark_box=BOTTOM, verdict='partial', score_ratio=.5)
        enforce_run_review_holds(run)
        expected = deepcopy(row)
        self.assertFalse(pending_ties(run, [Q], dict(model='gamma')))
        self.retry_card(run).assert_not_called()
        self.assertEqual(row, expected)
        self.assertFalse(review_issue(row))

    def test_legacy_card_cannot_restore_over_disjoint_reads(self):
        from core.card_judge import restore_verified_cards
        q = dict(Q, type='单词拼写', answer='planet', rubric='拼写一致')
        row = read('planet', 'needs_review', score_ratio=1, incomplete_review_hold=True, auto_review='resolved',
                   card_judge=dict(model='gamma', accepted=True, confidence='high', answer='planet',
                                   verdict='correct', reason='核对拼写'))
        pair = dict(state='conflict', first=read('planet', read_model='alpha'),
                    second=read('planer', 'incorrect', BOTTOM, read_model='beta'))
        run = dict(results=[row], grading_mode='precise', dual_review=dict(items={'q': pair}))
        restore_verified_cards(run, [q], PAPER)
        self.assertTrue(review_issue(row))
        self.assertNotIn('precision_review', run)
        pair['second'] = read('planer', 'incorrect', TOP, read_model='beta')
        restore_verified_cards(run, [q], PAPER)
        self.assertFalse(review_issue(row))
        self.assertEqual(row['verdict'], 'correct')

    def test_card_accepts_quoted_grammar_error_in_either_rule_field(self):
        for q in (Q, dict(Q, rubric='按内容判分', answer=TEXT + RULE)):
            run = audit(read(MISS, 'needs_review'), read(MISS, 'needs_review'), question=q)
            call = self.retry_card(run, q, meaning_correct=True, grammar_error='It carry')
            call.assert_called_once()
            self.assertIn('grammar_error', call.call_args.args[0]['_system_prompt'])
            row = run['results'][0]
            self.assertFalse(review_issue(row))
            self.assertEqual((row['verdict'], row['score_ratio']), ('partial', .5))
            self.assertIn('It carry', run['precision_review']['items']['q']['third']['reason'])

    def test_card_rejects_wrong_quote_or_unconfirmed_meaning(self):
        for meaning, quote in [(False, 'It carry'), ('true', 'It carry'), (True, 'It carries')]:
            run = audit(read(MISS, 'needs_review'), read(MISS, 'needs_review'))
            self.retry_card(run, meaning_correct=meaning, grammar_error=quote).assert_called_once()
            self.assertTrue(review_issue(run['results'][0]))
            self.assertNotIn('precision_review', run)

    def test_teacher_veto_in_either_field_overrides_model_half(self):
        cases = [dict(Q, rubric='只判对错', answer=TEXT + RULE), dict(Q, answer=TEXT + '。不给半对'),
                 dict(Q, rubric='按题意判断', answer='一分半分都不能少'),
                 dict(Q, rubric='', answer='partial credit')]
        for rule in ('不可给半分', '本题不允许半对', '只判对错，不给半分', '半对需讨论',
                     '不予判半对', '不能酌情给半分', '是否给半分由老师决定', '给半分吗？',
                     '语法错误给半对，须教师确认', '语法错误给半对？', 'should we give partial credit?',
                     '不能给 0.5 分', '不可以判半对', 'do not award partial credit',
                     'no partial credit', 'partial credit is not allowed'):
            cases.append(dict(Q, rubric=rule))
        for q in cases:
            evidence = dict(meaning_correct=True, grammar_error='It carry')
            score = dict(verdict='partial', score_ratio=.5, reason='主谓不一致', **evidence)
            checked = apply_rubric(q, read(MISS), score)
            self.assertEqual(checked['verdict'], 'needs_review')
            self.assertNotIn('score_ratio', checked)
            run = audit(read(MISS, 'needs_review'), read(MISS, 'needs_review'), question=q)
            self.retry_card(run, q, **evidence).assert_called_once()
            self.assertTrue(review_issue(run['results'][0]))

    def test_content_half_does_not_require_grammar_evidence(self):
        q = dict(Q, rubric='内容只写出一项给半对')
        run = audit(read(MISS, 'needs_review'), read(MISS, 'needs_review'), question=q)
        self.retry_card(run, q).assert_called_once()
        self.assertFalse(review_issue(run['results'][0]))
        self.assertEqual(run['results'][0]['score_ratio'], .5)
