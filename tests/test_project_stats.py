import csv
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import fitz
import cv2
import numpy as np

from core.geometry import encode
from core.project_stats import band,project_statistics,save_stat_group,write_project_csv
from core.stat_sheet import RATE_COLOR,ReportOptions,base_image,report_pdf,rgb


def sample():
    questions=[dict(id='A',label='1',page=1,confirmed=True,answer='苹果 Apple',write_box=[.28,.28,.49,.32]),
               dict(id='B',label='2',page=1,confirmed=True,answer='Orange',write_box=[.28,.54,.49,.58])]
    submissions=[dict(batch_id='first'),dict(batch_id='second'),dict(batch_id='second'),
                 dict(batch_id='third',excluded=True),dict(batch_id='second')]
    def run(index,va,vb,**kw):
        data=[dict(id=q,verdict=v,reviewed=True,page=1) for q,v in [('A',va),('B',vb)]]
        return dict(submission=index,revision=4,results=data,**kw)
    old=run(0,'incorrect','incorrect')
    complete0=run(0,'correct','correct')
    complete1=run(1,'incorrect','correct')
    complete1['results'][0]['is_blank']=True
    partial=run(2,'correct','correct');partial['results'][1]['geometry_review']=True
    testing=run(0,'incorrect','incorrect',comparison_only=True)
    stale=run(4,'correct','correct');stale['revision']=3
    return dict(questions=questions,submissions=submissions,revision=4,
                runs=[old,complete0,complete1,testing,partial,run(3,'correct','correct'),stale])


