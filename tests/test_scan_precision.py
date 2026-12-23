import base64
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock,patch

import cv2
import fitz
import numpy as np
from PIL import Image

from core.engine import pdf_pages
from core.geometry import encode, decode, warp_registered
from core.hanvon_webscan import _read_scan, PROFILE
from core.hanvon_stack import TWAIN_DEVICE
from core.ink import _supported
from core.local_alignment import refine_print_near_answers, _field
from core.teacher_layout import repair_printed_lines
from core.workflow import Workflow


class ScanPrecision(unittest.TestCase):
    def test_only_two_opposite_confirmations_can_swap_a_sheet(self):
        from core.duplex_order import check_stack_order
        def page(seed):
            rng=np.random.default_rng(seed)
            page=np.full((960,690,3),255,np.uint8)
            for y in range(80,880,60):
                line=''.join(rng.choice(list('23456789DFGHJKLQTP'),size=30))
                cv2.putText(page,line,(55,y),0,.75,(0,0,0),2)
            return encode(page,str(seed))
        a,b,c=page(12),page(57),page(135)
        source=[a,b,a,b,b,a,b,c,b,b]
        fixed=check_stack_order(source,Mock())
        self.assertEqual([x['name'] for x in fixed],
                         ['12','57','12','57','12','57','57','135','57','57'])
        self.assertTrue(fixed[4]['duplex_swapped'])
        self.assertNotIn('duplex_swapped',source[4])

    def test_isolated_digit_needs_same_line_prompt_and_rule(self):
        from core.printed_choices import numbered_slot
        q=dict(label='3',prompt='[3] ___ They ran to the bridge.')
        rows=[dict(text='3',score=.99,box=[.1,.21,.12,.24]),
              dict(text='They ran to the bridge.',score=.94,box=[.36,.21,.77,.24])]
        boxes=[[.155,.21,.175,.235]]
        args=(boxes,None,[[.122,.237,.26]])
        self.assertEqual(numbered_slot(q,rows,*args)[0][::2],[.122,.26])
        self.assertIsNone(numbered_slot(q,rows[:1],*args))
        self.assertIsNone(numbered_slot(dict(q,label='4'),rows,*args))
        self.assertIsNone(numbered_slot(q,rows,boxes*2,None,args[-1]))

    def test_real_duplex_teacher_and_three_students(self):
        import os
        if not os.environ.get('GRADEDESK_DUPLEX_DIR') or not os.environ.get('GRADEDESK_U4_SAMPLE'):
            self.skipTest('需要原始双面试扫与 U4 题干')
        from core.duplex_order import check_stack_order
        from core.project_store import load_project
        from core.scan_alignment import prepare_submission
        from core.teacher_layout import build_layout,validate_template_layout_before_batch
        from core.ink import analyze_ink
        from core.hanvon_stack import split_stack
        p=load_project(Path(os.environ['GRADEDESK_U4_SAMPLE']))
        qs=[{k:q[k] for k in ('id','label','type','answer','group','prompt','rubric','page') if k in q}
            for q in p['questions']]
        files=sorted(Path(os.environ['GRADEDESK_DUPLEX_DIR']).glob('page-*.png'))
        stack=[dict(name=f.stem,image=base64.b64encode(f.read_bytes()).decode(),pdf_mm=[210,297]) for f in files]
        fixed=check_stack_order(stack,Mock())
        self.assertEqual([a['name'] for a in fixed],[f'page-{n:04d}' for n in (1,2,3,4,6,5,7,8)])
        teachers,rows=split_stack(fixed,True)
        qs,report=build_layout(qs,teachers,{},Mock())
        self.assertEqual([s['local'] for s in report],[9,15])
        self.assertEqual(validate_template_layout_before_batch({'teacher_answer_source':True},teachers,qs),[])
        for row in rows:
            prepared=prepare_submission(teachers,row,qs)
            for side,(pg,reg) in prepared.items():
                ref=decode(teachers[side-1]['clean_reference'])
                ev=analyze_ink(ref,decode(pg),[q for q in qs if q['page']==side],reg)
                self.assertTrue(reg['alignment_checked'])
                self.assertTrue(all(x['ink_state']=='ink' for x in ev.values()))

    def test_searchable_scan_keeps_300dpi_and_paper(self):
        im=Image.new('RGB',(600,900),'white')
        im.putpixel((15,23),(225,21,1))
        stream=io.BytesIO()
        im.save(stream,format='PNG')
        with fitz.open() as doc:
            p=doc.new_page(width=144,height=216)
            p.insert_image(p.rect,stream=stream.getvalue())
            p.insert_text((10,20),'1. word',render_mode=3)
            page=pdf_pages(doc.tobytes(),'scan')[0]
        self.assertEqual(decode(page).shape,(900,600,3))
        self.assertTrue(np.allclose(page['pdf_mm'],[50.8,76.2]))

    def test_consensus_only_repairs_broken_print(self):
        clean=np.full((240,800,3),255,np.uint8)
        clean[120:122,100:440]=25
        stack=[clean.copy() for _ in range(5)]
        for a in stack:a[90:92,200:300]=10
        clean[120:122,200:205]=255
        mask=np.zeros(clean.shape[:2],np.uint8)
        mask[85:135,200:205]=1
        fixed=repair_printed_lines(clean,mask,stack)
        self.assertTrue((fixed[120,200:205]==25).all())
        self.assertTrue((fixed[90,200:205]==255).all())
        self.assertTrue((clean[120,200:205]==255).all())

    def test_local_print_shift_accepted_with_held_out_evidence_only(self):
        rng=np.random.default_rng(23)
        sheet=np.full((1000,800,3),255,np.uint8)
        for j in range(18):
            for i in range(5):
                text=''.join(rng.choice(list('2379CMKVD'),size=9))
                cv2.putText(sheet,text,(40+i*143,70+j*50),0,.50,(20,20,20),1,cv2.LINE_AA)
        q=[dict(write_box=[.2,.42,.5,.5])]
        src=encode(sheet)
        art=np.roll(sheet,2,axis=1)
        art[465:470,203:220]=[217,23,11]
        scan=encode(art)
        reg=dict(matrix=[[1,0,0],[0,1,0]],target_size=[800,1000])
        fixed,new=refine_print_near_answers(src,scan,scan,reg,q)
        self.assertNotIn('print_offset_grid',reg)
        self.assertLess(new['local_alignment']['measured_px'],1.)
        self.assertEqual(q[0]['write_box'],[.2,.42,.5,.5])
        self.assertTrue(np.array_equal(decode(fixed),warp_registered(art,new,(800,1000),border=(255,255,255))))
        self.assertFalse(_supported(sheet,new)[490,-1])
        self.assertIs(refine_print_near_answers(src,src,src,reg,q)[1],reg)

    def test_holdout_contradiction_rejects_distortion(self):
        samples=np.array([(x/10,y/10,2 if (x+y)%3 else -2,0,(x+y)%3==0)
                          for y in range(1,10) for x in range(1,10)])
        self.assertIsNone(_field(samples,1106))


