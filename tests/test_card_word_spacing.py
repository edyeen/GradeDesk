"""首字母填空和单词断开的判分、终审与旧终审记录校验。仅使用合成读数。"""
from copy import deepcopy
import unittest
from unittest.mock import patch

from core.card_judge import adjudicate, card, judge_pending, restore_verified_cards
from core.dual_review import _merge
from core.layout import enforce_run_review_holds, review_issue
from core.spelling import spelling_spec, spelling_verdict


PAPER = [195, 270]
BOX = [.3, .37, .42, .4]
Q = dict(id='q', page=1, label='1', type='首字母填空', confirmed=True,
         prompt='We can j____ the club.', answer='join', write_box=BOX, rubric='按拼写判分')


def reading(text, **extra):
    return dict(id='q', page=1, transcription=text, verdict='needs_review',
                answer_bbox=BOX, mark_box=BOX, ink_bbox=BOX, uncertain=False,
                is_blank=False, literal_chars=list(text), **extra)


def decision(text, verdict):
    return dict(answer=text, verdict=verdict, reason='核对本题书写', blank=False, confidence='high')


class CardWordSpacing(unittest.TestCase):
    def check_verdict(self, q, text, expected):
        row = reading(text)
        first = spelling_verdict(q, row, spelling_spec(q), True)
        self.assertEqual(first['verdict'], expected)
        for verdict, ratio in (('correct', 1), ('partial', .5), ('incorrect', 0)):
            with self.subTest(text=text, verdict=verdict, expected=expected):
                candidate = deepcopy(row)
                accepted = adjudicate(candidate, q, decision(text, verdict), PAPER)
                self.assertEqual(accepted, verdict == expected)
                if accepted:
                    self.assertEqual((candidate['verdict'], candidate['score_ratio']), (expected, ratio))
                    self.assertEqual(candidate['transcription'], text)
                else:
                    self.assertEqual(candidate, row)

    def test_mandatory_initial_rejects_full_credit_for_split_word(self):
        for change in (dict(rubric='必须写出首字母'), dict(group='请不要遗漏首字母'),
                       dict(prompt='无需写释义，但必须填写首字母。We can j____ the club.'),
                       dict(type='首字母填空（完整单词）'), dict(rubric='请把首字母一并写出'),
                       dict(group='请写全单词（包括首字母）'), dict(rubric='首字母也写上'),
                       dict(prompt='Do not omit the first letter. We can j____ the club.')):
            with self.subTest(change=change):
                q = dict(Q, **change)
                self.check_verdict(q, 'j oin', 'partial')
                self.check_verdict(q, 'oin', 'incorrect')
                self.check_verdict(q, 'join', 'correct')

    def test_printed_initial_is_not_a_broken_word(self):
        for rule in ('不用再写首字母', '首字母已给出，不要求完整拼写',
                     '只写剩余字母，不可省略标点', '必须写出首字母后面的字母',
                     '不能省略首字母后面的字母', '首字母要大写，但不需要再写'):
            with self.subTest(rule=rule):
                q = dict(Q, rubric=rule)
                for text in ('oin', 'j oin', 'join'):
                    self.check_verdict(q, text, 'correct')
                self.check_verdict(q, 'jo in', 'partial')
                self.check_verdict(q, 'oi', 'incorrect')

    def test_repeated_initial_case_variants_and_ambiguous_reads(self):
        q = dict(Q, prompt='The liquid will o____ out.', answer='ooze')
        self.check_verdict(q, 'o oze', 'correct')
        self.check_verdict(q, 'o ze', 'partial')
        self.check_verdict(q, 'ze', 'incorrect')
        q = dict(Q, answer='colour / color', prompt='What c____ is it?')
        self.check_verdict(q, 'c olour', 'correct')
        self.check_verdict(q, 'c olor', 'correct')
        self.check_verdict(q, 'co lor', 'partial')
        self.check_verdict(dict(Q, rubric='区分大小写'), 'J oin', 'needs_review')
        for text in ('j o in', 'j oi', 'join the', 'canjoin', '?'):
            self.check_verdict(Q, text, 'needs_review')

    def test_normal_word_and_independent_phrase_keep_different_spacing_rules(self):
        word = dict(Q, type='单词拼写', prompt='Spell it.', answer='seesaw')
        self.check_verdict(word, 'see saw', 'partial')
        self.check_verdict(word, 'see  saw.', 'partial')
        phrase = dict(word, type='短语默写', answer='ice cream')
        for text in ('ice cream', 'icecream'):
            self.assertTrue(adjudicate(reading(text), phrase, decision(text, 'correct'), PAPER))
        variants = dict(Q, answer='join / take part', rubric='必须写出首字母')
        self.check_verdict(variants, 'j oin', 'partial')
        for text in ('take part', 'takepart'):
            self.assertTrue(adjudicate(reading(text), variants, decision(text, 'correct'), PAPER))
        free = dict(Q, type='英语简答题', answer='join', rubric='意思正确即可')
        self.assertTrue(adjudicate(reading('take part'), free, decision('take part', 'correct'), PAPER))

    def test_two_different_internal_breaks_are_not_full_credit(self):
        required = dict(Q, group='必须写全单词')
        for precise in (True, False):
            first = dict(reading('j oin'), verdict='partial', score_ratio=.5)
            for text, verdict in (('jo in', 'partial'), ('join', 'correct')):
                other = dict(reading(text), verdict=verdict)
                merged, _ = _merge(first, other, required, precise=precise)
                self.assertTrue(review_issue(merged))
                self.assertFalse(merged.get('spacing_confirmed'))
            merged, _ = _merge(dict(first, verdict='correct', score_ratio=1),
                               dict(reading('join'), verdict='correct'), Q, precise=precise)
            self.assertEqual(merged['verdict'], 'correct')

    def test_card_gets_the_rule_from_the_group_without_copying_the_group(self):
        import numpy as np
        from core.geometry import encode
        page = encode(np.full((700, 500, 3), 255, np.uint8))
        run = dict(coordinate_space='template', review_pages={'1': page})
        for rule, hint in (('首字母不得省略', '必须写全'), ('只需写后半词', '允许只写')):
            q = dict(Q, group='合成组名，' + rule)
            prompt, _ = card(run, reading('j oin'), q)
            self.assertIn(hint, prompt)
            self.assertNotIn('合成组名', prompt)

    def test_pending_card_cannot_record_a_conflicting_verdict_or_edit_teacher_decisions(self):
        q = dict(Q, rubric='必须写出首字母')
        first = dict(reading('j oin'), verdict='partial', score_ratio=.5, read_model='reader')
        pair = dict(first=first, second=reading('j oin', read_model='checker'), state='uncertain')
        row = reading('j oin')
        run = dict(grading_mode='precise', results=[row], dual_review=dict(items={'q': pair}))

        def judge(verdict):
            with patch('core.card_judge.card', return_value=('模拟题卡', [])), \
                    patch('core.card_judge.ask', return_value=decision('j oin', verdict)) as ask:
                judge_pending(dict(_tie_breaker=dict(model='judge')), run, [q], PAPER,
                              lambda _: None, lambda _: None)
                return ask.call_count

        self.assertEqual(judge('correct'), 1)
        self.assertTrue(review_issue(row))
        self.assertFalse(row['card_judge']['accepted'])
        self.assertNotIn('precision_review', run)
        self.assertEqual(judge('partial'), 1)
        enforce_run_review_holds(run)
        self.assertFalse(review_issue(row))
        third = run['precision_review']['items']['q']['third']
        self.assertEqual((third['verdict'], third['score_ratio']), ('partial', .5))
        self.assertNotIn('literal_chars', third)
        for field in ('teacher_verdict', 'teacher_transcription', 'reviewed', 'manual_mark'):
            run['results'] = [reading('j oin', **{field: True})]
            before = deepcopy(run['results'])
            self.assertEqual(judge('partial'), 0)
            self.assertEqual(run['results'], before)

    def test_legacy_full_score_for_internal_gap_cannot_supply_missing_audit(self):
        q = dict(Q, rubric='首字母不得省略')
        saved = dict(decision('j oin', 'correct'), accepted=True, model='judge')
        row = reading('j oin', score_ratio=1, auto_review='resolved', incomplete_review_hold=True,
                      card_judge=saved)
        pair = dict(first=dict(reading('j oin'), verdict='correct', read_model='reader'),
                    second=dict(reading('j oin'), verdict='partial', read_model='checker'), state='conflict')
        run = dict(results=[row], grading_mode='precise', dual_review=dict(items={'q': pair}))
        restore_verified_cards(run, [q], PAPER)
        self.assertNotIn('precision_review', run)
        self.assertTrue(review_issue(row))
