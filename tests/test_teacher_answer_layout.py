import copy
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from app import App
from core.auto_layout import auto_layout
from core.geometry import decode, encode
from core.teacher_layout import (SOURCE, black_ink, colour_ink, handwritten_boxes,
                                 prepare_page, synthesize_virtual_blank,
                                 validate_template_layout_before_batch)
from core.workflow import Workflow


def fixture():
    im=np.full((1120,1000,3),255,np.uint8)
    rows=[]
    questions=[]
    red=(193,20,35)

    def row(qid,number,prompt,answer,x,y,print_width,ink_x,colon=False,choice=False):
        label=f'{number}.'
        printed=f'{number}. {prompt.split("_")[0].strip()}' if not colon else prompt
        if choice:printed='() '+printed
        rows.append(dict(text=printed,score=.99,box=[x/1000,(y-19)/1120,(x+print_width)/1000,(y+3)/1120]))
        questions.append(dict(id=qid,label=label if not colon else 'Task 2',page=1,prompt=prompt,
                              answer=answer,type='选择题' if choice else '简答',confirmed=True,
                              write_box=[.51,.45,.65,.49],number_bbox=[x/1000,(y-19)/1120,(x+20)/1000,(y+3)/1120]))
        if choice:
            cv2.line(im,(ink_x-12,y-19),(ink_x-12,y+3),(0,0,0),2)
            cv2.line(im,(ink_x+35,y-19),(ink_x+35,y+3),(0,0,0),2)
        else:
            line_y=y+26 if colon else y+2
            cv2.line(im,(ink_x-9,line_y),(ink_x+(180 if colon else 100),line_y),(0,0,0),2)
        cv2.putText(im,answer,(ink_x,y+23 if colon else y-2),cv2.FONT_HERSHEY_SIMPLEX,.66,red,2,cv2.LINE_8)

    row('q1-4',4,'lever ______','AB',130,280,80,223)
    row('q1-5',5,'ramp ______','CD',550,280,86,646)
    row('q1-6',6,'seesaw ______','seesaw',550,305,95,650)
    # A bare word inside the word bank is never a printed question anchor.
    rows.append(dict(text='lever',score=1,box=[.51,.45,.65,.48]))
    row('q2-1',1,'The most ______ inventions','basic',130,552,146,290)
    row('q3-1',1,'What are simple machines?','C',162,721,308,177,choice=True)
    row('q3-4',4,'Which tool do you use most often?','A wheel',161,845,330,177,colon=True)
    return im,rows,questions


def layout(im,rows,questions):
    pages=[encode(im)]
    with patch('core.auto_layout.ocr_rows',return_value=rows):
        out,report=auto_layout(questions,pages,teacher_answer_source=True)
    return out,pages,report


