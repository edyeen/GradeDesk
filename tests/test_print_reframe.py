import copy
import tempfile
import unittest
from pathlib import Path

import cv2
import fitz
import numpy as np

from core.batching import print_plan
from core.geometry import encode
from core.print_output import write_face_pdf
from core.print_reframe import (batch_sheets, fit_print_sheet, page_key, print_frames, project_point, projection_for,
                                sample_overlay, selected_sheets, update_print_frames)

PAPER=[195,270]


class PrintReframeTests(unittest.TestCase):
    def card_project(self):
        template=encode(np.full((540,390,3),255,np.uint8))
        template['pdf_mm']=[210,297]
        subs=[]
        runs=[]
        for i in range(2):
            subs.append(dict(id=str(i),name='test',batch_id='b',mapping=[1],
                             pages=[dict(pdf_mm=[194.3,274.1])]))
            reg=dict(accepted=True,alignment_checked=True,source_size=[390,540],target_size=[780,1080],
                     matrix=[[1.9,-.01,29+i*5],[.005,1.92,30]],mode='printed_feed_bands')
            rows=[dict(id='q',page=1,reviewed=True,teacher_verdict=True,manual_mark=True,
                       verdict='partial',mark_box=[.102,.778,.626,.822])]
            runs.append(dict(submission=i,revision=1,coordinate_space='template',results=rows,
                             registrations={'1':reg},review_pages={'1':template}))
        return dict(blank=[template],card_mode=True,revision=1,submissions=subs,runs=runs,
                    settings=dict(paper=PAPER))

    def test_card_reprint_uses_each_scan_and_keeps_manual_review(self):
        from core.print_reframe import match_student_sheets
        p=self.card_project()
        before=copy.deepcopy(p)
        plan=print_plan(p,'b',1,require_calibration=False)
        self.assertEqual(p,before)
        self.assertAlmostEqual(project_point(0,0,plan[0]['projection'])[0],29/780)
        self.assertAlmostEqual(project_point(0,0,plan[1]['projection'])[0],34/780)
        self.assertEqual(match_student_sheets(p,'b',1,PAPER),2)
        self.assertEqual(p['runs'],before['runs'])
        self.assertEqual(p['revision'],before['revision'])
        self.assertEqual(print_plan(p,'b',1,require_calibration=False),plan)
        with tempfile.TemporaryDirectory() as folder:
            for item in plan:item['marks']={'check_pct':150}
            path,_,_=write_face_pdf(plan,1,PAPER,[0,0],Path(folder))
            with fitz.open(path) as doc:
                self.assertEqual(len(doc),2)
                self.assertTrue(all(page.get_drawings() and not page.get_images() for page in doc))

    def test_failed_rematch_does_not_change_previous_print_settings(self):
        from core.print_reframe import match_student_sheets
        for change in [dict(accepted=False),dict(mode='ai_local'),dict(alignment_checked=False),
                       dict(matrix=[[0,0,1],[0,0,1]]),dict(homography=[[1,0,0],[0,1,0],[0,0,0]])]:
            p=self.card_project()
            match_student_sheets(p,'b',1,PAPER)
            p['runs'][1]['registrations']['1'].update(change)
            before=copy.deepcopy(p)
            with self.assertRaisesRegex(ValueError,'原纸 002'):
                match_student_sheets(p,'b',1,PAPER)
            self.assertEqual(p,before)
            with self.assertRaisesRegex(ValueError,'原纸 002'):
                print_plan(p,'b',1,require_calibration=False)
            self.assertEqual(len(print_plan(p,'b',1,require_calibration=False,sheet_numbers='1')),1)

    def test_mismatch_requires_verified_physical_paper(self):
        p=self.card_project()
        p['submissions'][0]['pages'][0]['pdf_mm']=[210,297]
        with self.assertRaisesRegex(ValueError,'输出纸型'):
            print_plan(p,'b',1,require_calibration=False)
        p['card_mode']=False
        with self.assertRaisesRegex(ValueError,'按学生原卷重新定位'):
            print_plan(p,'b',1,require_calibration=False)

    def test_student_projection_reports_scanned_and_output_sizes(self):
        from core.print_reframe import match_student_sheets
        p=self.card_project()
        p['submissions'][0]['pages'][0].update(scan_mm=[256.0,341.0],pdf_mm=[210,297])
        with self.assertRaises(ValueError) as raised:
            match_student_sheets(p,'b',1,PAPER)
        self.assertIn('实扫尺寸 256.0 × 341.0 mm / 当前输出纸型 195.0 × 270.0 mm',str(raised.exception))

    def test_card_corner_homography_and_manual_frame_precedence(self):
        p=self.card_project()
        reg=p['runs'][0]['registrations']['1']
        reg.update(mode='corner_fiducials',homography=reg.pop('matrix')+[[.00005,0,1]])
        plan=print_plan(p,'b',1,require_calibration=False)
        self.assertEqual(plan[0]['projection'],projection_for(reg))
        frame=dict(matrix=[[1,0,0],[0,1,0]],source_size=[1,1],target_size=[1,1],
                   paper_mm=PAPER,template_key=page_key(p['blank'][0]))
        update_print_frames(p,'b',1,[1],frame)
        plan=print_plan(p,'b',1,require_calibration=False)
        self.assertEqual(plan[0]['projection'],projection_for(frame))
        self.assertFalse(plan[0]['student_scan'])
        self.assertTrue(plan[1]['student_scan'])

    def test_fit_printed_sample_with_scale_translation_and_handwriting(self):
        img=np.full((1080,780,3),255,np.uint8)
        rng=np.random.default_rng(571)
        for j,y in enumerate(range(95,1020,30)):
            for x in (70,255,440,610):
                cv2.putText(img,str(int(rng.integers(1000,999999))), (x,y),
                            cv2.FONT_HERSHEY_SIMPLEX,.55,(22,22,22),1,cv2.LINE_AA)
            if j%3==0:cv2.line(img,(65,y+9),(705,y+9),(20,20,20),1)
        matrix=np.array([[.975,.005,17],[-.008,.967,21]],dtype=float)
        printed=cv2.warpAffine(img,matrix,(780,1080),borderValue=(255,255,255))
        cv2.putText(printed,'student',(295,523),cv2.FONT_HERSHEY_SCRIPT_SIMPLEX,.6,(10,10,10),2)
        template=encode(img);sample=encode(printed);sample['pdf_mm']=PAPER
        fit=fit_print_sheet(template,sample,PAPER,[])
        for x,y in ((.19,.14),(.75,.47),(.27,.87)):
            self.assertLess(np.linalg.norm(
                np.array(project_point(x,y,projection_for(fit)))*[780,1080]-matrix@[x*780,y*1080,1]),2.0)
        self.assertTrue(sample_overlay(template,sample,fit)['image'])
        with self.assertRaisesRegex(ValueError,'同一面|配准|印刷'):
            fit_print_sheet(template,encode(np.full_like(img,255)),PAPER,[])

    def test_real_pdf_marks_move_only_for_selected_paper_and_review_stays_intact(self):
        template=encode(np.full((540,390,3),255,np.uint8))
        template.update(pdf_mm=PAPER)
        rows=[dict(id='q',page=1,reviewed=True,verdict='incorrect',mark_box=[.3,.38,.34,.42],
                   transcription='typed by reviewer',check_style='圆润勾')]
        subs=[dict(id=str(i),name=f'{i:03d}',batch_id='b',mapping=[1],pages=[{}]) for i in range(1,4)]
        runs=[dict(submission=i,revision=4,coordinate_space='template',results=copy.deepcopy(rows),
                   original_results=copy.deepcopy(rows),review_pages={'1':template}) for i in range(3)]
        project=dict(blank=[template],revision=4,submissions=subs,runs=runs,settings=dict(paper=PAPER))
        snapshot=copy.deepcopy(project)
        scale=dict(matrix=[[.95,0.,5],[0.,.9,18]],source_size=[390,540],target_size=[390,540],
                   template_key=page_key(template),paper_mm=PAPER)
        numbers=selected_sheets('002-003，002',batch_sheets(project,'b',1))
        update_print_frames(project,'b',1,numbers,scale)
        self.assertEqual(numbers,[2,3])
        self.assertEqual(project['runs'],snapshot['runs'])
        self.assertEqual(project['submissions'],snapshot['submissions'])
        self.assertEqual(project['revision'],4)
        plan=print_plan(project,'b',1,reverse=True,require_calibration=False)
        with tempfile.TemporaryDirectory() as folder:
            path, order,_=write_face_pdf(plan,1,PAPER,[1,2],Path(folder))
            self.assertEqual([a['纸张编号'] for a in order],['003','002','001'])
            with fitz.open(path) as pdf:
                for page,expected in zip(pdf,((.32*.95+5/390,.4*.9+18/540),)*2+((.32,.4),)):
                    self.assertFalse(page.get_images())
                    mark=page.get_drawings()[0]['rect']; mm=25.4/72
                    self.assertAlmostEqual((mark.x0+mark.x1)/2*mm,expected[0]*195+1,places=3)
                    self.assertAlmostEqual((mark.y0+mark.y1)/2*mm,expected[1]*270+2,places=3)
        with self.assertRaisesRegex(ValueError,'已变更'):
            project['settings']['paper']=[210,297]
            project['submissions'][0]['excluded']=True
            print_plan(project,'b',1,require_calibration=False)
        update_print_frames(project,'b',1,[2],None)
        self.assertEqual(set(print_frames(project,'b',1)),{'3'})
        with self.assertRaisesRegex(ValueError,'不存在'):
            selected_sheets('001-004',batch_sheets(project,'b',1))

    def test_legacy_review_transform_is_not_applied_twice(self):
        new=dict(homography=[[1.,.1,12.],[.02,.94,19.],[.00002,.00004,1.]],
                 source_size=[390,540],target_size=[780,1080])
        old=dict(matrix=[[1.8,0.,5.],[0.,1.95,18.]],source_size=[390,540],target_size=[780,1080])
        original=(.3,.6)
        legacy=project_point(*original,projection_for(old))
        actual=project_point(*legacy,projection_for(new,old))
        expected=project_point(*original,projection_for(new))
        np.testing.assert_allclose(actual,expected,atol=1e-12)
