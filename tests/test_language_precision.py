"""匿名合成卷。实际走题图裁剪、判分、复读和仲裁，仅替换网络传输。"""
import json
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from core.auto_review import grade_with_review
from core.dual_review import _merge, precision_verify
from core.engine import allows_partial, apply_rubric
from core.geometry import encode
from core.layout import enforce_run_review_holds, review_issue
from core.regrade import replay_spelling
from core.revisions import revision_state


PAPER = [210, 297]
RULE = '内容达标但有明确语法错误给半对'
QUESTION = dict(type='英语造句', prompt='Describe what she does every day.',
                answer='She reads every day.', confirmed=True, rubric=RULE)
BOX = [.2, .3, .4, .33]


class LanguagePrecisionTests(unittest.TestCase):
    def test_grammar_requires_rule_and_evidence(self):
        reading = dict(transcription='She read every day.')
        score = dict(verdict='correct', reason='主谓不一致', meaning_correct=True, grammar_error='She read')
        self.assertEqual(apply_rubric(QUESTION, reading, score)['verdict'], 'partial')
        for change in (dict(type='语法单选'), dict(type='词形变化'), dict(type='英译中'),
                       dict(rubric='只判对错'), dict(rubric='意思对即可'), dict(confirmed=False)):
            self.assertEqual(apply_rubric(dict(QUESTION, **change), reading, score), score)
        for change in (dict(meaning_correct=False), dict(grammar_error='He read'), dict(verdict='needs_review')):
            result = dict(score, **change)
            self.assertEqual(apply_rubric(QUESTION, reading, result), result)
        self.assertFalse(allows_partial(dict(QUESTION, rubric='语法错误不给半对')))
        self.assertFalse(allows_partial(dict(QUESTION, answer='只判对错，不给半分')))
        self.assertEqual(apply_rubric(dict(QUESTION, rubric='不给半对'), reading,
                                      dict(score, verdict='partial'))['verdict'], 'needs_review')

    def test_short_answer_grammar_and_incomplete_evidence(self):
        q = dict(QUESTION, type='简答题', rubric='', answer='写出变化即可，若有语法错误，给半对。')
        reading = dict(transcription='The roads is wider.')
        score = dict(verdict='incorrect', meaning_correct=True, grammar_error='roads is', reason='主谓不一致')
        result = apply_rubric(q,reading,score)
        self.assertEqual((result['verdict'],result['score_ratio']),('partial',.5))
        for change in (dict(grammar_error='roads are'),dict(meaning_correct=False),dict(grammar_error=None)):
            row = apply_rubric(q,reading,dict(score,verdict='partial',score_ratio=.5,**change))
            self.assertEqual(row['verdict'],'needs_review')
            self.assertNotIn('score_ratio',row)

    def test_revision_evidence(self):
        insert = dict(revision='inserted', inserted_text='every', transcription='She reads every day.')
        self.assertEqual(revision_state(insert), 'inserted')
        for change in (dict(uncertain=True), dict(inserted_text=''), dict(transcription='every'),
                       dict(transcription='She reads daily.')):
            self.assertEqual(revision_state(dict(insert, **change)), 'ambiguous')
        self.assertEqual(revision_state(dict(note='学生原答作废，补写归属不明')), 'ambiguous')
        self.assertIsNone(revision_state(dict(note='教师已作废批注')))
        self.assertIsNone(revision_state(dict(note='答案未作废')))

    def test_disagreement_cannot_use_shortcuts(self):
        q = dict(id='q', type='单词拼写', confirmed=True, answer='bored')
        row = dict(id='q', transcription='emperors', verdict='incorrect', mark_box=BOX, ink_bbox=BOX)
        for other in (dict(transcription='', uncertain=True, verdict='needs_review'),
                      dict(note='两个仍保留的答案'), dict(source_location_conflict=True),
                      dict(ink_bbox=[.2, .5, .4, .53]),
                      dict(revision_state='cancelled', transcription='', is_blank=True),
                      dict(transcription='bored', verdict='correct')):
            result, state = _merge(row, dict(row, **other), q, precise=True, review_model='strong-plus')
            self.assertTrue(review_issue(result))
            self.assertIn(state, ('conflict', 'uncertain'))
        failed = dict(row, model_request_failed=True, verdict='needs_review')
        self.assertEqual(_merge(failed, row, q, precise=True)[1], 'missing')
        self.assertEqual(_merge(failed, row, q, precise=True, recovery=row)[1], 'resolved')

    def test_arbiter_cannot_repeat_an_actual_fallback(self):
        q = dict(QUESTION, id='q', write_box=BOX)
        first = dict(id='q', transcription='She reads.', verdict='correct', mark_box=BOX,
                     ink_bbox=BOX, read_model='one', reason='符合题意')
        second = dict(first, verdict='incorrect', read_model='two', fallback_model='relay/backup')
        pair = dict(first=first, second=second, state='conflict')
        run = dict(results=[dict(first, verdict='needs_review')], dual_review=dict(items={'q': pair}),
                   auto_review_summary=dict(attempted=1, resolved=0))
        def judge(model):
            return precision_verify(dict(model='one'), dict(model=model), run, [q], [], {}, PAPER,
                                    lambda _: None, lambda _: None, prepared={}, paper_frames=None, evidence_cache={})
        with patch('core.pipeline.grade_template', return_value=dict(results=[dict(first, fallback_model='backup')])) as api:
            self.assertIs(judge('backup'), run)
            api.assert_not_called()
            checked = judge('three')
        self.assertEqual(checked['precision_review']['items']['q']['state'], 'uncertain')
        self.assertTrue(review_issue(checked['results'][0]))

    def test_local_choice_refinement_is_still_the_same_glyph(self):
        q = dict(id='q', type='选择', confirmed=True, answer='A')
        row = dict(id='q', transcription='A', verdict='correct', mark_box=BOX,
                   ink_bbox=[.155, .212, .175, .228], single_choice=True)
        refined = dict(row, local_choice_confirmed=True, ink_bbox=[.15, .213, .161, .222])
        self.assertEqual(_merge(row, refined, q, precise=True)[1], 'agreed')
        other = dict(refined, ink_bbox=[.143, .213, .154, .222])
        self.assertEqual(_merge(row, other, q, precise=True)[1], 'uncertain')

    def test_saved_holds_and_teacher(self):
        for state, second, tie in [('uncertain', {'read_model': 'two'}, {}),
                                   ('agreed', None, {}),
                                   ('conflict', {'read_model': 'two'}, {'state': 'resolved'}),
                                   ('missing', None, {})]:
            row = dict(id='q', verdict='correct', reviewed=True, auto_approved=True)
            pair = dict(state=state, first=dict(read_model='one'), second=second)
            run = dict(grading_mode='precise', results=[row], dual_review=dict(items={'q': pair}),
                       precision_review=dict(items={'q': tie}))
            enforce_run_review_holds(run)
            self.assertTrue(review_issue(row))
            self.assertNotIn('auto_approved', row)
            row.update(teacher_verdict=True, reviewed=True, verdict='partial')
            enforce_run_review_holds(run)
            self.assertFalse(review_issue(row))
            self.assertEqual(row['verdict'], 'partial')

    def test_offline_replay_does_not_settle_unreviewed_half(self):
        q = dict(id='q', type='单词拼写', confirmed=True, answer='seesaw', write_box=BOX)
        first = dict(id='q', verdict='needs_review', transcription='see saw', answer_bbox=BOX)
        run = dict(grading_mode='precise', results=[dict(first)], original_results=[first],
                   dual_review=dict(items={'q': dict(state='missing', second=None)}))
        self.assertEqual(replay_spelling(run, [q], {'q'}, PAPER), set())
        self.assertTrue(review_issue(run['results'][0]))

    def grade_sheet(self, retry):
        # 8 道独立小题，第二轮补齐漏题并增加独立仲裁。题序与第一轮相同。
        answers = {'clear': 'She reads daily.', 'half': 'She read every day.', 'wrong': 'A tree.',
                   'insert': 'She reads every day.', 'void': 'She reads daily.',
                   'unclear': 'She reads daily.', 'missing': 'She reads daily.', 'split': 'She reads daily.'}
        sheet = np.full((1420, 1000, 3), 255, np.uint8)
        template = dict(encode(sheet), paper_reference='physical_blank_v093', pdf_mm=PAPER)
        questions = []
        for n, (key, answer) in enumerate(answers.items()):
            y = 280 + 135*n
            questions.append(dict(QUESTION, id=key, label=str(n+1), page=1,
                                  write_box=[.15, (y-36)/1420, .72, (y+12)/1420]))
            if key == 'insert':
                answer = 'She reads     day.'
                cv2.putText(sheet, 'every', (310, y-22), cv2.FONT_HERSHEY_SIMPLEX, .45, (0, 0, 0), 1)
                cv2.polylines(sheet, [np.array([[312,y], [318,y-10], [324,y]])], False, (0, 0, 0), 2)
            cv2.putText(sheet, answer, (180, y), cv2.FONT_HERSHEY_SIMPLEX, .75, (0, 0, 0), 2)
            if key == 'void':
                cv2.line(sheet, (175, y-7), (362, y-10), (0, 0, 0), 2)
        page = dict(encode(sheet), pdf_mm=PAPER)
        calls = []

        def offline(config, prompt, pages):
            model = config['model']
            calls.append(model)
            items = []
            for key, answer in answers.items():
                if f'"{key}"' not in prompt or (key == 'missing' and model == 'two' and not retry):
                    continue
                if pages:
                    self.assertIn('插入符', prompt)
                    item = dict(id=key, transcription=answer, is_blank=False, uncertain=False)
                    if key == 'insert':
                        item.update(revision='inserted', inserted_text='every')
                    if key == 'unclear':
                        item.update(revision='inserted', inserted_text='yesterday')
                    if key == 'void' and model == 'two':
                        item.update(revision='cancelled', transcription='', is_blank=True)
                else:
                    self.assertIn('grammar_error', prompt)
                    wrong = key == 'wrong' or (key == 'split' and model == 'two')
                    item = dict(id=key, verdict='incorrect' if wrong else 'correct', reason='按题意判断')
                    if key == 'half':
                        item.update(meaning_correct=True, grammar_error='She read', reason='主谓不一致')
                items.append(item)
            return json.dumps(dict(items=items)), dict(http_status=200, finish_reason='stop')

        config = dict(model='one', _grading_mode='precise', max_calls=40)
        if retry:
            config['_tie_breaker'] = dict(model='three')
        with patch('core.engine._call_model_network', side_effect=offline):
            run = grade_with_review(config, questions, [template], dict(mapping=[1], pages=[page]),
                                    PAPER, lambda _: None, reviewer=dict(model='two'), scope='all',
                                    prepared={1: (page, {'alignment_checked': True})})
        self.assertEqual(set(calls), {'one', 'two', 'three'} if retry else {'one', 'two'})
        rows = {row['id']: row for row in run['results']}
        self.assertEqual(set(rows), set(answers))
        self.assertEqual(rows['half']['verdict'], 'partial')
        self.assertEqual(rows['half']['score_ratio'], .5)
        self.assertEqual(rows['clear']['verdict'], 'correct')
        self.assertEqual(rows['insert']['transcription'], answers['insert'])
        self.assertEqual(rows['insert']['verdict'], 'correct')
        self.assertEqual(rows['wrong']['verdict'], 'incorrect')
        self.assertEqual(run['dual_review']['items']['missing']['state'], 'agreed' if retry else 'missing')
        pending = {key for key, row in rows.items() if review_issue(row)}
        self.assertEqual(pending, {'void', 'unclear'} if retry else {'void', 'unclear', 'missing', 'split'})
        self.assertEqual(run['auto_review_summary']['remaining'], len(pending))
        if retry:
            self.assertEqual(run['precision_review']['items']['split']['state'], 'resolved')
            self.assertEqual(rows['split']['verdict'], 'correct')

    def test_first_round(self):
        self.grade_sheet(False)

    def test_second_round(self):
        self.grade_sheet(True)
