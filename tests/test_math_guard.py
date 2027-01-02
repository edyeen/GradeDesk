"""仅用自拟转录和固定判词检查数学应用题的给分边界。"""
import unittest

from core import engine, math_check
from core.auto_review import _check_math
from core.layout import review_issue
from core.partial_credit import hold_for_score


SINGLE = dict(id='a', type='应用题', layout_source='math_problem', _grading_preset='数学 v1.2',
              prompt='每包3元，4包要多少钱？', answer='12元', confirmed=True)
DOUBLE = dict(SINGLE, prompt='每包3元。（1）4包要多少钱？（2）付20元，找回多少元？',
              answer='（1）12元（2）8元', rubric='两问都正确才给满分。')


def full(text, reason='结果正确。', **extra):
    return dict(id='a', transcription=text, verdict='correct', reason=reason,
                is_blank=False, uncertain=False, **extra)


class MathGuard(unittest.TestCase):
    def test_half_point_is_not_half_of_four(self):
        row = dict(full('3×4=13元', '列式正确。'), verdict='partial', score_ratio=.5)
        for rule in ('满分4分，列式正确得半分。', '本题共四分，列式正确给0.5分。',
                     '总分2分，列式正确得部分分（半分）。', '满分4分，列式正确得半分，判半对。',
                     '满分四分，列式正确不得给一半分值。'):
            with self.subTest(rule=rule):
                q = dict(SINGLE, rubric=rule)
                checked = engine.apply_rubric(q, row, row)
                self.assertEqual(checked['verdict'], 'needs_review')
                self.assertNotIn('score_ratio', checked)
                self.assertTrue(hold_for_score(q, row, row)['partial_score_hold'])
        q = dict(SINGLE, rubric='满分4分，列式正确得一半分值。')
        self.assertTrue(hold_for_score(q, row, dict(row, reason='本题实得半分。')))
        self.assertEqual(row['score_ratio'], .5)

    def test_question_total_wordings_are_not_half_credit(self):
        row = dict(full('3×4=13元', '列式正确。'), verdict='partial', score_ratio=.5)
        for heading in ('本题4分', '每题四分', '（每小题 4 分）', '这道题计4分',
                        '该题分值为４分', '本小题总计4分', '此题：4分', '每道题各4分'):
            for award in ('半分', '0.5分', '一半分值'):
                q = dict(SINGLE, rubric=heading + '，列式正确给' + award + '。')
                with self.subTest(rule=q['rubric']):
                    expected = 'partial' if award == '一半分值' else 'needs_review'
                    self.assertEqual(engine.apply_rubric(q, row, row)['verdict'], expected)
                    self.assertEqual(bool(hold_for_score(q, row, row)), expected == 'needs_review')
        for text in ('每题4分钟', '本题4分米', '每题4分之1', '本题得4分', '“本题4分”', '本题1分'):
            with self.subTest(text=text):
                q = dict(SINGLE, rubric=text + '，列式正确给半分。')
                self.assertEqual(engine.apply_rubric(q, row, row)['verdict'], 'partial')

    def test_half_credit_and_legacy_rules(self):
        row = dict(full('3×4=13元', '仅列式正确。'), verdict='partial', score_ratio=.5)
        for rule in ('满分四分，列式正确得一半分值。', '满分4分，列式正确给半对。',
                     '满分1分，列式正确得半分。', '列式正确得半分。', '满分4分，列式正确得部分分（2分）。',
                     '跑了半分钟，走了0.5分米。满分4分，列式正确得一半分值。'):
            with self.subTest(rule=rule):
                self.assertEqual(engine.apply_rubric(dict(SINGLE, rubric=rule), row, row), row)
        for change in (dict(_grading_preset='数学 v1.1'), dict(_grading_preset='历史 v1.2'),
                       dict(omr_boxes=[[0, 0, 1, 1]]), dict(layout_source='manual', type='计算题')):
            q = dict(SINGLE, rubric='满分4分，列式正确得半分。', **change)
            self.assertEqual(engine.apply_rubric(q, row, row), row)

    def assert_held(self, q, row, keyword):
        original = row.copy()
        note = math_check.written_issue(q, row)
        self.assertIn(keyword, note or '')
        self.assertEqual(row, original)
        result = _check_math({}, dict(results=[row]), [q], {}, None, None, None)
        held, = result['results']
        self.assertTrue(review_issue(held))
        self.assertEqual(held['verdict'], 'needs_review')
        self.assertEqual(held['transcription'], original['transcription'])
        self.assertNotIn('score_ratio', held)
        self.assertNotIn('auto_approved', held)

    def test_last_equation_with_an_answer(self):
        for text in ('3×4=13元\n答：13元', '3×4＝13（元）。 答: 一共需要13.0元。',
                     '3×4\n=13\n答：13元。', '3×4=13元\n答：12元。'):
            with self.subTest(text=text):
                self.assert_held(SINGLE, full(text, score_ratio=1, auto_approved=True), '验算')
        self.assert_held(SINGLE, full('3×4=12元\n答：13元。'), '答句')
        self.assert_held(dict(SINGLE, prompt='给4人分别买一份3元的点心，一共要多少钱？'),
                         full('3×4=13元\n答：13元。'), '验算')

    def test_no_guess_across_quantities_or_questions(self):
        for q, text in (
                (SINGLE, '3×4=12（元）\n答：需12元。'),
                (SINGLE, '3×4=12元\n答：12元5角。'),
                (dict(SINGLE, answer='1.2米'), '30×4=120厘米\n答：1.2米。'),
                (dict(SINGLE, answer='1.2米'), '30×4=1.2米\n答：120厘米。'),
                (dict(SINGLE, prompt='每段30厘米，4段共多少米？', answer='1.2米'), '30×4=1.2米\n答：1.2米。'),
                (dict(SINGLE, prompt='每包250克，8包共多少千克？', answer='2千克'), '250×8=2千克\n答：2千克。'),
                (dict(SINGLE, rubric='先换算为米。'), '30×4=1.2米\n答：1.2米。'),
                (dict(SINGLE, answer='50%'), '1÷2=0.5\n答：50%。'),
                (dict(SINGLE, answer='3.3米'), '10÷3≈3.3米\n答：3.3米。'),
                (dict(SINGLE, rubric='保留一位小数。'), '10÷3=3.3米\n答：3.3米。'),
                (DOUBLE, '3×4=12元\n20-12=8元\n答：12元，8元。'),
                (DOUBLE, '3×4=12元\n20-12=8元\n答：12元。'),
                (SINGLE, '3×4=12元\n答：还差1元。')):
            with self.subTest(text=text):
                self.assertFalse(math_check.written_issue(q, full(text)))

    def test_explicit_unanswered_part_against_full_credit(self):
        for reason in ('第一问正确，第二问未作答。', '学生没有回答第2小问。', '（2）漏答。',
                       '只答了第一问。', '第一问列式正确，但漏答第二问。', '第 2 问未答。', '第（2）问未解答。'):
            with self.subTest(reason=reason):
                self.assert_held(DOUBLE, full('（1）3×4=12元', reason), '漏答')
        self.assert_held(dict(DOUBLE, prompt='需多少钱？找回多少钱？', answer='12元、8元', rubric=''),
                         full('12元', '第二问未作答。'), '漏答')

    def test_complete_optional_or_unclear_parts(self):
        for reason in ('两问均正确。', '第二问未写答句，但已列式算出。', '第二问未作答句，结果正确。',
                       '没有漏答第二问。', '若第二问未作答则不给满分。', '第二问未作答的判断有误。',
                       '第二问未单独作答，已在第一问一并回答。', '第一问和第二问都未漏答。',
                       '第二问未作答，实际已写出答案。'):
            with self.subTest(reason=reason):
                self.assertFalse(math_check.written_issue(DOUBLE, full('12元、8元', reason)))
        omitted = full('12元', '第二问未作答。')
        for q in (SINGLE, dict(DOUBLE, rubric='只判第一问。'), dict(DOUBLE, rubric='第二问选做。'),
                  dict(DOUBLE, rubric='两问任选一问作答。'), dict(DOUBLE, rubric='第二问可以不答。')):
            self.assertFalse(math_check.written_issue(q, omitted))
        for q, row in [(DOUBLE, omitted), (SINGLE, full('3×4=13元\n答：13元'))]:
            for change in (dict(_grading_preset='数学 v1.1'), dict(_grading_preset='语文 v1.2'),
                           dict(_grading_preset=None)):
                self.assertFalse(math_check.written_issue(dict(q, **change), row))
            for change in (dict(teacher_verdict=True), dict(revision_state='replaced'),
                           dict(verdict='partial'), dict(verdict='needs_review')):
                self.assertFalse(math_check.written_issue(q, dict(row, **change)))
