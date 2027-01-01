"""Synthetic fraction exercises only. No model, network, or local fixtures."""
from copy import deepcopy
from fractions import Fraction
import random
import re
import unittest
from unittest.mock import patch

from core.fraction_practice import issue, make_items, supports


class PracticeTests(unittest.TestCase):
    def test_scope(self):
        for skill in ('分数大小比较', '比较分数大小', '比较两个分数的大小', '分数的大小比较',
                      '同分母分数比较', '比较异分母分数的大小', '分数比较（异分母）',
                      '同分子分数比较', '同分母/异分母分数比较', '分数比大小'):
            self.assertTrue(supports('数学', '数与运算', skill), skill)
        self.assertTrue(supports('数学', '分数', '比较大小'))
        for args in [('语文', '分数', '分数比较'), ('数学', '小数', '比较大小'),
                     ('数学', '数与运算', '分数和小数比较'), ('数学', '分数', '加减法'),
                     ('数学', '运算', '比较大小'), ('数学', '分数', '分数比较应用题'),
                     ('数学', '数与运算', '异分母分数加法'), ('数学', '分数', '')]:
            self.assertFalse(supports(*args), args)
            with self.assertRaises(ValueError):
                make_items(*args, 3)

    def test_count_and_variation(self):
        args = ('数学', '数与运算', '分数比较')
        for count in (-1, 0, 11, 2.0, True, None):
            with self.assertRaises(ValueError):
                make_items(*args, count)
        state = random.getstate()
        with patch('core.fraction_practice.Random', side_effect=[random.Random(1), random.Random(2)]):
            self.assertNotEqual(make_items(*args, 5), make_items(*args, 5))
        self.assertEqual(state, random.getstate())

    def test_independent_exact_check_of_every_size_and_mode(self):
        fields = {'subject', 'domain', 'skill', 'type', 'prompt', 'answer', 'explanation'}
        for mode in ('', '同分母', '异分母', '同分子'):
            args = ('数学', '数与运算', mode+'分数比较')
            for count in range(1, 11):
                with self.subTest(mode=mode, count=count):
                    items = make_items(*args, count)
                    self.assertEqual(len(items), count)
                    seen = set()
                    for i, item in enumerate(items):
                        self.assertEqual(set(item), fields)
                        self.assertTrue(all(isinstance(s, str) and s.strip() and '\n' not in s
                                            for s in item.values()))
                        self.assertEqual(tuple(item[k] for k in ('subject','domain','skill')), args)
                        self.assertNotRegex(item['prompt'], r'[=<>]|答案|大于|小于|等于')
                        self.assertLess(len(item['prompt']), 48)
                        self.assertLess(len(item['answer']), 30)
                        raw = re.findall(r'(\d+)/(\d+)', item['prompt'])
                        ns, ds = zip(*raw)
                        if mode == '同分母':
                            self.assertEqual(len(set(ds)), 1)
                        if mode == '同分子':
                            self.assertEqual(len(set(ns)), 1)
                        if mode == '异分母':
                            self.assertEqual(len(set(ds)), len(ds))
                        values = [Fraction(int(n), int(d)) for n, d in raw]
                        self.assertTrue(all(0 < x < 1 for x in values))
                        key = tuple(sorted(values))
                        self.assertNotIn(key, seen)
                        seen.add(key)
                        expected = 3 if count >= 3 and i == count-1 else 2
                        self.assertEqual(len(raw), expected)
                        parts = item['answer'].split()
                        got = [Fraction(t) for t in parts[::2]]
                        self.assertEqual(sorted(got), sorted(values))
                        if expected == 3:
                            self.assertEqual(got, sorted(values))
                            self.assertNotEqual(got, values)
                        for x, op, y in zip(got, parts[1::2], got[1:]):
                            self.assertEqual(op, '<' if x < y else '>' if x > y else '=')
                        for left, right in re.findall(r'(\d+/\d+) = (\d+/\d+)', item['explanation']):
                            self.assertEqual(Fraction(left), Fraction(right))
                        self.assertEqual(issue(item), '')
                    if count >= 4 and mode in ('', '异分母'):
                        self.assertTrue(any('=' in t['answer'] for t in items))
                    if count >= 2:
                        self.assertEqual({c for t in items for c in t['answer'] if c in '<>'}, {'<', '>'})


