"""仅使用虚构题与合成笔画，覆盖数学卷几何、判分前验算和局部转录。"""
import unittest
from copy import deepcopy
from fractions import Fraction
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from core import math_check, math_grid, math_layout, math_reading, subjects
from core.revisions import revision_state
from core.vision_layout import primary_layout


class WorkTests(unittest.TestCase):
    def test_legacy_and_custom(self):
        by_title={subjects.title(p):p for p in subjects.BUILTINS}
        for version in ('1.0','1.1','1.2'):
            pack=by_title['数学 v'+version]
            self.assertEqual(subjects.math_work_enabled(dict(subject_pack=pack)),version=='1.2')
            self.assertFalse(subjects.math_work_enabled(dict(subject_pack=pack,card_mode=True)))
            self.assertFalse(subjects.math_work_enabled(dict(subject_pack=dict(pack,rule='另定'))))
            if version!='1.0':
                qs=subjects.apply_rules(dict(subject_pack=pack),[dict(type='比较符号'),dict(type='应用题')])
                self.assertIn('尖端',subjects.reading_hint(qs))
                self.assertEqual('末行' in subjects.reading_hint(qs),version=='1.2')
                self.assertEqual(subjects.question_hint(qs[0]).count(pack['rule']),1)

    @staticmethod
    def samples(cols=1):
        qs,rows=[],[]
        for j in range(cols):
            x=.056+j*.49
            for n,y in enumerate([.12,.39,.67],1):
                label=(('左栏','右')[j] if cols==2 else '')+str(n)
                text='三角形的周长是多少' if j else '剩下的彩纸有几张'
                qs.append(dict(id='item'+label,page=1,label=label,type='应用题',prompt=text,
                               number_bbox=[x,y,x+.026,y+.018],answer='5',rubric='结果正确',
                               write_box=[x+.05,y+.04,x+.09,y+.05]))
                rows.append(dict(text=str(n)+'. '+text,box=[x,y,x+.387,y+.019]))
        return qs,rows

    def layout(self,qs,rows):
        out=deepcopy(qs)
        with patch('core.auto_layout.ocr_rows',return_value=rows):
            math_layout.refine(out,qs,[{}])
        return out

    def test_full_work_includes_lower_part_and_stops_before_heading(self):
        q,rows=self.samples()
        rows.append(dict(text='二、提高练习',box=[.07,.315,.33,.35]))
        q[0]['number_bbox']=[.05,.12,.88,.141]
        r=self.layout(q,rows)
        self.assertTrue(all(x['layout_source']=='math_problem' for x in r))
        self.assertLess(r[0]['number_bbox'][2],.12)
        self.assertLess(r[0]['write_box'][3],.315)
        self.assertGreater(r[0]['write_box'][3],.28)
        self.assertLess(r[-1]['write_box'][3],1)
        self.assertEqual([x['label'] for x in q],[x['label'] for x in r])

    def test_same_numbers_in_two_columns_and_one_missing_ocr_row(self):
        q,rows=self.samples(2)
        rows.pop(1)
        r=self.layout(q,rows)
        self.assertEqual(sum(x.get('layout_source')=='math_problem' for x in r),6)
        for left,right in zip(r[:3],r[3:]):
            self.assertLessEqual(left['write_box'][2],right['write_box'][0])
            self.assertLess(right['write_box'][0],.55)
        self.assertLessEqual(r[0]['write_box'][3],r[1]['write_box'][1])

    def test_header_drift_needs_a_unique_printed_start_in_the_same_column(self):
        q,rows=self.samples()
        for j in (1,2):
            for i in (1,3):
                q[j]['number_bbox'][i]-=.081
        r=self.layout(q,rows)
        self.assertAlmostEqual(r[1]['number_bbox'][1],.39)
        self.assertAlmostEqual(r[2]['number_bbox'][1],.67)
        self.assertGreater(r[1]['write_box'][3],.66)
        self.assertGreater(r[2]['write_box'][3],.82)
        starts=math_layout._starts(rows)
        for distractor in [
                (7,[.05,.36,.41,.38],'别的印刷题目'),
                (2,[.05,.51,.41,.54],q[1]['prompt'])]:
            self.assertIsNone(math_layout._locate(q[1],starts+[distractor]))
        self.assertIsNone(math_layout._locate(dict(q[1],prompt='无关的题干内容'),starts))
        self.assertIsNone(math_layout._locate(dict(q[1],number_bbox=[.05,.18,.08,.20]),starts))
        q[1]['layout_source']='manual'
        self.assertEqual(self.layout(q,rows)[1],q[1])

    def test_last_stroke_margin_only_reaches_top_edge_of_next_printed_line(self):
        q,rows=self.samples()
        r=self.layout(q,rows)
        end=r[0]['write_box'][3]
        self.assertLess(end,r[1]['number_bbox'][1])
        self.assertGreater(r[0]['read_region'][3],end)
        self.assertLessEqual(r[0]['read_region'][3],end+.0045)
        self.assertLess(r[0]['read_region'][3],r[1]['number_bbox'][3])
        for alt in [rows[:1]+rows[2:],rows+[dict(text='三、下一部分',box=[.06,.35,.32,.37])]]:
            res=self.layout(q,alt)
            self.assertEqual(res[0]['write_box'],res[0]['read_region'])

    def test_unrecognized_or_missing_column_is_not_invented(self):
        q,rows=self.samples(2)
        self.assertEqual(self.layout(q[:3],rows),q[:3])
        self.assertEqual(self.layout(q,[]),q)

    def test_prevent_swallowing_missing_question(self):
        q,rows=self.samples()
        q[1]['label']='3'
        q[2]['label']='4'
        rows[1]['text']='3. '+q[1]['prompt']
        rows[2]['text']='4. '+q[2]['prompt']
        self.assertEqual(self.layout(q,rows)[0],q[0])

    def test_no_damage_to_confirmed_manual_omr_and_native(self):
        for extra in [dict(layout_confirmed=True),dict(layout_source='manual'),dict(answer_slot=1),
                      dict(layout_source='native_pdf_v084'),dict(omr_boxes={'D':[.1,.1,.2,.2]}),
                      dict(type='选择题'),dict(native_binding_conflict=True),dict(type='应用题填空')]:
            qs,rows=self.samples()
            qs[1].update(extra)
            self.assertEqual(self.layout(qs,rows)[1],qs[1])

    def test_math_off_does_not_read_ocr_or_warn(self):
        q=dict(id='item',page=1,prompt='2+3',answer='12',type='计算题')
        with patch('core.vision_layout._primary_layout',return_value=([q],[],'')):
            with patch('core.auto_layout.ocr_rows',side_effect=AssertionError):
                self.assertFalse(primary_layout([q],[{}],None,None)[0][0].get('needs_context'))
                self.assertTrue(primary_layout([q],[{}],None,None,math_work=True)[0][0]['needs_context'])

    def test_negated_revision_not_an_edit(self):
        for text in ['没有作废内容。','写法清楚，无划改作废内容。','未见涂改或作废痕迹']:
            self.assertIsNone(revision_state(dict(note=text)))
        for text in ['旧式作废','无划改作废内容。另有作废旧式','插入位置不明','作废痕迹明显']:
            self.assertEqual(revision_state(dict(note=text)),'ambiguous')
        self.assertEqual(revision_state(dict(revision='cancelled',note='无划改作废内容。')),'cancelled')


