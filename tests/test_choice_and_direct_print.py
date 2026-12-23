import copy
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock,patch

import fitz
import numpy as np

from core.project_store import load_project
from core.batching import print_plan
from core.choices import choice_verdict
from core.geometry import encode
from core.layout import approve_clear,place_mark
from core.pipeline import grade_template
from core.print_output import write_face_pdf
from core.reposition import rebuild_printed_layout,relocate_pending
from core.workflow import Workflow

Q=dict(id='q',page=1,label='1',type='词义选择',prompt='Select the best option.',
       answer='D',rubric='选D',confirmed=True,write_box=[.2,.2,.24,.24])
PAPER=[195,270]


class ChoiceTests(unittest.TestCase):
    def test_ignore_style_but_not_two_choices_or_genuinely_illegible(self):
        def vote(raw,note,uncertain=True):
            return choice_verdict(Q,dict(transcription=raw,note=note,uncertain=uncertain))['verdict']
        self.assertEqual(vote('（ｄ）','手写为d，无法确认是否为规范答案字母'),'correct')
        self.assertEqual(vote('c','字形不规范'),'incorrect')
        self.assertEqual(vote('d','看不清，可能是另一个字母'),'needs_review')
        self.assertEqual(vote('d','规范字母但两个都未划掉',False),'needs_review')
        self.assertEqual(vote('d','括号内原有一个已划掉的b，右侧另有一个未划掉的d'),'correct')
        self.assertEqual(vote('d/a','',False),'needs_review')
        self.assertIsNone(choice_verdict({**Q,'type':'多项选择'},dict(transcription='d')))
        self.assertIsNone(choice_verdict({**Q,'type':'单词拼写'},dict(transcription='d')))

    def test_choice_does_not_reask_model_to_confirm_penmanship(self):
        page=encode(np.full((540,390,3),255,np.uint8))
        page.update(pdf_mm=PAPER,paper_reference='physical_blank_v093')
        trans={'items':[dict(id='q',transcription='d',uncertain=True,note='无法确认是否为规范答案字母')]}
        with patch('core.pdf_reference.register_clean',return_value=(page,{'mode':'clean_affine'})), \
             patch('core.ink.analyze_ink',return_value={'q':dict(ink_state='ink',ink_bbox=[.21,.21,.23,.23])}), \
             patch('core.engine.call_model',return_value=(json.dumps(trans),{})) as call:
            r=grade_template({},[Q],[page],{'mapping':[1],'pages':[page]},PAPER,lambda r:None)['results'][0]
        self.assertEqual(call.call_count,1)
        self.assertEqual(r['verdict'],'correct')
        self.assertFalse(r['uncertain']);self.assertFalse(r['geometry_review'])

    def test_failed_request_reports_sanitized_reason(self):
        page=encode(np.full((540,390,3),255,np.uint8))
        page.update(pdf_mm=PAPER,paper_reference='physical_blank_v093')
        with patch('core.pdf_reference.register_clean',return_value=(page,{'mode':'clean_affine'})), \
             patch('core.engine.call_model',side_effect=ValueError('HTTP 429，已触发限流或配额不足，请稍后重试。')):
            r=grade_template({'_grading_mode':'fast'},[Q],[page],{'mapping':[1],'pages':[page]},PAPER,lambda _:None)['results'][0]
        self.assertTrue(r['model_request_failed'])
        self.assertEqual(r['verdict'],'needs_review')
        self.assertIn('HTTP 429',r['reason'])

    def test_choice_circle_has_physical_cap(self):
        for kind in ('incorrect','needs_review'):
            r=dict(id='q',ink_bbox=[.23,.2,.8,.32],verdict=kind)
            place_mark(r,Q,PAPER)
            x,y,u,v=r['mark_box']
            self.assertLessEqual((u-x)*PAPER[0],9.01);self.assertLessEqual((v-y)*PAPER[1],9.01)


def print_project():
    rows=[{'page':1,'label':'一、3','id':'q','reviewed':False,'verdict':'correct',
           'mark_box':[.23,.31,.26,.33]}]
    return {'revision':2,'blank':[],'submissions':[dict(name='001',batch_id='b',mapping=[1],pages=[{}])],
            'runs':[dict(submission=0,revision=2,results=rows,coordinate_space='template')],
            'settings':{'paper':PAPER},'calibrations':{}}


