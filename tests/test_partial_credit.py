"""自拟匿名材料题，固定模型回包只验证分值能否安全表达。"""
import json
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from core import engine, subjects
from core.auto_review import grade_with_review, merge_auto_review, review_plan
from core.card_judge import adjudicate
from core.dual_review import _merge, compact, reconcile_tie
from core.geometry import encode
from core.layout import review_issue
from server.student_ai_review import _prediction


PAPER = [195, 270]
BOX = [.18, .28, .48, .32]
Q = dict(id='q', label='1', page=1, type='材料分析题', confirmed=True,
         prompt='概括三项改进办法。', answer='换灯、补书、延长开放时间。',
         rubric='三项依次2、1、1分。共4分，恰得2分判半对。',
         write_box=[.15,.26,.7,.35], mark_x=.5, mark_y=.3)
READ = dict(id='q', transcription='补充图书', is_blank=False, uncertain=False, answer_bbox=BOX)


def partial(reason, **extra):
    return dict(id='q', verdict='partial', reason=reason, **extra)


class PartialCreditTests(unittest.TestCase):
    def test_半对之外的中间分复核不否决明确授权(self):
        q = dict(Q, rubric='三点依次为1分、2分、1分，满分4分。恰得2分判半对，其他中间分需交老师核对。')
        for note in ('仅命中第二项，恰得2分。','答出第二点。恰得2分（总分一半），按规则判半对。',
                     '第一项0分，第二项2分，第三项0分。本题得分 2/4 分。'):
            with self.subTest(note=note):
                self.assertEqual(engine.apply_rubric(q,READ,partial(note))['verdict'],'partial')
        for note in ('只按规则评分。恰得2分判半对。','恰得2分，判半对。','只答出第一点，恰得1分。',
                     '答对前两项，恰得3分。','如果恰得2分就能判半对。'):
            with self.subTest(note=note):
                self.assertEqual(engine.apply_rubric(q,READ,partial(note))['verdict'],'needs_review')
        for requirement in ('所有中间分需交老师核对','此分值须教师复核','其他中间分和半对都要由老师确认',
                            '其他中间分需交老师核对。半对也要老师决定'):
            with self.subTest(requirement=requirement):
                rule=q['rubric'].replace('其他中间分需交老师核对',requirement)
                self.assertFalse(engine.allows_partial(dict(q,rubric=rule)))

    def test_中文分值比例符号及实际满分与得分率分开核对(self):
        for rule in ('三项依次一分、两分、一分，满分四分。恰得两分判半对。',
                     '分值按1∶2∶1计，总分4分。得2分判半对。',
                     '权重分别为一比二比一，满分四分。得两分判半对。'):
            q = dict(Q, rubric=rule)
            for note in ('只答对首点，实得1分。', '前两项正确，得3/4。', '只命中一点。',
                         '本题实际得分3/6。', '答中两点，依次1、1分，得3/4。',
                         '本题实际得分为3/6分。', '本题得分三分/六分。', '实得四分之三。', '实际得分3⁄6分。'):
                with self.subTest(rule=rule, note=note):
                    self.assertEqual(engine.apply_rubric(q, READ, partial(note))['verdict'], 'needs_review')
            for note in ('本题实得两分。', '本题实际得分为2/4分。', '得分率为1/2。', '得分率为百分之五十。',
                         '实得二分之一。', '实得百分之五十。'):
                with self.subTest(rule=rule, note=note):
                    self.assertEqual(engine.apply_rubric(q, READ, partial(note)), partial(note))

    def test_引文与实际给分分开核对(self):
        q = dict(Q, rubric='两项等权，答对一项给半对。')
        for text in ('材料甲记载：本地盐商共得3/4。', '史料二写道：当年，商会共得四分之三。',
                     '文献记载，本地商人共得四分之三。', '两次记录分别为八时十五分、九时三十分。',
                     '材料乙中“商会共得3/4”是原话。'):
            with self.subTest(text=text):
                vote = partial(text+'第二项漏答。')
                self.assertEqual(engine.apply_rubric(q, READ, vote), vote)
                for sep in ('。', '，'):
                    note = text[:-1]+sep+'本题实际得分为3/4。'
                    self.assertEqual(engine.apply_rubric(q, READ, partial(note))['verdict'], 'needs_review')

    def test_半对授权须区分内容否定与撤销规则(self):
        vote = partial('第一点成立。实得1/2。')
        for rule in ('指出春汛但未写出排除项，给半对。', '两项等权，引用材料中的否定观点不扣分，仅答对一项给半对。',
                     '两项等权，答中一项给半对。涂改不清交教师复核。', '仅写清原因判半对。'):
            q = dict(Q, rubric=rule, answer='是否为人为拆除，材料没有证据。')
            with self.subTest(rule=rule):
                self.assertEqual(engine.apply_rubric(q, READ, vote), vote)
                for suffix in ('但不得给半对。', '只判对错。', '须教师确认。'):
                    self.assertFalse(engine.allows_partial(dict(q, rubric=rule+suffix)))
                self.assertFalse(engine.allows_partial(dict(q, answer='是否给半对由老师决定。')))
        for rule in ('仅答对一项判半对的规定已取消，一律按全对或全错处理。',
                     '仅写清原因判半对的规则现已撤销。', '仅答对一项判半对。现只按全对或全错处理。',
                     '答出一点给半对的办法作废。', '未明确授权给半对。', '给半对，须教师确认。',
                     '未获授权，给半对。', '“仅答对一项判半对”的规定已被取消。', '答对一点给半对，现已取消。'):
            q = dict(Q, rubric=rule)
            with self.subTest(rule=rule):
                self.assertFalse(engine.allows_partial(q))
                self.assertEqual(engine.apply_rubric(q, READ, vote)['verdict'], 'needs_review')

    def test_撤销授权后无分值的旧判词也不能通过复判(self):
        vote = dict(READ, **partial('仅答出一点。'), mark_box=BOX, page=1)
        for q in (dict(Q, rubric='答对一项给半对。此规定已取消。'),
                  dict(Q, rubric='答对一项给半对。', answer='甲乙均须答对，只判对错。')):
            self.assertEqual(_prediction(json.dumps(vote), q)['verdict'], 'needs_review')
            self.assertEqual(_merge(vote, vote, q, precise=True)[1], 'uncertain')
            current = dict(READ, verdict='needs_review')
            self.assertEqual(reconcile_tie(current, vote, vote, vote, q)[1], 'uncertain')

    def test_无分值的半对票也须逐票核实教师授权(self):
        first = dict(READ, **partial('只答对一项。'), page=1, mark_box=BOX, score_ratio=.5)
        second = dict(READ, **partial('只答对一点。'), page=1, mark_box=BOX)
        current = dict(READ, verdict='needs_review', page=1)
        allowed = dict(Q, rubric='只答对一项给半对。')
        for q in (dict(Q, rubric='禁止给半对。'), dict(Q, rubric=''),
                  dict(Q, rubric='是否给半对由教师确定。'),
                  dict(allowed, answer='甲和乙。不得给半对。'),
                  dict(allowed, answer='甲和乙。No partial credit.')):
            with self.subTest(rule=q['rubric'], answer=q['answer']):
                self.assertEqual(engine.apply_rubric(q, READ, first)['verdict'], 'needs_review')
                correct = dict(second, verdict='correct')
                held = [_merge(first, second, q, precise=precise) for precise in (False, True)]
                # 即使另外两遍都判对，也不能漏掉恢复票或仲裁中夹带的未授权半对。
                held.append(_merge(correct, correct, q, recovery=first, precise=True))
                held.append(reconcile_tie(current, compact(first), None, compact(second), q))
                held.append(reconcile_tie(current, compact(correct), compact(second), compact(correct), q))
                for row, state in held:
                    self.assertEqual((state, row['verdict']), ('uncertain', 'needs_review'))
                    self.assertTrue(row['partial_score_hold'])
                    self.assertNotIn('score_ratio', row)
                    self.assertNotIn('auto_approved', row)
                for before, after in ((current, second), (first, second), (first, correct)):
                    rows, count = merge_auto_review([before], [after], [q], {'q':'line'})
                    self.assertEqual((count, rows[0]['auto_review'], rows[0]['verdict']),
                                     (0, 'unresolved', 'needs_review'))
                    self.assertNotIn('score_ratio', rows[0])
        self.assertEqual(first['score_ratio'], .5)
        self.assertEqual(_merge(first, second, allowed, precise=True)[1], 'agreed')
        self.assertEqual(reconcile_tie(current, compact(first), None, compact(second), allowed)[1], 'resolved')
        self.assertEqual(merge_auto_review([current], [second], [allowed], {'q':'line'})[1], 1)

    def test_内置拼写断词半对须能由转录复算且不能越过教师禁令(self):
        from core.spelling import spelling_spec, spelling_verdict
        q = dict(Q, type='首字母填空', prompt='We can j____ the club.', answer='join', rubric='必须写出首字母。')
        read = dict(READ, transcription='j oin', literal_chars=list('j oin'))
        vote = dict(read, **spelling_verdict(q, read, spelling_spec(q), True), page=1, mark_box=BOX)
        current = dict(read, verdict='needs_review', page=1)
        self.assertEqual(vote['verdict'], 'partial')
        for question, other, accepted in (
                (q, vote, True),
                (dict(q, rubric=q['rubric'] + '禁止给半对。'), vote, False),
                (dict(q, rubric='只需写后半词。'), vote, False),
                (q, dict(vote, spelling_checked='false'), False),
                (q, dict(vote, transcription='join', literal_chars=list('join')), False)):
            with self.subTest(rule=question['rubric'], text=other['transcription']):
                self.assertEqual(_merge(vote, other, question, precise=True)[1],
                                 'agreed' if accepted else 'uncertain')
                self.assertEqual(reconcile_tie(current, compact(vote), None, compact(other), question)[1],
                                 'resolved' if accepted else 'uncertain')
                self.assertEqual(merge_auto_review([current], [other], [question], {'q':'line'})[1], int(accepted))

    def test_独立的涂改复核条件不影响清晰作答(self):
        q = dict(Q, rubric='答对一项给半对。涂改不清交教师复核。')
        for uncertain in (True, False):
            replies = [(json.dumps(dict(items=[r])), {}) for r in (dict(READ, uncertain=uncertain), partial('答对一点。'))]
            with patch('core.engine.call_model', side_effect=replies):
                row, = engine.grade({}, [q], [])
                self.assertEqual(row['verdict'], 'needs_review' if uncertain else 'partial')

    def test_保留教师原文后续限制并检查明确标出的满分(self):
        rule = '答对一半给半对。\n学科规则（服从本题教师要求）：本题禁止给半对。'
        q = dict(Q, rubric=rule)
        self.assertFalse(engine.allows_partial(q))
        project = dict(subject_pack=subjects.preset('自定义', '教师确认标准优先'))
        merged, = subjects.apply_rules(project, [q])
        self.assertFalse(engine.allows_partial(merged))
        self.assertEqual(subjects.apply_rules(project, [merged]), [merged])
        self.assertEqual(engine.apply_rubric(Q, READ, partial('本题得分为3分/6分。'))['verdict'], 'needs_review')
        self.assertEqual(engine.apply_rubric(Q, READ, partial('本题得分为2分/4分。'))['verdict'], 'partial')
        self.assertEqual(engine.apply_rubric(Q, READ, partial('得分率为1/2。'))['verdict'], 'partial')

    def test_不等权两种半分组合与四分之一四分之三(self):
        for text, reason, expected in [
                ('换灯', '首点独得2/4。', 'partial'),
                ('补书并延长开放', '后两点合计2/4。', 'partial'),
                ('补书', '只得1/4，判半对。', 'needs_review'),
                ('换灯并补书', '得3/4。', 'needs_review'),
                ('补书', '按本题规则，得2分判半对。命中一点。', 'needs_review'),
                ('补书', '命中其中一点。', 'needs_review')]:
            read = dict(READ, transcription=text)
            replies = [(json.dumps(dict(items=[r])), {}) for r in (read, partial(reason, score_ratio=.5))]
            with self.subTest(reason=reason), patch('core.engine.call_model', side_effect=replies):
                result, = engine.grade({}, [Q], [])
                self.assertEqual(result['verdict'], expected)
                self.assertIn(reason, result['reason'])
                self.assertEqual(result.get('score_ratio'), .5 if expected == 'partial' else None)

    def test_只按本题授权不从学科提示推导半分(self):
        for rule, extra, expected in [
                ('各1分，仅答对一项给半对。', '涂改不清交教师复核。', 'partial'),
                ('不允许给半对。', '只答对一项判半对。', 'needs_review'),
                ('按要点计分。', '只答对一项给半对。', 'needs_review'),
                ('分别为2分、1分、1分，得2分判半对。', '按题意。', 'partial'),
                ('各项权重不同，禁止给半对。', '按题意。', 'needs_review')]:
            q = dict(Q, rubric=rule)
            merged, = subjects.apply_rules(dict(subject_pack=subjects.preset('通用', extra)), [q])
            for item in (q, merged):
                with self.subTest(rule=rule, appended=item is merged):
                    self.assertEqual(engine.apply_rubric(item, READ, partial('本题得分2/4。'))['verdict'], expected)

    def test_数字须有给分语境且以总计为准(self):
        ordinary = dict(Q, rubric='满分4分，答对第一项给半对。')
        for note in ('教材中的“本题得分为1/3”是原话。', '先通分后，得1/4，第二步有误。',
                     '教材示例：共得3分。学生只答出第一项。',
                     '教材举例：本题得分为1/4。只答出第一项。', '用时1/4分。',
                     '第一点得1分，第二点得0分。', '教材提到红队1分，蓝队2分。只答出一项。',
                     '12时30分到达，步行1分30秒，用时3分钟。', '只选出1/3个选项，符合少选条件。',
                     '正确说出材料里3/4的用途。', '满分4分，仅答出第一项。'):
            with self.subTest(note=note):
                self.assertEqual(engine.apply_rubric(ordinary, READ, partial(note)), partial(note))
        for note in ('本题得分２／４。', '2/4分。', '得分率为50%。', '两处各得1分，合计2分。',
                     '第一项得0分，另外两项各1分，本题共得2分。'):
            self.assertEqual(engine.apply_rubric(Q, READ, partial(note)), partial(note))
        for rule in ('两趟列车分别为8时15分、9时30分。', '两人用时12分30秒、10分20秒。',
                     '教材原文：红队1分，蓝队2分。', '总分为4分，每项2分。', '两项各占权重1/2。'):
            q = dict(ordinary, rubric=rule + '只答对其中一项给半对。')
            self.assertEqual(engine.apply_rubric(q, READ, partial('答对一项。'))['verdict'], 'partial')
        for vote in (partial('得分为1/3。'), partial('应得3分（满分4分）。'), partial('实际得分为75%。'),
                     partial('本题3/4分。'), partial('1/3分，仅答出一点。'), partial('1分/4分，仅答出一点。'),
                     partial('本题实际得分2分，满分3分。'), partial('观点1分，理由2分，只答出观点。'),
                     partial('三项分别2、1、1分，只答出一点。'), partial('得分 1 分 / 总分 4 分。'),
                     partial('按比例给分。', score_ratio=.25), partial('仅有一项。', score_ratio=1/3)):
            with self.subTest(vote=vote):
                result = engine.apply_rubric(ordinary, READ, vote)
                self.assertEqual(result['verdict'], 'needs_review')
                self.assertNotIn('score_ratio', result)

    def test_旧票复判仲裁及终审不得把非半分变成半对(self):
        good = dict(READ, **partial('合计2/4。'), mark_box=BOX, page=1)
        bad = dict(good, reason='应得1/4。', score_ratio=.5)
        current = dict(READ, verdict='needs_review', page=1)
        for a, b in ((bad, good), (good, bad), (bad, bad)):
            row, state = _merge(a, b, Q, precise=True)
            self.assertEqual((state, row['verdict']), ('uncertain', 'needs_review'))
            self.assertNotIn('score_ratio', row)
            rows, resolved = merge_auto_review([a], [b], [Q], {'q':'line'})
            self.assertEqual((resolved, rows[0]['verdict']), (0, 'needs_review'))
            _, state = reconcile_tie(current, compact(a), None, compact(b), Q)
            self.assertEqual(state, 'uncertain')
        self.assertEqual(reconcile_tie(current, good, None, good, Q)[1], 'resolved')
        extra = dict(confidence='high', answer=READ['transcription'], blank=False)
        self.assertFalse(adjudicate(current.copy(), Q, dict(bad, **extra), PAPER))
        self.assertTrue(adjudicate(current.copy(), Q, dict(good, **extra), PAPER))
        held = engine.apply_rubric(Q, READ, bad)
        self.assertFalse(adjudicate(held, Q, dict(good, **extra), PAPER))
        self.assertIn('1/4', held['reason'])
        teacher = dict(bad, teacher_verdict=True, reviewed=True)
        self.assertFalse(review_plan([teacher], [Q], independent=True, scope='all'))
        self.assertEqual(merge_auto_review([teacher], [good], [Q], {'q':'line'})[0], [teacher])

    def test_主动重判不提供非半分的可采用半对建议(self):
        for note, expected in [('实际得分 1/4。', 'needs_review'), ('合计2/4。', 'partial')]:
            raw = json.dumps({**READ, **partial(note)})
            result = _prediction(raw, Q)
            self.assertEqual(result['verdict'], expected)
            self.assertIn(note, result['reason'])
        for rule, note in [('观点：1分，理由：2分，恰得一半给半对。', '答对一个要点。'),
                           ('权重分别为2、1、1，恰得一半判半对。', '答对一个要点。'),
                           ('三点依次2、1、1分，禁止给半对。', '合计2/4。')]:
            q = dict(Q, rubric=rule)
            vote = dict(READ, **partial(note), mark_box=BOX)
            self.assertEqual(_prediction(json.dumps(vote), q)['verdict'], 'needs_review')
            self.assertEqual(_merge(vote, vote, q, precise=True)[1], 'uncertain')
            current = dict(READ, verdict='needs_review')
            self.assertEqual(reconcile_tie(current, vote, vote, vote, q)[1], 'uncertain')

    def test_合成卷初判复判及后续自动审核均保护非半分(self):
        sheet = np.full((1200,870,3), 255, np.uint8)
        blank = dict(encode(sheet), paper_reference='physical_blank_v093', pdf_mm=PAPER)
        cv2.putText(sheet, 'Sample', (158,373), 0, .75, (0,0,0), 2)
        page = dict(encode(sheet), pdf_mm=PAPER)
        for bad_model in ('alpha', 'beta', None):
            def transport(config, prompt, images):
                if images:
                    row = dict(READ, answer_bbox=[.15,.3,.52,.68])
                else:
                    row = partial('本题得分1/4。' if config['model'] == bad_model else '得分2/4。')
                return json.dumps(dict(items=[row])), dict(http_status=200, finish_reason='stop')

            with self.subTest(model=bad_model), patch('core.engine._call_model_network', side_effect=transport) as api:
                config = dict(model='alpha', _grading_mode='precise', _tie_breaker=dict(model='gamma'))
                run = grade_with_review(config, [Q], [blank], dict(mapping=[1], pages=[page]), PAPER,
                                        lambda _:None, reviewer=dict(model='beta'), scope='all',
                                        prepared={1:(page, {'alignment_checked':True})})
                row, = run['results']
                self.assertEqual(api.call_count, 2 if bad_model == 'alpha' else 4)
                self.assertEqual(review_issue(row), bool(bad_model))
                self.assertEqual(row['verdict'], 'needs_review' if bad_model else 'partial')
                if bad_model:
                    self.assertIn('1/4', row['reason'])
