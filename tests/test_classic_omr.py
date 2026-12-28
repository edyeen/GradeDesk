"""旧界面使用合成答题卡。只读临时 PDF 的矢量路径，不启动窗口和设备。"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import csv
import unittest
from unittest.mock import Mock, patch

import fitz
import numpy as np

from app import App
from core.batching import print_plan
from core.geometry import encode
from core.marks import review_symbol
from core.omr import grade, rect
from core.paper_setup import combine
from core.print_output import write_face_pdf
from core.review import ReviewPane
from core.workflow import Workflow


PAPER=[195,270]


class ClassicOmrTests(unittest.TestCase):
    def setUp(self):
        self.folder=Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch('core.print_output.default_print_dir',return_value=self.folder))
        self.enterContext(patch('core.workflow.default_print_dir',return_value=self.folder))
        self.enterContext(patch('core.workflow.saved_calibration',return_value=None))
        self.enterContext(patch('core.print_calibration.saved_calibration',return_value=None))
        self.enterContext(patch('tkinter.messagebox.showerror',side_effect=AssertionError('意外报错')))
        self.enterContext(patch('tkinter.messagebox.showinfo'))
        w=self.w=Workflow()
        w.status=w.events=Mock()
        w.mark_options={}
        w.paper=Mock(get=lambda:'195,270')
        w.locked=lambda:False
        w.checkpoint=lambda:None
        w.worker=lambda job,done:done(job())
        w.selected_batch=lambda:'b'
        w.get_run=lambda:self.run_data
        rows=[]
        pages=[]
        qs=[]
        for side,y,text in [(1,300,'AC'),(2,500,'BD')]:
            cells=[[x/1000,y/1000,(x+40)/1000,(y+20)/1000] for x in (200,270,340,410)]
            q=dict(id=f'q{side}',page=side,label=str(side),type='涂卡多选',answer='AB',
                   confirmed=True,omr_boxes=cells,write_box=rect(cells))
            gray=np.full((1000,1000),255,np.uint8)
            for c in text:
                x=200+'ABCD'.index(c)*70
                gray[y:y+20,x:x+40]=0
            row=grade(q,gray,dict(alignment_checked=True),PAPER)
            self.assertEqual((row['transcription'],row['verdict']),(text,'incorrect'))
            pages.append(dict(encode(np.repeat(gray[:,:,None],3,axis=2)),pdf_mm=PAPER))
            qs.append(q)
            rows.append(row)
        self.run_data=dict(submission=0,revision=1,coordinate_space='template',results=rows,
                           review_pages={'1':pages[0],'2':pages[1]})
        w.project=dict(revision=1,card_mode=True,blank=pages,questions=qs,settings=dict(paper=PAPER),
                       batches=[dict(id='b',name='模拟',duplex=True)],runs=[self.run_data],
                       submissions=[dict(id='s',batch_id='b',name='001',pages=pages,mapping=[1,2])])
        self.row,self.q=rows[0],qs[0]

    def drawings(self,path,side=1):
        with fitz.open(path) as doc:
            page=doc[side-1]
            return [np.array(list(d['rect']))/([page.rect.width,page.rect.height]*2)
                    for d in page.get_drawings() if d['color']==(1,0,0)]

    def assert_cells(self,path,side=1,*,page=None):
        boxes=self.drawings(path,page or side)
        self.assertEqual(len(boxes),2)
        centers=[[.22,.31],[.36,.31]] if side==1 else [[.29,.51],[.43,.51]]
        for b,center in zip(boxes,centers):
            np.testing.assert_allclose((b[:2]+b[2:])/2,center,atol=1e-5)
            np.testing.assert_allclose(b[2:]-b[:2],np.sqrt(2)*np.array([.04,.02]),atol=1e-5)

    def face(self):
        plan=self.w._export_builder('b',1)()
        return write_face_pdf(plan,1,PAPER,[0,0],self.folder)[0]

    def test_face_preview_duplex_and_prepared_plan_never_double_count(self):
        w=self.w
        before=deepcopy(self.run_data)
        self.assert_cells(self.face())
        front=w._face_plan('b',1,False)
        back=w._face_plan('b',2,False)
        (path,manifest,_),_=combine(front,back,PAPER,[[0,0],[0,0]],[None,None],self.folder,'duplexlong')
        self.assertEqual(len(manifest),1)
        self.assert_cells(path)
        self.assert_cells(path,2)
        for plan in (front,print_plan(w.project,'b',1,require_calibration=False)):
            self.assert_cells(w.write_batch_face('b',1,plan,self.folder)['path'])
        with patch('core.workflow.open_path') as opened:
            w.preview_batch(1)
            self.assert_cells(opened.call_args.args[0])
        self.assertEqual(self.run_data,before)

    def test_bulk_export_counts_each_question_once(self):
        w=self.w
        w.update_print_status=w.show_text=Mock()
        with patch('core.workflow.filedialog.askdirectory',return_value=str(self.folder)):
            w.export_all_batch()
        jobs=w.project['print_jobs']
        self.assertEqual([job['side'] for job in jobs],[1,2])
        self.assert_cells(jobs[0]['path'])
        self.assert_cells(jobs[1]['path'],2,page=1)
        with next(self.folder.glob('*逐题统计.csv')).open(encoding='utf-8-sig') as f:
            rows=list(csv.DictReader(f))
        self.assertEqual([(r['题号ID'],r['已审核人数'],r['错误']) for r in rows],
                         [('q1','1','1'),('q2','1','1')])

    def test_preview_cache_tracks_nonfirst_selection(self):
        with patch('core.workflow.open_path') as opened:
            self.w.preview_batch(1)
            self.assert_cells(opened.call_args.args[0])
            self.row['transcription']='AD'
            self.w.preview_batch(1)
            a,d=self.drawings(opened.call_args.args[0])
            np.testing.assert_allclose((a[:2]+a[2:])/2,[.22,.31],atol=1e-5)
            np.testing.assert_allclose((d[:2]+d[2:])/2,[.43,.31],atol=1e-5)

    def test_single_preview_and_digital_exports(self):
        w=self.w
        before=deepcopy(self.run_data)
        target=self.folder/'单份.pdf'
        with patch('tkinter.filedialog.asksaveasfilename',return_value=str(target)):
            App.export_pdf(w,True)
            self.assert_cells(target)
            self.assert_cells(target,2)
            w.root=None
            w.export_graded(self.run_data,False)
            self.assertEqual(self.drawings(target),[])
            w.export_graded(self.run_data,True)
            self.assert_cells(target)
            self.assert_cells(target,2)
        self.assertEqual(self.run_data,before)

    def test_styles_positions_and_uncertain_cells(self):
        w=self.w
        w.mark_options=dict(wrong='cross',wrong_pct=125)
        lines=self.drawings(self.face())
        self.assertEqual(len(lines),4)
        expected=review_symbol(self.row,self.q,w.mark_options,PAPER)['paths']
        for drawn,path in zip(lines,expected):
            xy=np.array(path)/PAPER
            np.testing.assert_allclose(drawn,[*xy.min(axis=0),*xy.max(axis=0)],atol=1e-5)
        w.mark_options=dict(hide_correct=True)
        self.row.update(verdict='correct')
        self.assertEqual(self.drawings(self.face()),[])
        w.mark_options={}
        self.row.update(verdict='partial')
        strokes=self.drawings(self.face())
        expected=review_symbol(self.row,self.q,{},PAPER)['paths']
        self.assertEqual(len(expected),4)
        self.assertEqual(len(strokes),sum(len(path)-1 for path in expected))
        self.row.update(verdict='incorrect',transcription='?')
        with self.assertRaisesRegex(ValueError,'待确认'):
            self.face()
        self.row.update(transcription='AC',position_pending=True)
        with self.assertRaisesRegex(ValueError,'位置待确认'):
            self.face()

    def test_legacy_box_mapped_once_manual_and_ordinary_untouched(self):
        self.row['mark_box']=self.q['write_box'][:]
        self.run_data['registrations']={'1':dict(print_frame=dict(source_size=[1,1],target_size=[1,1],
            matrix=[[.8,0,.05],[0,.8,.05]],paper_mm=PAPER))}
        self.w.mark_options=dict(placement='write_center',sizing='write')
        ordinary=dict(id='normal',page=1,verdict='incorrect',reviewed=True,mark_box=[.72,.43,.85,.47])
        self.w.project['questions'].append(dict(id='normal',page=1,write_box=[.1,.2,.3,.4]))
        self.run_data['results'].append(ordinary)
        a,c,normal=self.drawings(self.face())
        for b,x in [(a,.22),(c,.36)]:
            np.testing.assert_allclose((b[:2]+b[2:])/2,[x*.8+.05,.31*.8+.05],atol=1e-5)
        np.testing.assert_allclose(normal,ordinary['mark_box'],atol=1e-5)
        for flag in ('manual_mark','teacher_position'):
            with patch.dict(self.row,{flag:True,'mark_box':[.54,.66,.64,.69]}):
                single,normal=self.drawings(self.face())
                np.testing.assert_allclose(single,self.row['mark_box'],atol=1e-5)
                np.testing.assert_allclose(normal,ordinary['mark_box'],atol=1e-5)

    def test_canvas_selects_second_mark_without_collapsing_the_pair(self):
        canvas=Mock(canvasx=lambda x:x,canvasy=lambda y:y,gettags=lambda _:())
        pane=SimpleNamespace(app=self.w,w=1000,h=1000,can=canvas,selected=self.row,run=self.run_data,
                             offset=lambda:(0,0),allowed=lambda:True,rows=lambda:[self.row],select=Mock(),drag=None)
        before=deepcopy(self.row)
        ReviewPane.draw_mark(pane,self.row,0,0)
        self.assertEqual(canvas.create_oval.call_count,2)
        for call,box in zip(canvas.create_oval.call_args_list,self.drawings(self.face())):
            np.testing.assert_allclose(call.args,box*1000,atol=.01)
        ReviewPane.press(pane,SimpleNamespace(x=360,y=310))
        pane.select.assert_called_once_with(self.row)
        self.assertIsNone(pane.drag)
        ReviewPane.scale(pane,1.2)
        self.assertEqual(self.row,before)