class TeacherAnswerLayoutTests(unittest.TestCase):
    def test_red_teacher_fields_own_full_slot_without_crossing_column_or_word_bank(self):
        im,rows,questions=fixture()
        boxes=handwritten_boxes(colour_ink(im))
        self.assertEqual(len([b for b in boxes if b[0]>.6 and b[1]<.32]),2)
        out,pages,report=layout(im,rows,questions)
        self.assertEqual(report,[dict(page=1,local=len(out),total=len(out))])
        self.assertEqual([q['answer'] for q in questions],[q['answer'] for q in out])
        self.assertTrue(all(q['layout_source']==SOURCE for q in out))
        self.assertLess(out[0]['write_box'][2],.45)
        self.assertLess(out[0]['write_box'][3],.31)
        self.assertEqual(out[4]['choice_slot_box'],out[4]['write_box'])
        self.assertGreaterEqual(out[4]['write_box'][2]-out[4]['write_box'][0],.025)
        self.assertLess(out[4]['write_box'][0],.172)
        self.assertGreater(out[4]['write_box'][2],.20)
        self.assertEqual(pages[0]['teacher_layout'],'colour')
        self.assertFalse(colour_ink(decode(pages[0]['clean_reference'])).any())
        self.assertEqual(validate_template_layout_before_batch({'teacher_answer_source':True},pages,out),[])

    def test_dark_handwriting_composited_from_five_brightness_normalized_scans(self):
        printed=np.full((350,430,3),247,np.uint8)
        cv2.line(printed,(120,147),(350,147),(20,20,20),2)
        stack=[]
        for i,white in enumerate((225,239,247,250,255)):
            scan=np.minimum(255,printed.astype(np.float32)*(white/247)).astype(np.uint8)
            cv2.rectangle(scan,(130+i*26,117),(140+i*26,132),(10,10,10),-1)
            stack.append(scan)
        teacher=printed.copy()
        cv2.putText(teacher,'word',(150,139),cv2.FONT_HERSHEY_SIMPLEX,.8,(10,10,10),2)
        with self.assertRaises(ValueError):synthesize_virtual_blank(stack[:4])
        blank=synthesize_virtual_blank(stack)
        self.assertTrue((blank[117:133,120:310]>235).all())
        self.assertLess(blank[147,190,0],50)
        page=encode(teacher)
        clean,mask=prepare_page(page,stack)
        self.assertEqual(page['teacher_layout'],'consensus')
        self.assertEqual(len(handwritten_boxes(mask)),1)
        self.assertFalse(black_ink(teacher,decode(clean))[147].any())

    def test_gate_blocks_three_failure_types_before_request_and_allows_clean_batch(self):
        im,rows,questions=fixture()
        out,pages,_=layout(im,rows,questions)
        bad=copy.deepcopy(out)
        bad[0]['layout_source']=None
        bad[1]['write_box']=bad[1]['number_bbox'][:]
        bad[2]['write_box']=[.52,.43,.62,.46]
        bad[4]['write_box']=[.16,.63,.173,.66]
        project=dict(teacher_answer_source=True,blank=pages,questions=bad,submissions=[{'batch_id':'b'}])
        reasons=str(validate_template_layout_before_batch(project,pages,bad))
        for item in ('尚未可靠定位','覆盖题号','未找到足够教师答案墨迹','过窄'):
            self.assertIn(item,reasons)
        app=SimpleNamespace(project=project,locked=lambda:False,
             stree=SimpleNamespace(selection=lambda:['0']), events=Mock(),
             worker=lambda job,done:done(job()),start_prepared_batch=Mock(),
             show_layout_block=Mock())
        Workflow.run_batch(app)
        app.show_layout_block.assert_called_once()
        app.start_prepared_batch.assert_not_called()
        project['questions']=out
        app.show_layout_block.reset_mock()
        Workflow.run_batch(app)
        app.show_layout_block.assert_not_called()
        app.start_prepared_batch.assert_called_once_with('b',None,out,0)

    def test_stack_separates_teacher_first_page_from_student_batch(self):
        im,_,_=fixture()
        pages=[encode(im,'Teacher')]+[encode(im,'Student') for _ in range(2)]
        app=SimpleNamespace(locked=lambda:False, project={'blank':[],'submissions':[]},root=None,
             active_classes=lambda:[], local_preferences=SimpleNamespace(working_class_id=lambda:None),
             teacher_answers=Mock(),invalidate=Mock(),refresh=Mock(),checkpoint=Mock(),status=Mock())
        app.acquire=lambda done,scan:done(pages)
        App.import_teacher_stack(app,scan=True)
        self.assertEqual(app.project['blank'],pages[:1])
        self.assertEqual(len(app.project['submissions']),2)
        self.assertEqual(app.project['batches'][0]['count'],2)
        app.teacher_answers.set.assert_called_once_with(True)

    def test_existing_tf_checkpoint_does_not_trigger_unrelated_model_retry(self):
        from core.review_upgrade import pending_upgrade_rows
        result=dict(id='tf', verdict='needs_review', tf_status='pending',tf_reader_version=118)
        run=dict(registrations={'1':{}},coordinate_space='template',pipeline_version=118,results=[result])
        self.assertEqual(pending_upgrade_rows(run),[])

    def test_detects_coloured_answers_ignores_cis_scanner_fringing_but_keeps_real_pen(self):
        from core.teacher_layout import detects_coloured_answers
        # Blank 300-DPI-like black printed worksheet with 1px pale blue/red CIS scanner fringing along text edges.
        blank=np.full((1600,1200,3),255,np.uint8)
        for y in (300,500,700,900,1100):
            cv2.line(blank,(120,y),(600,y),(20,20,20),3)
            blank[y-1,120:600]=(150,152,198)  # pale bluish CIS top fringe (b - max(r,g) = 46)
            blank[y+3,120:600]=(196,154,150)  # pale reddish CIS bottom fringe (r - max(g,b) = 42)
        self.assertFalse(detects_coloured_answers([encode(blank)]))
        # Real red/blue teacher handwriting must still be detected.
        im,_,_=fixture()
        self.assertTrue(detects_coloured_answers([encode(im)]))