class PrintTests(unittest.TestCase):
    def test_report_specific_row_then_calibration_and_keep_both_gates(self):
        p=print_project()
        # Uncontested rows do not require manual re-confirmation; calibration gate still applies.
        with self.assertRaisesRegex(ValueError,'首份打印位置'):print_plan(p,'b',1)
        self.assertEqual(approve_clear(p,'b',require_calibration=False),1)
        with self.assertRaisesRegex(ValueError,'首份打印位置'):print_plan(p,'b',1)
        self.assertEqual(len(print_plan(p,'b',1,require_calibration=False)),1)
        p['calibrations']={'b':{'1':dict(revision=2,paper=PAPER,offset=[0,0])}}
        self.assertEqual(len(print_plan(p,'b',1)),1)
        p['runs'][0]['results'][0]['geometry_review']=True
        with self.assertRaisesRegex(ValueError,'位置待确认'):print_plan(p,'b',1)

    def test_direct_button_background_renders_and_spools_without_picker(self):
        p=print_project()
        p['runs'][0]['results'][0]['reviewed']=True
        p['submissions'].append({**p['submissions'][0],'name':'002'})
        p['runs'].append({**copy.deepcopy(p['runs'][0]),'submission':1})
        with tempfile.TemporaryDirectory() as d:
            f=Path(d);exe=f/'print.exe';exe.touch()
            from core.local_preferences import LocalPreferences
            local=LocalPreferences(f/'local_preferences.json')
            local.save_devices(dict(print_exe=str(exe),printer_name='Test'))
            class Harness(Workflow):
                def locked(self):return False
                def selected_batch(self):return 'b'
                def paper_size(self):return PAPER
                def checkpoint(self):pass
                def worker(self,work,done,fail=None):done(work())
            w=Harness();w.project=p;w.local_preferences=LocalPreferences(local.path)
            w.back_reverse=SimpleNamespace(get=lambda:False)
            w.front_reverse=Mock()
            w.front_reverse.get.return_value=False
            w.front_reverse.set.side_effect=lambda value:setattr(w.front_reverse.get,'return_value',value)
            with patch('core.workflow.default_print_dir',return_value=f), \
                 patch('core.print_output.print_position_path',return_value=f/'confirmed.json'), \
                 patch.object(w,'confirm_print_setup',return_value=True) as confirm, \
                 patch('core.workflow.messagebox.showinfo'), \
                 patch('core.workflow.messagebox.showerror') as error, \
                 patch('core.workflow.filedialog.askdirectory') as picker, \
                 patch('core.workflow.print_pdf') as spool:
                w.direct_print(1)
                error.assert_not_called();picker.assert_not_called();spool.assert_called_once()
                side,plan,printer,paper,removed,needs_first=confirm.call_args.args
                self.assertEqual((side,printer,paper,removed),(1,'Test',PAPER,[]))
                self.assertTrue(needs_first)
            self.assertIn('1',p['calibrations']['b'])
            self.assertEqual(p['calibrations']['b']['1']['submission'],1)
            self.assertTrue(p['settings']['print_reverse']['1'])
            job,=p['print_jobs']
            self.assertEqual([x['纸张编号'] for x in job['order']],['002','001'])
            self.assertEqual(job['status'],'已发送，待教师确认出纸')
            with fitz.open(job['path']) as doc:
                self.assertEqual(len(doc),2);self.assertFalse(doc[0].get_images());self.assertTrue(doc[0].get_drawings())
                self.assertAlmostEqual(doc[0].rect.width*25.4/72,195,places=3)


@unittest.skipUnless(os.getenv('GRADEDESK_PROJECT10_UPDATED'),'本地项目副本不随包分发')
class UpdatedProjectTests(unittest.TestCase):
    def test_wrapped_choice_and_output_on_latest_real_project(self):
        p=load_project(Path(os.environ['GRADEDESK_PROJECT10_UPDATED']))
        original=copy.deepcopy(p['runs'][0]['results']);bid=p['submissions'][0]['batch_id']
        q=rebuild_printed_layout(p['questions'],p['blank'])
        for a in q[:4]:self.assertTrue(a.get('choice_slot_box'))
        for r in p['runs']:relocate_pending(r,q,p['blank'],PAPER,True,True)
        self.assertTrue(all(a==b for a,b in zip(original,p['runs'][0]['results']) if a['reviewed']))
        for sheet in p['runs'][:2]:
            for v,a in zip(sheet['results'][2:4],q[2:4]):
                center=(v['mark_box'][0]+v['mark_box'][2])/2
                self.assertLessEqual(a['choice_slot_box'][0]-.006,center)
                self.assertLessEqual(center,a['choice_slot_box'][2]+.006)
                self.assertFalse(v['geometry_review'])
        box=p['runs'][1]['results'][2]['mark_box']
        self.assertLess((box[2]-box[0])*195,9.01)
        with self.assertRaisesRegex(ValueError,'尚未通过'):print_plan(p,bid,1)
        approve_clear(p,bid,require_calibration=False)
        p['calibrations']={bid:{'1':dict(revision=p['revision'],paper=PAPER,offset=[0,0])}}
        plan=print_plan(p,bid,1)
        self.assertEqual(len(plan),6)
        with tempfile.TemporaryDirectory() as d:
            path,manifest,_=write_face_pdf(plan,1,PAPER,[0,0],Path(d))
            with fitz.open(path) as doc:
                self.assertEqual(len(doc),6)
                self.assertTrue(all(pg.get_drawings() and not pg.get_images() for pg in doc))
                self.assertEqual(len(manifest),6)
