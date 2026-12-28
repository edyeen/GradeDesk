"""英语规则的语法半分证据。全部使用自编题与本机模拟响应。"""
import json
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from core.auto_review import grade_with_review
from core.card_judge import judge_pending
from core.dual_review import _merge, compact, reconcile_tie
from core.engine import apply_rubric, grade
from core.geometry import encode
from core.layout import enforce_run_review_holds, review_issue


PAPER = [195, 270]
BOX = [.18, .28, .48, .32]
RULE = 'For grammar errors, give partial credit.'
CONTENT = 'Give partial credit for one correct detail. Ignore grammar errors.'
Q = dict(id='q', label='1', page=1, type='英语简答题', confirmed=True,
         prompt='What do the birds eat?', answer='They eat seeds.', rubric=RULE,
         write_box=[.15,.26,.7,.35], mark_x=.5, mark_y=.3)
READ = dict(id='q', transcription='They eats seeds.', is_blank=False, uncertain=False,
            answer_bbox=BOX)
HALF = dict(id='q', verdict='partial', score_ratio=.5, reason='模拟半分')
EVIDENCE = dict(meaning_correct=True, grammar_error='They eats')


class GrammarHalfEvidence(unittest.TestCase):
    def test_ordinary_grading_requires_own_quoted_evidence(self):
        for evidence, expected in [({}, 'needs_review'), (dict(meaning_correct=True), 'needs_review'),
                                   (dict(EVIDENCE, grammar_error='They eat seeds'), 'needs_review'),
                                   (dict(EVIDENCE, meaning_correct='true'), 'needs_review'),
                                   (dict(EVIDENCE, meaning_correct=False), 'needs_review'),
                                   (EVIDENCE, 'partial')]:
            replies = [(json.dumps(dict(items=[row])), {}) for row in (READ, dict(HALF, **evidence))]
            with self.subTest(evidence=evidence), patch('core.engine.call_model', side_effect=replies):
                row, = grade({}, [Q], [])
                self.assertEqual(row['verdict'], expected)
                self.assertEqual(row.get('score_ratio'), .5 if expected=='partial' else None)

    def test_explicit_rule_word_order_and_teacher_veto(self):
        for rule in (RULE, 'Award partial credit for a grammatical error.',
                     'If there are grammar mistakes, allow partial credit.',
                     'Award partial credit if the meaning is clear but there are grammar errors.',
                     'If the meaning is correct but the grammar is wrong, give partial credit.',
                     'Give partial credit when the grammar is incorrect.',
                     'For grammatical errors, please award partial credit.',
                     '内容符合要求但语法错误可给半对。', '语法错误，判为半对。',
                     '存在语法错误，则给予半分。', '语法错误给出 0.5 分。'):
            q = dict(Q, rubric=rule)
            with self.subTest(rule=rule):
                self.assertEqual(apply_rubric(q, READ, HALF)['verdict'], 'needs_review')
                self.assertEqual(apply_rubric(q, READ, dict(HALF, **EVIDENCE))['verdict'], 'partial')
        q = dict(Q, rubric='Give partial credit.', answer=Q['answer']+' '+RULE)
        self.assertEqual(apply_rubric(q, READ, HALF)['verdict'], 'needs_review')
        for rule in ('Never award partial credit for grammar errors.', 'For grammar errors, give partial credit?',
                     "Don't give partial credit for grammar mistakes.", 'Don’t award partial credit for grammar errors.'):
            result = apply_rubric(dict(Q, rubric=rule), READ, dict(HALF, **EVIDENCE))
            self.assertEqual(result['verdict'], 'needs_review')
            self.assertNotIn('score_ratio', result)

    def test_content_only_partial_is_not_a_grammar_deduction(self):
        for rule in (CONTENT, 'Check grammar. Award partial credit for one of two examples.',
                     'Give partial credit for one detail, even if there are grammar errors.',
                     'Ignore grammar errors, give partial credit for one correct fact.', '写出其中一点给半对',
                     '写对一个要点，忽略语法错误，给半对。'):
            with self.subTest(rule=rule):
                self.assertEqual(apply_rubric(dict(Q, rubric=rule), READ, HALF), HALF)

    def test_quoted_text_cannot_silently_cut_off_the_wrong_inflection(self):
        for quote in ('They eat', 'eat', 'he', 's', '', None, ['They eats']):
            with self.subTest(quote=quote):
                vote = dict(HALF, meaning_correct=True, grammar_error=quote)
                result = apply_rubric(Q, READ, vote)
                self.assertEqual(result['verdict'], 'needs_review')
                self.assertNotIn('score_ratio', result)
                self.assertNotIn('grammar_error', compact(dict(READ, **vote)))
        for quote in ('They eats', 'eats', 'They eats seeds.', '  eats  '):
            vote = dict(HALF, meaning_correct=True, grammar_error=quote)
            self.assertEqual(apply_rubric(Q, READ, vote)['verdict'], 'partial')
            self.assertEqual(compact(dict(READ, **vote))['grammar_error'], quote.strip())

    def test_unclear_or_unconfirmed_responses_stay_pending(self):
        vote = dict(HALF, **EVIDENCE)
        for q, read in ((dict(Q, confirmed=False), READ), (dict(Q, needs_context=True), READ),
                        (Q, dict(READ, uncertain=True)), (Q, dict(READ, is_blank=True))):
            result = apply_rubric(q, read, vote)
            self.assertEqual(result['verdict'], 'needs_review')
            self.assertNotIn('score_ratio', result)

    def test_arbiter_cannot_borrow_evidence_from_first_reader(self):
        sheet = np.full((1200,870,3), 255, np.uint8)
        blank = dict(encode(sheet), paper_reference='physical_blank_v093', pdf_mm=PAPER)
        cv2.putText(sheet, READ['transcription'], (158,373), cv2.FONT_HERSHEY_SIMPLEX, .75, (0,0,0), 2)
        page = dict(encode(sheet), pdf_mm=PAPER)
        for rule, evidence, accepted in [(RULE, {}, False), (RULE, EVIDENCE, True), (CONTENT, {}, True)]:
            q = dict(Q, rubric=rule)

            def transport(config, prompt, images):
                if images:
                    row = dict(READ, answer_bbox=[.15,.3,.52,.68])
                elif config['model']=='beta':
                    row = dict(id='q', verdict='correct', reason='模拟复判')
                elif config['model']=='alpha' and rule==RULE:
                    row = dict(HALF, **EVIDENCE)
                else:
                    row = dict(HALF, **evidence)
                return json.dumps(dict(items=[row])), dict(http_status=200, finish_reason='stop')

            with self.subTest(rule=rule, evidence=evidence), patch('core.engine._call_model_network', side_effect=transport) as api:
                config = dict(model='alpha', _grading_mode='precise', _tie_breaker=dict(model='gamma'))
                run = grade_with_review(config, [q], [blank], dict(mapping=[1], pages=[page]), PAPER,
                                        lambda _:None, reviewer=dict(model='beta'), scope='all',
                                        prepared={1:(page, {'alignment_checked':True})})
                self.assertEqual(api.call_count, 6)
                row, = run['results']
                decision = run['precision_review']['items']['q']
                self.assertEqual(decision['state'], 'resolved' if accepted else 'uncertain')
                self.assertEqual(row['verdict'], 'partial' if accepted else 'needs_review')
                self.assertEqual(row.get('score_ratio'), .5 if accepted else None)
                if accepted and rule==RULE:
                    self.assertEqual(decision['third']['grammar_error'], EVIDENCE['grammar_error'])

    def test_saved_arbiter_requires_evidence_on_each_supporting_vote(self):
        valid = dict(READ, **HALF, **EVIDENCE, mark_box=BOX, page=1)
        unsupported = {k:v for k,v in valid.items() if k!='grammar_error'}
        current = dict(READ, verdict='needs_review')
        other = dict(valid, verdict='correct')
        for first, third, expected in [(valid, unsupported, 'uncertain'), (unsupported, valid, 'uncertain'),
                                       (valid, valid, 'resolved')]:
            with self.subTest(first=first.get('grammar_error'), third=third.get('grammar_error')):
                _, state = reconcile_tie(current, compact(first), compact(other), compact(third), Q)
                self.assertEqual(state, expected)

    def test_old_partial_without_quote_cannot_confirm_a_new_half(self):
        valid = dict(READ, **HALF, **EVIDENCE, mark_box=BOX, page=1)
        legacy = dict(READ, **HALF, mark_box=BOX, page=1)
        for first, second in [(valid,legacy), (legacy,valid), (legacy,legacy)]:
            row, state = _merge(first, second, Q, precise=True)
            self.assertEqual((state,row['verdict']), ('uncertain','needs_review'))
            self.assertNotIn('score_ratio', row)
        self.assertEqual(_merge(valid, valid, Q, precise=True)[1], 'agreed')
        self.assertEqual(_merge(legacy, legacy, dict(Q, rubric=CONTENT), precise=True)[1], 'agreed')

    def test_final_card_checks_its_own_text_and_keeps_content_half(self):
        for rule, evidence, accepted in [(RULE, {}, False), (RULE, dict(EVIDENCE, grammar_error='They eat seeds'), False),
                                         (RULE, dict(EVIDENCE, grammar_error='They eat'), False),
                                         (RULE, EVIDENCE, True), (CONTENT, {}, True)]:
            row = dict(READ, page=1, mark_box=BOX, verdict='needs_review', reviewed=False, **EVIDENCE)
            item = dict(first=dict(row, read_model='alpha'), second=dict(row, read_model='beta'), state='uncertain')
            run = dict(results=[row], grading_mode='precise', dual_review=dict(items={'q':item}))
            reply = dict(HALF, **evidence, confidence='high', answer=READ['transcription'], blank=False)
            with self.subTest(rule=rule, evidence=evidence), patch('core.card_judge.card', return_value=('模拟题卡', [])), \
                    patch('core.engine.call_model', return_value=(json.dumps(reply), {})) as api:
                judge_pending(dict(model='alpha', _tie_breaker=dict(model='gamma')), run,
                              [dict(Q, rubric=rule)], PAPER, lambda _:None, lambda _:None)
                api.assert_called_once()
                enforce_run_review_holds(run)
                self.assertEqual(row['card_judge']['accepted'], accepted)
                self.assertEqual(review_issue(row), not accepted)
                if accepted:
                    self.assertEqual((row['verdict'], row['score_ratio']), ('partial',.5))
                    if rule==RULE:
                        third = run['precision_review']['items']['q']['third']
                        self.assertIs(third['meaning_correct'], True)
                        self.assertEqual(third['grammar_error'], EVIDENCE['grammar_error'])
                    else:
                        for key in ('meaning_correct', 'grammar_error'):
                            self.assertNotIn(key, row)
                            self.assertNotIn(key, run['precision_review']['items']['q']['third'])
