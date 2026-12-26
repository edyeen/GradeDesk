import copy
import io
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from core.batching import latest_runs
from core.geometry import encode
from core.image_store import image_bytes
from core.project_store import load_project
from server import rescan
from server.session import WorkspaceSession


def page(value):
    return encode(np.full((124,90,3),value,dtype=np.uint8))


class SingleRescanTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.s = WorkspaceSession(tmp.name)
        p=self.s.project
        p.update(project_id='exam',blank=[page(1),page(2)],batches=[dict(id='a',name='一班',count=2)],
                 submissions=[dict(id=i,batch_id='a',name=i,mapping=[1,2],pages=[page(10),page(20)],
                                   student_id=i,student_binding_locked=i=='second',
                                   student_match_status='confirmed' if i=='second' else 'matched')
                              for i in ('first','second')],
                 questions=[dict(id='q',page=1)],
                 runs=[dict(revision=p['revision'],submission=i,results=[
                     dict(id='q',page=1,reviewed=True,teacher_verdict=True,verdict='correct')]) for i in range(2)],
                 print_jobs=[dict(batch_id='a'),dict(batch_id='b')],
                 batch_print_frames={'a':{'1':{'first':{},'second':{}}}})
        self.before=copy.deepcopy(p)

    def stage(self, index=0, side=2, pages=None):
        with patch.object(rescan.wf,'capture',return_value=pages if pages is not None else [page(45)]), \
                patch.object(rescan,'prepare_submission'):
            return rescan.preview(self.s,'a',index,['first','second'][index],side,[], 'feeder')

    def test_replace_back_restore_backup_and_only_retire_target(self):
        plan=self.stage()
        self.assertEqual(len(plan['images']),2)
        self.assertEqual(self.s.project,self.before)
        generation = self.s.project_generation
        self.s._question_undo = {'id': 'prior-layout'}
        result=rescan.confirm(self.s,'a',0,plan['token'])
        self.assertGreater(self.s.project_generation, generation)
        self.assertIsNone(self.s._question_undo)
        old=load_project(result['backup'])
        self.assertTrue(latest_runs(old,'a')[0]['results'][0]['teacher_verdict'])
        self.assertEqual(image_bytes(old['submissions'][0]['pages'][1]),image_bytes(page(20)))
        p=load_project(self.s.path)
        self.assertEqual(set(latest_runs(p,'a')),{1})
        self.assertTrue(latest_runs(p,'a')[1]['results'][0]['teacher_verdict'])
        self.assertEqual([image_bytes(e) for e in p['submissions'][0]['pages']],list(map(image_bytes,[page(10),page(45)])))
        self.assertNotIn('student_id',p['submissions'][0])
        self.assertEqual(p['submissions'][1]['student_id'],'second')
        self.assertEqual(list(p['batch_print_frames']['a']['1']),['second'])
        self.assertTrue(p['print_jobs'][0]['stale'])
        self.assertFalse(p['print_jobs'][1].get('stale'))
        with self.assertRaises(ValueError):
            rescan.confirm(self.s,'a',0,plan['token'])

    def test_wrong_count_mismatch_and_changed_grade_leave_original(self):
        for pages in [[],[page(30),page(32)]]:
            with self.assertRaises(ValueError):
                self.stage(pages=pages)
        self.assertEqual(self.s.project,self.before)
        plan=self.stage()
        with self.assertRaises(ValueError):
            rescan.confirm(self.s,'a',1,plan['token'])
        self.s.project['runs'][0]['results'][0]['verdict']='partial'
        with self.assertRaisesRegex(ValueError,'过期'):
            rescan.confirm(self.s,'a',0,plan['token'])
        self.assertEqual(self.s.project['submissions'],self.before['submissions'])

    def test_two_files_and_wrong_template(self):
        with patch.object(rescan.wf,'_student_files',return_value=[('pair',[page(25),page(35)])]), \
                patch.object(rescan,'check_stack_order',side_effect=lambda p,fn:p), \
                patch.object(rescan,'prepare_submission',side_effect=ValueError('不匹配')):
            with self.assertRaisesRegex(ValueError,'不匹配'):
                rescan.preview(self.s,'a',1,'second',0,['pair.pdf'],None)
        self.assertEqual(self.s.project,self.before)

    def test_duplex_file_reversed_with_real_alignment(self):
        import cv2
        from pathlib import Path
        from PIL import Image
        rng = np.random.default_rng(594)
        forms = []
        for side in range(2):
            img = np.full((1080,780,3),255,np.uint8)
            for y in range(60,1030,35):
                for x in range(50,710,175):
                    cv2.putText(img,str(int(rng.integers(100000,999999))), (x,y),
                                cv2.FONT_HERSHEY_SIMPLEX,.6,(20,20,20),1,cv2.LINE_AA)
            forms.append(img)
        p = self.s.project
        p['blank'] = [encode(img) for img in forms]
        p['questions'] = []
        with tempfile.TemporaryDirectory() as temp:
            paths = []
            for i,img in enumerate(reversed(forms)):
                dst = Path(temp) / f'{i}.png'
                Image.fromarray(img).save(dst)
                paths.append(str(dst))
            plan = rescan.preview(self.s,'a',1,'second',0,paths,None)
            rescan.confirm(self.s,'a',1,plan['token'])
        s = self.s.project['submissions'][1]
        self.assertEqual(s['student_id'],'second')
        self.assertEqual([1,2],s['mapping'])
        for actual,expected in zip(s['pages'], forms):
            with Image.open(io.BytesIO(image_bytes(actual))) as read:
                self.assertLess(np.abs(np.asarray(read.convert('RGB'),dtype=float)-expected).mean(),2)

    def test_backup_failure_does_not_replace(self):
        plan=self.stage(index=1)
        with patch.object(rescan,'write_project',side_effect=OSError('写入失败')):
            with self.assertRaises(OSError):
                rescan.confirm(self.s,'a',1,plan['token'])
        self.assertEqual(set(latest_runs(self.s.project,'a')),{0,1})
        self.assertEqual(image_bytes(self.s.project['submissions'][1]['pages'][1]),image_bytes(page(20)))