class DraftChecks(unittest.TestCase):
    def item(self, **changes):
        base = dict(subject='数学', domain='数与运算', skill='异分母分数比较',
                    type='分数比较', prompt='请比较大小。', answer='', explanation='')
        base.update(changes)
        return base

    def test_bad_pair_anywhere_in_a_chain_or_explanation(self):
        for text in ('1/3 > 1/2.', '1/9 < 2/5 < 3/8', '三分之一大于二分之一',
                     '四分之一小于十一分之八小于七分之三', '1/3＝2/5', '6分之2＞1/2',
                     '四十五分之二十三等于九十分之四十五', '999999998/999999999 < 999999997/999999998'):
            for field in ('answer', 'explanation'):
                item = self.item(**{field: text})
                old = deepcopy(item)
                self.assertTrue(issue(item), text)
                self.assertEqual(item, old)

    def test_correction_or_disagreement(self):
        self.assertTrue(issue(self.item(answer='3/8', explanation='更正：选项乙，答案为 5/8。')))
        self.assertTrue(issue(self.item(answer='3/8', explanation='前面的解析自相矛盾。')))
        self.assertTrue(issue(self.item(answer='3/8', explanation='所以答案为八分之五。')))
        self.assertTrue(issue(self.item(answer='答案为3/8', explanation='最终答案为八分之五。')))
        self.assertFalse(issue(self.item(answer='3/8', explanation='所以答案为十六分之六。')))
        self.assertFalse(issue(self.item(answer='3/8', explanation='无需更正答案。')))

    def test_teacher_changes(self):
        item = make_items('数学', '分数', '同分母分数比较', 3)[-1]
        item['answer'] = ' > '.join(reversed(item['answer'].split(' < ')))
        self.assertTrue(issue(item))
        item['answer'] = '1/30 < 2/30 < 3/30'
        self.assertTrue(issue(item))
        self.assertTrue(issue(self.item(prompt='比较大小：1/3 ○ 2/5。', answer='>')))
        self.assertTrue(issue(self.item(prompt='比较大小，用符号连接 1/3 和 2/5。', answer='大于')))
        self.assertFalse(issue(self.item(prompt='比较大小：1/3 ○ 2/5。', answer='<')))
        self.assertFalse(issue(self.item(prompt='比较大小，用符号连接 1/3 和 2/5。',
                                         answer='1/3 = 5/15 < 6/15 = 2/5')))

    def test_no_guessing_or_rejecting_false_statements_used_for_teaching(self):
        for text in ('1/9 < 3/8 < 2/5', '四分之一小于七分之三小于十一分之八',
                     '五分之二等于十五分之六', '1/2 + 1/3 > 2/3', '1又1/2 > 3/4',
                     '2.1/3 > 1/2', '1/2 > 2/3 是错误的', '0/7 < 1/3', '1/0 > 1/2'):
            self.assertEqual(issue(self.item(answer=text)), '', text)
        for prompt in ('判断正误，写出理由。', '请举出一个反例。', '这种说法对吗？'):
            self.assertEqual(issue(self.item(prompt=prompt, explanation='1/2 > 2/3。更正为小于。')), '')
        self.assertEqual(issue(self.item(subject='英语', answer='1/2 > 3/4')), '')
        self.assertEqual(issue(self.item(prompt='先用掉1/3，后用掉剩下的1/4。还剩多少？',
                                         answer='1/3', explanation='先计算余量。')), '')
        self.assertEqual(issue(None), '')