class MathCheckTests(unittest.TestCase):
    def test_exact(self):
        for s,v in [('2+5×4-1',21),('9÷3÷3',1),('1/2÷[2/3×(5/2−1)]',Fraction(1,2)),
                    ('1/3+2/3=',1),('（20%＋0.1）÷1/3',Fraction(9,10)),('6×(-2+8)',36),
                    ('7÷（1-3/10）',10),('0.3 - 0.2',Fraction(1,10))]:
            self.assertEqual(math_check.evaluate(s),v,s)

    def test_unhandled_and_malformed(self):
        for s in ['3.5千米','6/2/3','1 1/3+4','20÷0','3/0+5','1+(2×3','(3+2]×','1+2=4',
                  '1+2÷','2**3','3^2+4','8+0xFF','1+1'*300,'1+%','1+a','3²+1',
                  '10000000000+1','5□2=7','3/4','解方程 2+3','1.2.3+3',None]:
            self.assertIsNone(math_check.evaluate(s),s)

    def test_keep_author_answer_and_require_check(self):
        q=dict(prompt='2÷(1/2+3/4)',answer='1又3/4',type='计算题',context_note='另见示意图')
        self.assertEqual(math_check.flag_discrepancies([q]),1)
        self.assertTrue(q['needs_context'])
        self.assertEqual(q['answer'],'1又3/4')
        self.assertIn('8/5',q['context_note'])
        self.assertIn('另见示意图',q['context_note'])
        self.assertEqual(math_check.flag_discrepancies([q]),0)

    def test_no_flag_for_equivalence_protected_or_nonarithmetic(self):
        q=dict(type='简便计算',prompt='4×0.4',answer='1.6（或8/5、1又3/5）')
        for changes in [{},{'answer':'160%'},{'answer':'1.60元'},{'answer':'2','rubric':'保留整数'},
                        {'answer':'2','confirmed':True},{'type':'选择题','answer':'2'},
                        {'answer':'2','layout_source':'manual'},{'answer':'2','needs_context':True},
                        {'answer':'2','answer_slot':1}]:
            self.assertEqual(math_check.flag_discrepancies([dict(q,**changes)]),0)


