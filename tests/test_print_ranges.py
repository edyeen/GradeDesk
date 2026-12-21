"""离线核对套印编号、进纸顺序、试印后的完成状态及统计范围。"""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import fitz

from core.app_state import compute_step_states
from server import review_print_ops as printing
from server.session import WorkspaceSession


class PrintRanges(unittest.TestCase):
    def setUp(self):
        self.out = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.s = WorkspaceSession(self.out)
        self.enterContext(patch.object(printing, '_checkpoint'))
        self.enterContext(patch.object(self.s, 'state_summary', return_value={}))
        self.enterContext(patch('core.print_output.default_print_dir', return_value=self.out))
        self.enterContext(patch.object(printing, 'default_print_dir', return_value=self.out))
        self.enterContext(patch.object(printing, 'saved_calibration', return_value=None))
        self.enterContext(patch.object(printing, 'calibration_source', return_value=(None, None)))
        self.s.project.update(revision=2, settings={'paper': [195,270]}, batches=[dict(id='b',name='甲',duplex=True)])
        self.p = self.s.project
        for i in range(4):
            self.p['submissions'].append(dict(name=f'{i+1:03}',id=f'paper{i+1}',batch_id='b',
                mapping=[1,2],pages=[{},dict(duplex_swapped=i==2)],excluded=i==1))
            self.p['runs'].append(dict(submission=i,revision=2,coordinate_space='template',
                results=[dict(page=k,id=str(k),verdict='correct',reviewed=True,mark_box=[.2,.2,.23,.23]) for k in (1,2)]))

    def test_subset_validates_only_selected_sheets(self):
        self.p['runs'][3]['results'][0]['region_stale']=True
        state=printing.get_print_state(self.s,'b')
        self.assertFalse(state['faces'][0]['ready'])
        self.assertEqual(state['omitted'],[2])
        self.assertEqual(state['swapped'],[3])
        for bad in ('2','1-3','4','0','5','3-1'):
            with self.assertRaises(ValueError, msg=bad):
                printing._face_plan_for_batch(self.s,'b',1,numbers=bad)
        trial = printing.run_face_pdf(self.s,batch_id='b',action='export',side=1,folder=self.out,numbers='1')
        with fitz.open(trial['path']) as doc:
            self.assertEqual(len(doc),1)
        printing.confirm_print_job(self.s,trial['job']['id'])
        self.p['submissions'][2]['teacher_scored']=True
        with self.assertRaises(ValueError):
            printing._face_plan_for_batch(self.s,'b',1,numbers='3')

    def test_subset_duplex_confirm_and_resume(self):
        for numbers,expected in [('1',['paper1']),('3-4',['paper4','paper3'])]:
            result=printing.run_duplex_pdf(self.s,batch_id='b',action='export',folder=self.out,numbers=numbers,reverse=True)
            self.assertEqual(result['job']['paper_ids'],expected)
            with fitz.open(result['path']) as doc:
                self.assertEqual(len(doc),2*len(expected))
            printing.confirm_print_job(self.s,result['job']['id'])
            self.assertEqual(compute_step_states(self.p)['states'][4]=='已完成',numbers=='3-4')

    def test_driver_compensation_is_simplex_print_only(self):
        with patch.object(printing,'print_pdf') as spool:
            for action in ('export','print'):
                result=printing.run_face_pdf(self.s,batch_id='b',action=action,folder=self.out,side=2,
                    numbers='1，3-4',reverse=True,compensate=True)
                order=['paper4','paper3','paper1']
                self.assertEqual(result['job']['paper_ids'],order if action=='export' else order[::-1])
            spool.assert_called_once()

    def test_booklet_mapping_and_merged_scope(self):
        self.p['batches'][0].update(booklet=True,duplex=False,booklet_mapping=[1,2,3])
        for sub,run in zip(self.p['submissions'],self.p['runs']):
            sub['mapping'].append(3)
            sub['pages'].append({})
            run['results'].append(dict(run['results'][0],id='3',page=3))
        status=printing.get_print_state(self.s,'b')
        self.assertEqual([face['label'] for face in status['faces']],['第 1 页','第 2 页','第 3 页'])
        exported=printing.run_face_pdf(self.s,batch_id='b',action='export',folder=self.out,side=3,numbers='1')
        self.assertEqual(exported['manifest'][0]['面'],'第3页')
        self.p['batches'].append(dict(id='c',name='乙'))
        self.assertEqual(printing._report_scope(self.p,None,['b','c']),(['b','c'],'甲、乙'))
        self.assertEqual(printing._report_scope(self.p,'b',None),(['b'],'甲'))
        self.assertIsNone(printing._report_scope(self.p,None,None)[0])
        with self.assertRaises(ValueError):
            printing._report_scope(self.p,None,['b','gone'])