class WebScanTests(unittest.TestCase):
    def setUp(self):
        folder=TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder=Path(folder.name)
        self.data=base64.b64decode(encode(np.full((180,120,3),240,np.uint8))['image'])
        self.image='$@$'+base64.b64encode(self.data).decode()
        self.paper=[120*25.4/300,180*25.4/300]
        self.ws=Mock()
        self.progress=Mock()

    def receive(self,*msgs):
        self.ws.recv.side_effect=['@HWDevice@Other&&'+TWAIN_DEVICE,'@HWStateInfo@0',
                                  *msgs,'@HWStateInfo@-1']
        return _read_scan(self.ws,self.folder,self.paper,True,self.progress)

    def test_duplex_same_blank_not_dropped_and_no_ocr_or_upload(self):
        pages=self.receive(self.image,self.image,'@HWNum@1')
        self.assertEqual(len(pages),2)
        sent=[json.loads(call.args[0]) for call in self.ws.send.call_args_list]
        self.assertEqual([s['command'] for s in sent],['GetDeviceList','scan'])
        self.assertNotIn('url',sent[1])
        self.assertEqual([sent[1][k] for k in ('duplex','pixeltype','resolution','rotation','typefile','multidoc')],
                         [1,2,300,0,1,0])

    def test_twain_driver_stores_jpeg_and_distinct_blank_backs(self):
        self.ws.recv.side_effect=['@HWDevice@'+TWAIN_DEVICE,self.image,self.image,'@HWStateInfo@-1']
        pages=_read_scan(self.ws,self.folder,self.paper,True,self.progress,driver_ui=True)
        sent=[json.loads(c.args[0]) for c in self.ws.send.call_args_list]
        self.assertEqual([s['command'] for s in sent],['GetDeviceList','scan'])
        self.assertEqual([sent[1][k] for k in ('showui','scannerdefaultsettings','typefile','multidoc')],[1,1,1,0])
        self.assertEqual(len(pages),2)
        with Image.open(io.BytesIO(self.data)) as source:
            expected=np.array(source.convert('RGB'))
        for page in pages:
            self.assertTrue(base64.b64decode(page['image']).startswith(b'\xff\xd8\xff'))
            np.testing.assert_allclose(decode(page),expected,atol=2)
        self.assertTrue(all(p['scan_source']=='Hanvon WebScan TWAIN' for p in pages))
        self.assertNotIn('scan_enhanced',pages[0])

    def test_twain_driver_rejects_wrong_preset_before_publish(self):
        file=self.folder/'GradeDesk000000.png'
        file.write_bytes(self.data)
        for event in (self.image,'@HWPathInfo@'+str(file)):
            notify=Mock()
            self.ws.recv.side_effect=['@HWDevice@'+TWAIN_DEVICE,event,'@HWStateInfo@-1']
            with self.assertRaisesRegex(ValueError,'300 DPI'):
                _read_scan(self.ws,self.folder,[210,297],False,self.progress,notify,driver_ui=True)
            notify.assert_not_called()

    def test_path_and_image_events_not_double_counted(self):
        paths=[self.folder/f'GradeDesk{i}.png' for i in range(2)]
        for path in paths:path.write_bytes(self.data)
        events=['@HWPathInfo@'+str(p) for p in paths]
        self.assertEqual(len(self.receive(*events,self.image,self.image)),2)
        self.assertEqual(len(self.receive(*events)),2)

    def test_jam_double_feed_and_missing_back_abort(self):
        for code in ('20','21','29','23'):
            with self.assertRaisesRegex(ValueError,code):
                self.receive(self.image,'@HWStateInfo@'+code)
        with self.assertRaisesRegex(ValueError,'空白背面'):self.receive(self.image)
        with self.assertRaisesRegex(ValueError,'数量'):self.receive(self.image,self.image,'@HWNum@3')
        with self.assertRaisesRegex(ValueError,'路径'):
            self.receive('@HWPathInfo@'+str(self.folder.parent/'GradeDesk.png'))

    def test_no_fallback_second_feed(self):
        with patch('core.hanvon_webscan.scan_web',side_effect=ValueError('停止')), \
             patch('core.hanvon_stack.scan_stack') as twain:
            with self.assertRaisesRegex(ValueError,'停止'):
                Workflow.scan_pages(Mock(),{'scanner_profile':PROFILE},self.paper,Mock(),duplex=True)
            twain.assert_not_called()