class GridTests(unittest.TestCase):
    def page(self):
        rows=[(30,40,200,60,'一、计算')]
        for i,s in enumerate('①②③④'):
            x,y=80+i%2*380,180+260*(i//2)
            rows.append((x,y,x+22,y+21,s))
        return SimpleNamespace(rotation=0,rect=SimpleNamespace(width=800,height=1100),words=rows,
                               get_text=lambda _: rows)

    def test_grid(self):
        fields=[{'slot_kinds':['vector_line']}]
        grid=math_grid.extract_grid(self.page(),fields)
        p=dict(native_math_grid=grid,native_fields=fields)
        self.assertFalse(math_grid.native_pages([p])[0]['native_fields'])
        self.assertEqual(p['native_fields'],fields)
        qs=[dict(id=i,label='二、'+n,page=1,type='分数运算') for i,n in enumerate('③①②④')]
        self.assertEqual(math_layout.refine(qs,deepcopy(qs),[p]),4)
        self.assertEqual(qs[0]['number_bbox'],grid['3'][0])
        self.assertLessEqual(qs[1]['write_box'][2],qs[2]['write_box'][0])
        self.assertLessEqual(qs[1]['write_box'][3],qs[0]['write_box'][1])
        self.assertTrue(all(q['layout_source']=='math_expression' for q in qs))

    def test_grid_rejects_conflicts(self):
        p=self.page()
        self.assertIsNone(math_grid.extract_grid(p,[{'slot_kinds':['parentheses']}]))
        grid=math_grid.extract_grid(p,[])
        for seq in ['①②③','①②③③','①②③⑤']:
            qs=[dict(id=i,label=n,page=1,type='计算题') for i,n in enumerate(seq)]
            self.assertEqual(math_grid.apply_grid(qs,{},grid),0)
        p.words.append((10,670,25,705,'其他文字'))
        self.assertIsNone(math_grid.extract_grid(p,[]))
        p=self.page()
        p.rotation=90
        self.assertIsNone(math_grid.extract_grid(p,[]))


class ReadingTests(unittest.TestCase):
    def test_only_zoom_clear_isolated_last_line(self):
        im=np.full((230,720,3),255,np.uint8)
        im[10:35,20:650]=0
        im[57:116,78:290]=0
        im[155:192,90:188]=0
        original=im.copy()
        crop=math_reading.last_line(im)
        self.assertIsNotNone(crop)
        self.assertTrue(np.array_equal(im,original))
        self.assertIsNone(math_reading.last_line(im[:192]))
        self.assertIsNone(math_reading.last_line(np.zeros_like(im)))
        images,prompt=math_reading.append_details([{}],{'x':crop},['x'])
        self.assertEqual(len(images),2)
        self.assertIn('last_line',prompt)
        self.assertEqual(math_reading.append_details([{}]*8,{'x':crop},['x']),([{}]*8,''))
        self.assertEqual(math_reading.append_details([{}],{'x':crop},['z']),([{}],''))

    def test_disagreement_preserves_evidence_and_escalates(self):
        row=dict(last_line='=72（棵）',transcription='12×5\n=60(棵)',uncertain=False)
        math_reading.compare_detail(row)
        self.assertTrue(row['uncertain'])
        self.assertEqual(row['transcription'],'12×5\n=60(棵)')
        row=dict(last_line='=72（棵）',transcription='=72(棵)',uncertain=False)
        math_reading.compare_detail(row)
        self.assertFalse(row['uncertain'])
