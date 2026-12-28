"""混合答题卡整批套印和复核的一致性。只生成虚构印刷图样，不访问设备。"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import base64

import cv2
import fitz
import numpy as np

from core.batching import print_plan
from core.geometry import encode
from core.paper_view import PaperViews, original_drag, present
from core.print_output import write_face_pdf
from core.scan_alignment import prepare_submission
from server import review_print_ops as ops
from server.session import WorkspaceSession
from test_card_corner_registration import card, W, H


PAPER = [195,270]


def centre(box):
    return (np.array(box[:2])+np.array(box[2:]))/2


def sheet_data(size, offset, template, q):
    sw,sh = [round(x*W/195) for x in size]
    # Shift the template's actual print across this batch. The scan may also
    # have a different pixel pitch from a physical sheet.
    transform = np.float32([[sw/W,0,offset*sw/PAPER[0]],[0,sh/H,0]])
    img = cv2.warpAffine(card(filled=True),transform,(sw,sh),borderValue=(255,255,255))
    page = dict(encode(img),pdf_mm=list(size),native_size=[mm*72/25.4 for mm in size])
    sub = dict(batch_id='b',mapping=[1],pages=[page])
    aligned, reg = prepare_submission([template],sub,[q])[1]
    row = dict(id='q',page=1,mark_box=[.18,.28,.22,.31],manual_mark=True,
               verdict='incorrect',reviewed=True,uncertain=False,teacher_verdict=True,transcription='A')
    run = dict(revision=0,coordinate_space='template',registrations={'1':reg},
               review_pages={'1':aligned},results=[row])
    return sub, run


class PaperViewTest(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.template = dict(encode(card()),pdf_mm=PAPER,student_card_template=True)
        cls.q = dict(id='q',label='1',page=1,write_box=[.18,.28,.42,.31],confirmed=True,answer='B',
                     omr_boxes=[[.18,.28,.22,.31],[.24,.28,.28,.31]])
        cls.regular,cls.short,cls.stretched = [
            sheet_data(size,offset,cls.template,cls.q) for size,offset in
            (([194.5,269.5],1.),([193.865,270.446],0.),([204,262],1.))]

    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.s = WorkspaceSession(self.folder/'work')
        p = self.s.project
        p.update(card_mode=True,blank=[deepcopy(self.template)],revision=0,questions=[deepcopy(self.q)],
                 batches=[dict(id='b',name='synthetic',duplex=False)],submissions=[],runs=[])
        p.setdefault('settings',{})['paper'] = PAPER
        for i in range(35):
            sub,run = deepcopy(self.short if i==1 else self.stretched if i==2 else self.regular)
            p['submissions'].append(dict(sub,id=str(i),name=f'{i+1:03d}'))
            p['runs'].append(dict(run,submission=i))
        self.p = p

    def test_batch_list_uses_same_size_as_review_when_old_project_has_no_paper(self):
        from server.workflow_ops import get_batches_state
        self.s.equipment['paper'] = [279.4,215.9]
        for size in (PAPER, None):
            if not size:
                self.p['settings'].pop('paper')
            with patch('core.paper_view.PaperViews', wraps=PaperViews) as views:
                get_batches_state(self.s)
                self.assertEqual(views.call_args.args[1], ops._paper_views(self.s).paper)
                self.assertEqual(views.call_args.args[1], size or [279.4,215.9])

    def test_print_review_digital_and_proof_use_one_physical_plane(self):
        before = deepcopy(self.p)
        plan = ops._face_plan_for_batch(self.s,'b',1)
        self.assertEqual(len(plan),35)
        self.assertTrue(all(item.get('master_note') for item in plan))
        self.assertIn('194.50 × 269.50',plan[1]['master_note'])
        selected = ops._face_plan_for_batch(self.s,'b',1,numbers='2')[0]
        self.assertEqual(selected['projection'],plan[0]['projection'])
        self.assertEqual(plan[2]['projection'],plan[0]['projection'])
        self.assertEqual(self.p['runs'][1]['registrations']['1']['mode'],'corner_fiducials')
        with patch.object(ops,'print_pdf',side_effect=AssertionError('禁止调用打印机')):
            state = ops.get_print_state(self.s,'b')['faces'][0]
            self.assertTrue(state['ready'],state['reason'])
            self.assertIn('10 张',state['master_note'])
            self.assertTrue(ops.paper_setup(self.s,'match',1,None,'b')['print']['faces'][0]['ready'])
            self.assertFalse(self.p.get('batch_print_frames'))
            proof = ops.first_sheet_proof(self.s,'b',1,'2',False)
        png,kind=ops.review_page_image(self.s,1,1)
        self.assertEqual(kind,'image/png')
        img=cv2.imdecode(np.frombuffer(png,np.uint8),0)
        self.assertAlmostEqual(img.shape[1]/img.shape[0],195/270,delta=.001)
        item=ops.get_review_run(self.s,1)['items'][0]
        expected=centre(item['symbol']['box'])*PAPER
        self.assertAlmostEqual(expected[0],.2*195+1.,delta=.2)
        x,y=np.rint(expected/PAPER*img.shape[::-1]).astype(int)
        self.assertLess(img[y-2:y+2,x-2:x+2].mean(),80)
        proof_image=cv2.imdecode(np.frombuffer(base64.b64decode(proof['image']),np.uint8),1)
        ys,xs=np.where((proof_image[:,:,2]>210)&(proof_image[:,:,1]<90))
        np.testing.assert_allclose(np.array([xs.mean(),ys.mean()])/proof_image.shape[1::-1]*PAPER,expected,atol=.3)
        pdf,manifest,_=write_face_pdf([selected],1,PAPER,[0,0],self.folder)
        self.assertEqual(manifest[0]['纸张编号'],'002')
        full,all_sheets,_=write_face_pdf(plan,1,PAPER,[0,0],self.folder)
        self.assertEqual(len(all_sheets),35)
        with fitz.open(full) as doc:
            self.assertEqual(len(doc),35)
            for page in doc:
                np.testing.assert_allclose([page.rect.width*25.4/72,page.rect.height*25.4/72],PAPER,atol=.01)
                np.testing.assert_allclose(centre(list(page.get_drawings()[0]['rect']))*25.4/72,expected,atol=.05)
        digital=self.folder/'digital.pdf'
        ops.run_export_digital(self.s,batch_id='b',path=str(digital),numbers='2')
        for file in [pdf,digital]:
            with fitz.open(file) as doc:
                self.assertEqual(len(doc),1)
                page=doc[0]
                self.assertEqual(bool(page.get_images()),file==digital)
                rect=page.get_drawings()[0]['rect']
                np.testing.assert_allclose(centre(list(rect))*25.4/72,expected,atol=.05)
        self.assertEqual(self.p['runs'],before['runs'])
        self.assertEqual(self.p['submissions'],before['submissions'])

    def test_proof_shows_paper_target_but_pdf_keeps_printer_compensation(self):
        from core.print_calibration import command_point

        expected = centre(ops.get_review_run(self.s,1)['items'][0]['symbol']['box'])*PAPER
        plan = ops._face_plan_for_batch(self.s,'b',1,numbers='2')
        with patch.object(ops,'print_pdf',side_effect=AssertionError('禁止调用打印机')):
            for profile,global_xy,local_xy in (
                    ([0,3,0,3],[0,0],[0,0]),
                    ([.5,3,1,4,.008,.006],[.25,-.5],[1,-.25])):
                with self.subTest(profile=profile):
                    self.p['settings'].update(printer_offset=global_xy,batch_offsets={'b':{'1':local_xy}})
                    offset = np.add(global_xy,local_xy).tolist()
                    target = expected+offset
                    with patch.object(ops,'saved_calibration',return_value=profile):
                        proof = ops.first_sheet_proof(self.s,'b',1,'2',False)
                    with patch.object(ops,'saved_calibration',return_value=None):
                        plain = ops.first_sheet_proof(self.s,'b',1,'2',False)
                    self.assertTrue(proof['calibrated'])
                    self.assertFalse(plain['calibrated'])
                    self.assertEqual(proof['offset'],offset)
                    self.assertTrue(proof['image'] == plain['image'], '机械校准不应改变纸面叠图')
                    img = cv2.imdecode(np.frombuffer(base64.b64decode(proof['image']),np.uint8),1)
                    ys,xs = np.where((img[:,:,2]>210)&(img[:,:,1]<90))
                    actual = np.array([xs.mean(),ys.mean()])/img.shape[1::-1]*PAPER
                    np.testing.assert_allclose(actual,target,atol=.3)
                    pdf,_,_ = write_face_pdf(plan,1,PAPER,offset,self.folder,calibration=profile)
                    with fitz.open(pdf) as doc:
                        sent = centre(list(doc[0].get_drawings()[0]['rect']))*25.4/72
                        np.testing.assert_allclose(sent,command_point(*target,PAPER,profile),atol=.05)
                        self.assertLess(sent[1],target[1]-2)

    def test_inverse_drag_preserves_size_under_shear_and_perspective(self):
        matrix = [[.93,.027,.012],[-.018,.954,.024],[.003,-.005,1.]]
        original = [.18,.28,.35,.32]
        def display(box):
            return present(dict(page=1,mark_box=box), {'1':matrix})['mark_box']
        for _ in range(4):
            start = display(original)
            target = [v+d for v,d in zip(start,[.03,.04]*2)]
            moved = original_drag(original,start,target,matrix)
            np.testing.assert_allclose(centre(display(moved)),centre(target),atol=1e-7)
            np.testing.assert_allclose(np.subtract(moved[2:],moved[:2]),[.17,.04])
            original = moved
        with self.assertRaisesRegex(ValueError,'大小'):
            original_drag(original,display(original),[.3,.3,.6,.6],matrix)

    def test_drag_on_batch_master_reopens_and_outputs_same_mark(self):
        self.s.save_mark_settings(dict(placement='write_br',sizing='fixed',wrong_pct=150))
        self.assertTrue(PaperViews(self.p,PAPER).planes(self.p['runs'][1]))
        for delta in ((.1,.13),(-.03,.04)):
            item = ops.get_review_run(self.s,1)['items'][0]
            start = item['symbol']['box']
            target = [v+d for v,d in zip(start,delta*2)]
            response = ops.update_review_item(self.s,1,'q',dict(action='drag',confirm_position=True,
                review_token=item['review_token'],drag_from=start,mark_box=target))
            np.testing.assert_allclose(response['run']['items'][0]['symbol']['box'],target,atol=.00005)
        reopened = WorkspaceSession(self.s.data_dir)
        reopened.open_project(str(self.s.path))
        shown = ops.get_review_run(reopened,1)['items'][0]['symbol']['box']
        np.testing.assert_allclose(shown,target,atol=.00005)
        plan = ops._face_plan_for_batch(reopened,'b',1,numbers='2')
        pdf,_,_ = write_face_pdf(plan,1,PAPER,[0,0],self.folder)
        digital = self.folder/'drag.pdf'
        ops.run_export_digital(reopened,batch_id='b',path=str(digital),numbers='2')
        for path in (pdf,digital):
            with fitz.open(path) as doc:
                drawing = doc[0].get_drawings()[0]['rect']
                np.testing.assert_allclose(centre(list(drawing))*25.4/72,centre(target)*PAPER,atol=.05)

    def test_teacher_drag_round_trip_undo_and_stale_projection(self):
        before = deepcopy(self.p['runs'][1]['results'][0])
        shown = ops.get_review_run(self.s,1)['items'][0]
        box = [.35,.42,.38,.44]
        with patch.object(ops,'record_journal'),patch.object(ops,'_checkpoint'):
            res = ops.update_review_item(self.s,1,'q',dict(mark_box=box,confirm_position=True,
                                                   review_token=shown['review_token'],action='move'))
            np.testing.assert_allclose(res['run']['items'][0]['mark_box'],box,atol=.0001)
            ops.restore_review_item(self.s,1,'q',res['before'])
            self.assertEqual(self.p['runs'][1]['results'][0],before)
            for run in self.p['runs'][3:]:
                run['registrations']['1']['homography'][0][2] -= 2
            with self.assertRaisesRegex(ValueError,'重新查看'):
                ops.update_review_item(self.s,1,'q',dict(mark_box=box,review_token=shown['review_token']))

    def test_small_stack_uses_verified_template_and_never_bypasses_bad_scan(self):
        self.p['submissions']=self.p['submissions'][:3]
        self.p['runs']=self.p['runs'][:3]
        self.assertEqual(len(print_plan(self.p,'b',1,require_calibration=False)),3)
        self.p['submissions'][1]['pages'][0]['suspect_feed']=True
        with self.assertRaisesRegex(ValueError,'粘纸'):
            print_plan(self.p,'b',1,require_calibration=False)
        self.assertFalse(PaperViews(self.p,PAPER).planes(self.p['runs'][1]))
        from server.workflow_ops import get_batches_state
        self.assertIn('粘纸', get_batches_state(self.s)['batches'][0]['submissions'][1]['paper_warning'])
        self.assertIn('粘纸', ops.get_review_state(self.s)['runs'][1]['paper_warning'])