class ProjectStatisticsTests(unittest.TestCase):
    def test_named_batches_use_their_own_denominators(self):
        p=sample();groups={}
        key=save_stat_group(groups,'  六年级 2 班 ',['second','second'])
        filtered=project_statistics(p,groups[key],key)
        self.assertEqual((filtered['name'],filtered['papers'],filtered['batches'],filtered['complete']),
                         ('六年级 2 班',3,1,1))
        self.assertEqual((filtered['items'][0]['rate'],filtered['items'][1]['rate']),(.5,1.))
        self.assertEqual(project_statistics(p,[])['papers'],0)

    def test_pool_batches_latest_reviewed_only_and_keep_correct_denominators(self):
        stats=project_statistics(sample());a,b=stats['items']
        self.assertEqual((stats['papers'],stats['batches'],stats['complete'],stats['pending']),(4,2,2,2))
        self.assertEqual((a['correct'],a['wrong'],a['pending'],b['correct'],b['wrong'],b['pending']),(2,1,1,2,0,2))
        self.assertAlmostEqual(a['rate'],2/3);self.assertEqual(b['rate'],1)
        self.assertEqual(stats['average'],1.5);self.assertEqual(stats['mean_rate'],.75)
        self.assertEqual(sum(n for _,n in stats['bands']),2)
        self.assertEqual(dict(stats['bands'])[100],1)
        self.assertEqual(dict(stats['bands'])[50],1)
        self.assertEqual(band(999,1000),90)
        self.assertEqual(band(8,9),80)

    def test_csv_includes_answers_pending_and_full_distribution_without_formula(self):
        p=sample();p['questions'][0]['answer']='=HYPERLINK("https://invalid.invalid")'
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/'stats.csv';write_project_csv(path,project_statistics(p))
            with path.open(encoding='utf-8-sig',newline='') as f:rows=list(csv.reader(f))
        self.assertEqual(rows[1][3],"'"+p['questions'][0]['answer'])
        self.assertEqual(rows[1][-2:],['1','66.7%'])
        self.assertIn(['100%','1'],rows)
        self.assertIn(['平均正确率','75.0%'],rows)


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.stats=project_statistics(sample())
        self.template=encode(np.full((760,550,3),255,np.uint8))

    def test_multiple_classes_left_and_all_right_use_original_paper(self):
        p=sample()
        left=[project_statistics(p,['first'],'A班'),project_statistics(p,['second'],'B班')]
        data,detail=report_pdf([self.template],left[1],(195,270),ReportOptions(),
                               summaries={'left':left,'right':[self.stats]})
        self.assertEqual(detail['pages'],1)
        with fitz.open(stream=data,filetype='pdf') as doc:
            page=doc[0]
            self.assertLess(page.search_for('A班汇总')[0].x0,page.rect.width/2)
            self.assertGreater(page.search_for('B班汇总')[0].y0,page.search_for('A班汇总')[0].y0)
            self.assertGreater(page.search_for('全卷汇总')[0].x0,page.rect.width/2)
            self.assertIn('逐题正确率：B班',page.get_text())
            self.assertIn('50.0%',page.get_text())
            self.assertEqual(page.get_image_rects(page.get_images()[0][0]),[page.rect])

    def test_chinese_report_exports_without_fonttools_installed(self):
        with patch.dict(sys.modules,{'fontTools':None,'fontTools.subset':None}):
            data,_=report_pdf([self.template],self.stats,(195,270),ReportOptions())
        with fitz.open(stream=data,filetype='pdf') as doc:
            self.assertIn('苹果 Apple',doc[0].get_text())
            spans=[s for b in doc[0].get_text('dict',flags=fitz.TEXTFLAGS_TEXT)['blocks']
                   for l in b.get('lines',[]) for s in l['spans']]
            self.assertTrue(any(s['text']=='66.7%*' and s['color']==int(RATE_COLOR[1:],16) for s in spans))

    def test_checkbox_choices_and_custom_colors_are_in_pdf(self):
        for paper,options,present,absent in (
            ((195,270),ReportOptions(answers=True,rates=False,summary=False,answer_color='#a12425'),
             [('苹果 Apple','#a12425')],['66.7%','平均正确率']),
            ((210,297),ReportOptions(answers=False,rates=True,summary=False,rate_color='#3a1b91'),
             [('66.7%*','#3a1b91')],['苹果 Apple','平均正确率']),
            ((195,270),ReportOptions(answers=False,rates=False,summary=True,corner='left'),
             [('平均正确率 75.0%','#1f2b3b')],['苹果 Apple','66.7%'])):
            with self.subTest(options=options):
                data,detail=report_pdf([self.template],self.stats,paper,options)
                self.assertEqual(detail['pages'],1)
                with fitz.open(stream=data,filetype='pdf') as doc:
                    pg=doc[0];text=pg.get_text()
                    for label in absent:self.assertNotIn(label,text)
                    for label,color in present:
                        self.assertIn(label,text)
                        if not options.summary:
                            colors={s['color'] for block in pg.get_text('dict',flags=fitz.TEXTFLAGS_TEXT)['blocks']
                                    for line in block.get('lines',[]) for s in line['spans'] if label in s['text']}
                            self.assertIn(int(color[1:],16),colors)
                    self.assertAlmostEqual(pg.rect.width*25.4/72,paper[0],places=3)
                    self.assertTrue(pg.get_images())

    def test_corner_summary_moves_past_header_without_scaling_the_paper(self):
        for corner in ('left','right'):
            pixels=np.full((760,550,3),255,np.uint8)
            cv2.line(pixels,(30,54),(520,54),(0,0,0),2)
            cv2.line(pixels,(30,139),(520,139),(0,0,0),2)
            opts=ReportOptions(answers=False,rates=False,summary=True,corner=corner)
            data,detail=report_pdf([encode(pixels)],self.stats,(195,270),opts)
            self.assertEqual(detail['pages'],1)
            with fitz.open(stream=data,filetype='pdf') as doc:
                page=doc[0]
                title=page.search_for('全卷汇总')[0]
                self.assertEqual(title.x0>page.rect.width/2,corner=='right')
                self.assertGreater(title.y0,55)
                self.assertLess(title.y0,75)
                self.assertEqual(page.get_image_rects(page.get_images()[0][0]),[page.rect])

    def test_original_size_and_corner_text_are_independent_of_summary_toggle(self):
        pixels=np.full((760,550,3),255,np.uint8)
        cv2.rectangle(pixels,(285,12),(525,104),(0,0,0),-1)
        blank={**encode(pixels),'pdf_mm':[190,262]}
        for enabled in (False,True):
            options=ReportOptions(answers=False,rates=True,summary=enabled,summary_color='#7C2759')
            data,detail=report_pdf([blank],self.stats,(210,297),options)
            self.assertEqual(detail['paper'],(190,262))
            with fitz.open(stream=data,filetype='pdf') as doc:
                p=doc[0];xref=p.get_images()[0][0]
                self.assertEqual(p.get_image_rects(xref),[p.rect])
                self.assertAlmostEqual(p.rect.width*25.4/72,190,places=3)
                self.assertEqual(p.get_drawings(),[])
                spans=[span for block in p.get_text('dict',flags=fitz.TEXTFLAGS_TEXT)['blocks']
                       for line in block['lines'] for span in line['spans']]
                self.assertEqual(any('全卷汇总' in s['text'] and s['color']==0x7C2759 for s in spans),enabled)

    def test_short_answer_stays_in_slot_open_answer_wraps_below_rule(self):
        pixels=np.full((760,550,3),255,np.uint8)
        cv2.line(pixels,(154,241),(269,240),(0,0,0),1)
        cv2.line(pixels,(154,437),(269,436),(0,0,0),1)
        p=sample()
        p['questions'][1]['answer']='Long answers may need a second line.'
        stats=project_statistics(p)
        data,detail=report_pdf([encode(pixels)],stats,(195,270),ReportOptions(rates=False,summary=False))
        self.assertEqual(detail['appendix'],0)
        with fitz.open(stream=data,filetype='pdf') as doc:
            page=doc[0]
            spans=[s for b in page.get_text('dict',flags=fitz.TEXTFLAGS_TEXT)['blocks']
                   for line in b['lines'] for s in line['spans'] if s['color']==0x17458C]
            short,*long=spans
            self.assertEqual(short['text'],'苹果 Apple')
            self.assertLess(short['bbox'][2],page.rect.width*.49)
            self.assertEqual(' '.join(s['text'] for s in long),p['questions'][1]['answer'])
            first,second=long
            self.assertLess(first['origin'][1],page.rect.height*436/760)
            self.assertGreater(second['origin'][1],page.rect.height*437/760)
            for s in long:self.assertLess(s['bbox'][2],page.rect.width*.49)

    def test_dense_template_keeps_answers_on_original_page(self):
        template=encode(np.zeros((760,550,3),np.uint8))
        opts=ReportOptions(corner='right')
        data,detail=report_pdf([template],self.stats,(195,270),opts)
        self.assertEqual(detail['appendix'],0)
        with fitz.open(stream=data,filetype='pdf') as doc:
            self.assertIn('全卷汇总',doc[0].get_text())
            self.assertEqual(len(doc),1)
            self.assertTrue(doc[0].get_images())
            self.assertIn('Orange',doc[0].get_text())
            self.assertIn('66.7%',doc[0].get_text())
        with self.assertRaisesRegex(ValueError,'教师填答卷'):
            base_image({**self.template,'report_teacher_sheet':True})
        with self.assertRaisesRegex(ValueError,'至少'):
            ReportOptions(False,False,False)
