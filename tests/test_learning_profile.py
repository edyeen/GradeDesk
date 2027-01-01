"""单人学情的合成题次及临时班级库回归。"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from core.classrooms import ClassRegister
from core.learning_atoms import atom_evidence
from core.learning_profile import personal_profile, target_atom


MATH = ('数学', '数与运算', '分数比较')
ENGLISH = ('英语', '语法结构', '一般过去时')


def record(day=1, n=1, verdict='incorrect', **changes):
    row = dict(student_id='s', student_name='示例', assignment_id=f'a{day}', batch_id='b',
               date=f'2026-01-{day:02}', assignment_name='同名练习', question_id=f'q{n}', ordinal=n,
               question_type='填空题', prompt='比较两数大小', expected='>', transcription='<',
               is_blank=0, verdict=verdict, error_tag='', reviewed=1)
    return {**row, **changes}


def evidence(row, labels=MATH):
    return {**target_atom(*labels, row), **{k: row[k] for k in
            ('student_id', 'assignment_id', 'batch_id', 'question_id', 'date')}}


def only_target(rows):
    target, = personal_profile(rows, [evidence(r) for r in rows])['targets']
    return target


class LearningProfileTests(unittest.TestCase):
    def test_完整标注的稳定键不依赖题号和作答(self):
        row = record()
        atom = target_atom(*MATH, row)
        other = target_atom(' 数学', '数与运算 ', '分数比较', record(2, 3, 'partial'))
        self.assertEqual(atom['atom_type'], 'learning_target')
        self.assertEqual(atom['atom_key'], other['atom_key'])
        self.assertEqual((atom['is_correct'], other['is_correct']), (0, .5))
        labels = [('数学', '数|量', '单位'), ('数学', '数', '量|单位'), ('物理', '数|量', '单位'),
                  ('数学', '数|量', '面积'), ('数学', '量', '单位')]
        self.assertEqual(len({target_atom(*t, row)['atom_key'] for t in labels}), len(labels))
        for invalid in [('', '运算', '约分'), ('数学', '未标注', '约分'), ('数学', '运算', ' '),
                        ('数学', '运算', '第 4 题（填空题）'), ('数学', '运算', '第十二题')]:
            with self.assertRaises(ValueError):
                target_atom(*invalid, row)
        self.assertEqual(target_atom('数学', '解决问题', '第一类应用题', row)['sub_skill'], '第一类应用题')
        with self.assertRaises(ValueError):
            target_atom(*MATH, record(verdict='needs_review'))

    def test_归档重开重批与清空批次(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'synthetic.sqlite3'
            repo = ClassRegister(path)
            cid = repo.save_name('模拟班')
            repo.replace_students(repo.list()[0], [dict(id='s', name='示例', number='1')])
            assignment = dict(class_id=cid, assignment_id='a1', project_id='p', name='模拟练习',
                              date='2026-01-01', total_questions=1, source_summary='sample')
            labels = ('数学', '计算与推理', '比较“分数”与小数 | 单位:米')
            for verdict, rate in [('partial', 50), ('correct', 100)]:
                row = record(verdict=verdict)
                row['atom_evidence'] = [target_atom(*labels, row)]
                repo.archive_batch(assignment, 'b', [row])
                repo = ClassRegister(path)
                records, atoms = repo.learning_records(cid, 's'), repo.atom_records(cid, 's')
                self.assertEqual(len(atoms), 1)
                self.assertEqual(atoms[0]['is_correct'], rate / 100)
                target, = personal_profile(records, atoms)['targets']
                self.assertEqual(tuple(target[k] for k in ('subject', 'domain', 'skill')), labels)
                self.assertEqual((target['key'], target['tried'], target['rate']), (atoms[0]['atom_key'], 1, rate))
            repo.archive_batch(assignment, 'b', [])
            profile = personal_profile(repo.learning_records(cid, 's'), repo.atom_records(cid, 's'))
            self.assertEqual(profile, dict(total=0, covered=0, unmapped=0, blank=0, targets=[]))

    def test_同题多点去重且不串批次作业或题号(self):
        first, second, third = record(), record(2), record(2, 2)
        rows = [first, first.copy(), second, third]
        atom = evidence(first)
        atoms = [atom, atom.copy(), evidence(first, ('数学', '推理', '数形结合')),
                 dict(evidence(second), batch_id='旧批次'), dict(evidence(second), date='2025-12-31'),
                 dict(evidence(third), question_id=''), dict(evidence(third), assignment_id='a3')]
        before = deepcopy((rows, atoms))
        profile = personal_profile(iter(rows), iter(atoms))
        self.assertEqual((profile['total'], profile['covered'], profile['unmapped']), (3, 1, 2))
        self.assertEqual([t['tried'] for t in profile['targets']], [1, 1])
        self.assertEqual(profile, personal_profile(reversed(rows), reversed(atoms)))
        self.assertEqual((rows, atoms), before)

    def test_拒绝混入其他学生班级和同题冲突(self):
        row = record()
        atom = evidence(row)
        for rows, atoms in [
                ([row, dict(row, student_id='other')], []),
                ([row], [atom, dict(atom, student_id='other')]),
                ([row], [dict(atom, student_id='other')]),
                ([dict(row, class_id='a')], [dict(atom, class_id='b')]),
                ([row, dict(row, verdict='correct')], [atom])]:
            with self.assertRaises(ValueError):
                personal_profile(rows, atoms)

    def test_空白缺考未核与转录缺失分开(self):
        rows = [record(1, 1, 'correct'), record(1, 2, 'partial'), record(1, 3, transcription=''),
                record(2, is_blank=1), record(3, is_absent=True), record(4, reviewed=0)]
        atoms = [dict(evidence(r), is_correct=1) for r in rows]
        rows.extend([record(5, verdict='needs_review'), record(6, verdict='absent'), record(7, is_blank=1)])
        profile = personal_profile(rows, atoms)
        self.assertEqual((profile['total'], profile['covered'], profile['unmapped'], profile['blank']), (5, 4, 1, 2))
        item, = profile['targets']
        self.assertEqual(tuple(item[k] for k in ('tried','correct','partial','wrong','blank','rate')), (3,1,1,1,1,50))
        self.assertEqual((item['assignments'], item['latest'], item['status']), (2,'2026-01-02','待观察'))
        self.assertTrue(item['examples'][0]['is_blank'])
        self.assertEqual(set(item['examples'][0]), {'assignment_id','batch_id','question_id','ordinal','date',
                                                    'assignment_name','verdict','is_blank'})
        empty = only_target([record(1, is_blank=1), record(2, is_blank=1)])
        self.assertEqual((empty['tried'], empty['wrong'], empty['rate'], empty['status']), (0, 0, None, '待观察'))

    def test_跨作业重复失分和连续全对后的新证据(self):
        rows = [record(), record(1, 2, 'partial'), record(1, 3)]
        self.assertEqual(only_target(rows)['status'], '待观察')
        rows += [record(2, 1, 'partial'), record(2, 2, 'correct')]
        self.assertEqual(only_target(rows)['status'], '优先巩固')
        rows += [record(3, 1, 'correct')]
        for other in [[], [record(3, 2, is_blank=1)], [record(4, 1, 'correct'), record(4, 2)]]:
            self.assertEqual(only_target(rows+other)['status'], '优先巩固')
        interrupted = [record(4, is_blank=1), record(5, verdict='correct')]
        self.assertEqual(only_target(rows+interrupted)['status'], '优先巩固')
        rows += [record(4, 1, 'correct')]
        self.assertEqual(only_target(rows)['status'], '近期稳定')
        self.assertEqual(only_target(rows+[record(5)])['status'], '待观察')
        self.assertEqual(only_target(rows+[record(5),record(6)])['status'], '优先巩固')

    def test_同日按归档时间倒序且作业内按题序(self):
        rows = [record(1, 2, 'correct'), record(1, 1, 'correct'),
                record(2, 1, 'correct', date='2026-01-01'), record(3, date='2026-01-01')]
        stamps = {'a1':'12', 'a2':'11', 'a3':'10'}
        atoms = [dict(evidence(r), recorded_at='2026-01-01T'+stamps[r['assignment_id']]+':00:00Z') for r in rows]
        target, = personal_profile(rows, atoms)['targets']
        self.assertEqual(target['status'], '近期稳定')
        self.assertEqual([(e['assignment_id'], e['ordinal']) for e in target['examples']],
                         [('a1',1), ('a1',2), ('a2',1), ('a3',1)])

    def test_状态顺序和同名考点跨科隔离(self):
        rows = [record(), record(2), record(3), record(4, verdict='correct'), record(5, verdict='correct')]
        atoms = [evidence(row, (subject, '推理', '比较')) for row, subject in
                 zip(rows, ['数学','数学','英语','历史','历史'])]
        targets = personal_profile(rows, atoms)['targets']
        self.assertEqual([(t['subject'], t['status']) for t in targets],
                         [('数学','优先巩固'), ('英语','待观察'), ('历史','近期稳定')])

    def test_旧英语课标按明确标签归并且避开答题卡占位(self):
        rows = [record(i+1, prompt=prompt) for i, prompt in enumerate(
            ['改写句子', '改写句子', '第 2 题（A/B/C/D）', '第4题', '题号待核对（填空题）', '第 1 题（填空题）'])]
        question = dict(curriculum_tags=dict(skill_domain=ENGLISH[1], sub_skill=ENGLISH[2]))
        atoms = []
        for r in rows:
            old, = atom_evidence(question, r)
            atoms.append({**r, **old})
        atoms.append(evidence(rows[1], ENGLISH))
        profile = personal_profile(rows, atoms)
        self.assertEqual((profile['covered'], profile['unmapped']), (2,4))
        target, = profile['targets']
        self.assertEqual((target['subject'], target['skill'], target['tried']), ('英语','一般过去时',2))
        # 教师明确标注后，原答题卡占位也可以带有证据。旧英语标签不覆盖新学科。
        atoms += [evidence(rows[0]), evidence(rows[2])]
        targets = personal_profile(rows, atoms)['targets']
        self.assertEqual({t['subject']:t['tried'] for t in targets}, {'数学':2, '英语':1})

    def test_仅有错因或无效标签时不猜测(self):
        row = record(error_tag='拼写与形近疏漏', expected='bridge', question_type='单词拼写')
        atom = evidence(row)
        for atoms in ([], [dict(atom, atom_key='target:???')], [dict(atom, sub_skill='另一考点')],
                      [dict(atom, atom_key=atom['atom_key'].replace('数学', '英语'))],
                      [dict(row, skill_domain='词汇运用')], [dict(row, sub_skill='拼写')],
                      [dict(row, atom_type='word_spelling', atom_key='word:bridge', atom_label='拼写 bridge')]):
            self.assertEqual(personal_profile([row], atoms), dict(total=1, covered=0, unmapped=1, blank=0, targets=[]))

    def test_旧英语考点名仅在来源可信时补足具体考点(self):
        row = record(prompt='将句子改成过去时。')
        atom = dict(row, skill_domain='语法结构', sub_skill='', atom_type='grammar_point',
                    atom_key='grammar:past_simple_regular', atom_label='一般过去时')
        target, = personal_profile([row], [atom])['targets']
        self.assertEqual((target['subject'], target['domain'], target['skill']), ENGLISH)
        for prompt in ('', '答题卡', '答题卡占位'):
            card = dict(row, prompt=prompt, question_type='涂卡选择题')
            self.assertEqual(personal_profile([card], [atom])['covered'], 0)
        for key in ('grammar:', 'word:past_simple_regular', 'grammar:###'):
            self.assertEqual(personal_profile([row], [dict(atom, atom_key=key)])['covered'], 0)
