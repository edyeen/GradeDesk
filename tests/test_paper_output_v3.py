import unittest
from unittest.mock import patch
import fitz
from core.print_reframe import batch_frame,projection_for,project_point
from core.print_calibration import saved_calibration
from core.stat_sheet import Canvas,fill_card_answer


class PaperOutput(unittest.TestCase):
    def test_card(self):
        with fitz.open() as doc:
            page=doc.new_page(width=200,height=200)
            canvas=Canvas(page,None,frame=page.rect)
            q=dict(omr_boxes=[[.1,.2,.2,.3],[.2,.2,.3,.3]])
            self.assertTrue(fill_card_answer(canvas,q,'B',(1,0,0)))
            self.assertFalse(fill_card_answer(canvas,q,'C',(1,0,0)))
            self.assertFalse(fill_card_answer(canvas,{},'B',(1,0,0)))
            drawings=page.get_drawings()
            self.assertEqual(len(drawings),1)
            self.assertIn(fitz.Point(50,50),drawings[0]['rect'])

    def test_six(self):
        shifts=[1,0,1,2,.002,0]
        settings=dict(print_geometry={'1':dict(printer='',paper=[210,297],shifts=shifts)})
        self.assertEqual(saved_calibration(settings,1,[210,297]),shifts)

    @patch('core.print_reframe.page_key',return_value='abc')
    def test_scale(self,_):
        reg=dict(accepted=True,alignment_checked=True,template_size=[100,100],
                 scan_size=[100,100],matrix=[[.88,0,6],[0,.88,2]])
        run=dict(revision=1,submission=0,coordinate_space='template',registrations={'1':reg})
        p=dict(revision=1,submissions=[dict(batch_id='b')],blank=[{}],runs=[run])
        m=projection_for(batch_frame(p,'b',1,[210,297]))
        self.assertAlmostEqual(project_point(.5,.9,m)[1],.812)
        reg['accepted']=False
        with self.assertRaises(ValueError):
            batch_frame(p,'b',1,[210,297])


    @patch('core.print_reframe.page_key',return_value='abc')
    def test_student_scan_frame(self,_):
        from core.print_geometry import check_print_frame
        t=dict(answer_mode='student',pdf_mm=[193.87,272.1])
        reg=dict(accepted=True,alignment_checked=True,mode='clean_affine',
                 source_size=[2290,3214],target_size=[2294,3231],matrix=[[1,0,0],[0,1,0]])
        r=dict(revision=1,submission=0,coordinate_space='template',registrations={'1':reg})
        p=dict(revision=1,submissions=[dict(batch_id='b')],blank=[t],runs=[r])
        self.assertEqual(batch_frame(p,'b',1,[195,270])['samples'],1)
        check_print_frame(r,t,1,[195,270])
        for change in (dict(accepted=False),dict(target_size=[2000,3200]),dict(mode='ai_local'),
                       dict(matrix=[[.9,0,114],[0,.9,161]])):
            with self.assertRaises(ValueError):
                check_print_frame(dict(r,registrations={'1':dict(reg,**change)}),t,1,[195,270])
        with self.assertRaises(ValueError):
            check_print_frame(r,t,1,[210,297])

    def test_sync_marks_keeps_results(self):
        from server.session import WorkspaceSession
        from server.workflow_ops import update_question
        sess=WorkspaceSession()
        q=dict(id='Q',page=1,write_box=[.1,.2,.5,.4])
        rows=[dict(id='Q',page=1,verdict=v,reviewed=True,transcription='A') for v in ('correct','incorrect')]
        sess.project=dict(questions=[q],revision=1,submissions=[dict(batch_id=b) for b in ('a','b')],
                          runs=[dict(revision=1,submission=i,coordinate_space='template',results=[x])
                                for i,x in enumerate(rows)])
        box=[.1,.2,.25,.4]
        with (patch('server.workflow_ops._checkpoint'),patch('server.workflow_ops.get_questions_state'),
              patch.object(sess,'state_summary')):
            update_question(sess,'Q',dict(write_box=box,sync_marks_only=True))
            for row in rows:
                self.assertTrue(row['reviewed'])
                self.assertEqual(row['transcription'],'A')
                self.assertFalse(row.get('region_stale'))
                self.assertEqual(row['mark_box'][2:],box[2:])
            self.assertEqual(rows[1]['mark_box'],box)
            manual=[.3,.3,.4,.4]
            rows[0].update(teacher_verdict=True,teacher_transcription=True,manual_mark=True,
                           mark_box=manual,verdict_region_version=1,transcription_region_version=1)
            update_question(sess,'Q',dict(write_box=[.1,.2,.3,.4],sync_marks_only=True))
            self.assertEqual(rows[0]['mark_box'],manual)
            self.assertTrue(rows[0]['manual_mark'])
            for key in ('mark_region_version','verdict_region_version','transcription_region_version'):
                self.assertEqual(rows[0][key],2)
            from core.batching import corner_marks
            corner_marks(sess.project,sess.project['runs'][0])
            self.assertEqual(rows[0]['mark_box'],manual)
            rows[1]['region_version']=1
            with self.assertRaises(ValueError):
                update_question(sess,'Q',dict(write_box=box,sync_marks_only=True))
            self.assertEqual(rows[0]['region_version'],2)
            self.assertEqual(q['region_version'],2)
            with self.assertRaises(ValueError):
                update_question(sess,'Q',dict(write_box=box,sync_marks_only=True,answer='B'))
            update_question(sess,'Q',dict(write_box=[.1,.2,.6,.4]))
            self.assertTrue(all(x['region_stale'] for x in rows))
            with self.assertRaises(ValueError):
                update_question(sess,'Q',dict(write_box=box,sync_marks_only=True))

    def test_sync_marks_move_preserves_reading_geometry(self):
        from server.session import WorkspaceSession
        from server.workflow_ops import update_question
        sess=WorkspaceSession()
        q=dict(id='Q',page=1,answer_slot=1,write_box=[.20,.30,.28,.34],
               read_region=[.19,.29,.90,.35],choice_slot_box=[.21,.305,.27,.335],
               slot_box=[.20,.30,.28,.34],ink_row_y=.32)
        row=dict(id='Q',page=1,verdict='correct',reviewed=True,transcription='A',
                 answer_slot=1,slot_box=[.20,.30,.28,.34])
        sess.project=dict(questions=[q],revision=1,submissions=[dict(batch_id='a')],
                          runs=[dict(revision=1,submission=0,coordinate_space='template',results=[row])])
        with (patch('server.workflow_ops._checkpoint'),patch('server.workflow_ops.get_questions_state'),
              patch.object(sess,'state_summary')):
            update_question(sess,'Q',dict(write_box=[.21,.305,.29,.345],sync_marks_only=True))
        self.assertEqual(q['read_region'],[.20,.295,.91,.355])
        self.assertEqual(q['choice_slot_box'],[.22,.31,.28,.34])
        self.assertEqual(q['slot_box'],[.21,.305,.29,.345])
        self.assertAlmostEqual(q['ink_row_y'],.325)
        self.assertEqual(row['transcription'],'A')
        self.assertEqual(row['verdict'],'correct')
        self.assertEqual(row['mark_box'][2:],[.29,.345])
        self.assertEqual(row['slot_box'],[.21,.305,.29,.345])
        self.assertEqual(q['region_version'],1)
