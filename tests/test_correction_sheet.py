"""订正单只取本班当前一名学生在学情明细里选中的题目。"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import fitz

from core.correction_sheet import correction_pdf, recent_exercises
from core.learning import PAPER_SIZES
from server.review_print_ops import get_class_learning, export_corrections
from server.session import WorkspaceSession


def sample(i,**changes):
    return dict(dict(student_id='one',student_name='个人姓名不可写入',question_id=str(i),ordinal=i,
                     question_type='计算题',prompt=f'练习{i}求和',expected='标准答案不可写入',
                     transcription='学生作答不可写入',is_blank=False,verdict='incorrect',
                     error_tag='推测原因不可写入'),**changes)


class CorrectionSheetTests(unittest.TestCase):
    def setUp(self):
        folder=self.enterContext(TemporaryDirectory())
        self.school=WorkspaceSession(folder)
        self.output=Path(folder)/'模拟订正.pdf'
        self.repo=self.school.class_register
        self.cid=self.repo.save_name('甲班')
        self.repo.replace_students(self.repo.list()[0],[dict(id='one',name='单人甲'),dict(id='two',name='单人乙')])
        self.assignment=dict(class_id=self.cid,assignment_id='a1',name='春季练习',
                             project_id='p1',total_questions=4,date='2025-02-28',source_summary='demo')
        self.items=[sample(1),sample(2,verdict='partial'),sample(3,verdict='correct'),
                    sample(4,is_blank=True,transcription=''),sample(1,student_id='two',prompt='同学题干不可写入')]
        self.repo.archive_batch(self.assignment,'b1',self.items)
        self.keys=[r['correction_key'] for r in get_class_learning(self.school,self.cid,'one')['wrong_items']]

    def export(self,**kw):
        p=dict(class_id=self.cid,student_id='one',keys=self.keys,paper='16K',path=str(self.output))
        return export_corrections(self.school,**{**p,**kw})

    def test_filtered_snapshot_with_only_chosen_tasks_in_chosen_order(self):
        self.assertTrue(all('correction_key' not in r for r in
                            get_class_learning(self.school,self.cid)['wrong_items']))
        self.assertEqual(len(self.keys),3)
        before=self.repo.learning_records(self.cid)
        result=self.export(keys=[self.keys[2],self.keys[1]])
        self.assertEqual((result['count'],result['pages']),(2,1))
        self.assertEqual(self.repo.learning_records(self.cid),before)
        with fitz.open(self.output) as pdf:
            text=pdf[0].get_text().replace(' ','')
            self.assertNotIn('不可写入',text)
            self.assertNotIn('题序1',text)
            self.assertNotIn('题序3',text)
            self.assertLess(text.index('题序4'),text.index('题序2'))
            for s in ['半对','未答','订正','理由','春季练习']:
                self.assertIn(s,text)
            self.assertAlmostEqual(pdf[0].rect.width*25.4/72,195,places=3)

    def test_no_cross_class_student_or_duplicate_export(self):
        other=self.repo.save_name('乙班')
        self.repo.replace_students(next(c for c in self.repo.list() if c['id']==other),
                                   [dict(id='one',name='其他学生')])
        for bad in (dict(keys=[]),dict(keys=['missing']),dict(keys=self.keys*2),dict(student_id=''),
                    dict(student_id='two'),dict(class_id=other),dict(paper='other'),
                    dict(path=str(self.output.with_suffix('.db'))),dict(path='relative.pdf')):
            with self.subTest(bad=bad),self.assertRaises(ValueError):self.export(**bad)
        self.assertFalse(self.output.exists())
        self.repo.archive(self.cid,True)
        with self.assertRaises(ValueError):self.export()

    def test_stale_regrade_does_not_overwrite_previous_output(self):
        self.output.write_bytes(b'keep')
        self.repo.archive_batch(self.assignment,'b1',[dict(self.items[0],verdict='correct'),*self.items[1:]])
        with self.assertRaisesRegex(ValueError,'变化'):self.export()
        updated=deepcopy(self.items)
        updated[0]['prompt']='已修改'
        self.repo.archive_batch(self.assignment,'b1',updated)
        with self.assertRaisesRegex(ValueError,'变化'):self.export()
        self.assertEqual(self.output.read_bytes(),b'keep')

    def test_balanced_pagination_long_and_missing_prompts(self):
        for paper,(w,h) in PAPER_SIZES.items():
            entries=[dict(sample(i+1),date='2025-01-30',assignment_name='教学练习'*45,
                          question_type='题型'*35,prompt=('测量长度 15 cm 结合题图分析。'*120 if i else '')) for i in range(9)]
            content,pages=correction_pdf(entries,paper)
            self.assertEqual(pages,3)
            with fitz.open(stream=content,filetype='pdf') as doc:
                for page in doc:
                    self.assertAlmostEqual(page.rect.height*25.4/72,h,places=3)
                    self.assertAlmostEqual(page.rect.width*25.4/72,w,places=3)
                    self.assertEqual(page.get_text().count('答错'),3)
                    for block in page.get_text('blocks'):
                        self.assertGreaterEqual(block[0],25)
                        self.assertLessEqual(block[2],page.rect.width-25)
                        self.assertLess(block[3],page.rect.height-15)
                self.assertIn('对照原卷完成',doc[0].get_text())

    def test_unreviewed_or_correct_rows_excluded_before_recent_limit(self):
        rows=[dict(sample(i),date='2025-01-01',reviewed=True) for i in range(130)]
        rows.extend([dict(sample(1000),date='2026-01-01',reviewed=False),
                     dict(sample(1001),date='2026-01-01',reviewed=True,verdict='correct'),
                     dict(sample(1002),date='2026-01-01',reviewed=True,verdict='partial')])
        result=recent_exercises(rows)
        self.assertEqual(len(result),120)
        self.assertEqual(result[0]['question_id'],'1002')
