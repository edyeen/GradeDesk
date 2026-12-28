"""离线扫描流。只用生成的黑块、横线和透印，不操作设备。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

import numpy as np

from core.card_side import print_quality, select_printed_sides
from core.geometry import encode
from core.hanvon_webscan import PROFILE
from core.image_store import image_base64_hash
from core.scan_control import ScanStopped
from core.student_card_layout import _samples
from server import workflow_ops as wf
from server.card_groups import rebuild
from server.session import WorkspaceSession


def paper(n=0, faint=False):
    a = np.full((1000,720,3),255,np.uint8)
    for y in (47,940):
        for x in (39,630):
            a[y:y+12,x:x+36] = 0
    for y in range(300,850,75):
        a[y:y+2,80:615] = 0
    a[400:415,120+n:160+n] = 0
    if faint:
        a = np.maximum(a[:,::-1],225)
        a[:,0:5] = 0
    return encode(a,'模拟'+str(n))


def select(pages, event=None):
    return select_printed_sides(pages, lambda _: None, event)


class Selection(unittest.TestCase):
    def test_order_and_identity(self):
        one, two, back = paper(1),paper(2),paper(faint=True)
        one['raw_scan'] = paper(3)
        result = select([back,one,two,back])
        self.assertIs(result[0],one)
        self.assertIs(result[1],two)
        self.assertEqual(len(result),2)

    def test_reject_odd_ambiguous_empty_and_cancelled(self):
        front, back = paper(), paper(faint=True)
        for pages in ([],[front],[front,back,front],[front,front],[back,back]):
            with self.assertRaises(ValueError):
                select(pages)
        a = np.full((1000,720,3),255,np.uint8)
        a[500:540,200:500] = 0
        self.assertEqual(print_quality(a[:,:,0]),'uncertain')
        with self.assertRaisesRegex(ValueError,'第 2 张'):
            select([front,back,front,encode(a)])
        event = Event()
        event.set()
        with self.assertRaises(ScanStopped):
            select([front,back],event)

    def test_replace_empty_samples_not_students(self):
        front, back = paper(), paper(faint=True)
        pages = [back,front]+[back]*8
        self.assertEqual([p for p,_ in _samples(pages)],[front])
        self.assertEqual(len(pages),10)
        self.assertEqual(len(list(_samples([back]*5))),1)

    def test_sparse_reverse_side_may_also_contain_answers(self):
        a = np.full((1000,720,3),255,np.uint8)
        for x in (215,244,273,302):
            a[500:516,x:x+21] = 0
            if x != 244:
                a[501:515,x+1:x+20] = 255
        self.assertEqual(print_quality(a[:,:,0]),'uncertain')
        with self.assertRaisesRegex(ValueError,'无法确定'):
            select([paper(),encode(a)])

    def test_legacy_dedup_only_for_same_printed_number_and_preserved_questions(self):
        base = dict(page=1,group='二',label='1',card_number_pending=True,layout_source='card_print',
                    card_number_source='printed',number_bbox=[.1,.56,.12,.58])
        bubble = dict(base,type='涂卡单选',write_box=[.13,.56,.3,.58],omr_boxes=[[.13,.56,.2,.58]])
        border = dict(base,type='填空题',write_box=[.17,.515,.85,.553])
        other = dict(base,label='2',type='填空题',write_box=[.25,.65,.35,.67])
        rows = [dict(bubble,card_number_pending=False), other]
        with patch('core.student_card_layout.build_student_card_layout',
                   return_value=([{'student_card_template':True}],rows)):
            self.assertEqual(rebuild([],1,[bubble,border,other])[1],rows)
            for edits in ({'page':2},{'group':'三'},{'number_bbox':[.2,.56,.22,.58]},
                          {'write_box':[.15,.56,.3,.58]}, {'answer':'A'}):
                with self.assertRaisesRegex(ValueError,'变少'):
                    rebuild([],1,[bubble,dict(border,**edits),other])
            rows[1] = dict(other,label='3')
            with self.assertRaisesRegex(ValueError,'变少'):
                rebuild([],1,[bubble,border,other])


class ScanWorkflow(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.session = WorkspaceSession(self.root/'work')
        self.session.project['card_mode'] = True
        self.session.local_preferences.devices['scanner_profile'] = PROFILE
        self.front, self.back = paper(), paper(faint=True)
        for target, value in [('sys.platform','win32'),('core.engine._call_model_network',None)]:
            guard = patch(target,value)
            guard.start()
            self.addCleanup(guard.stop)

    def run_scan(self, **options):
        args = dict(source='scan',answer_source='student_card',duplex=False,
                    auto_card_side=True,scan_mode='feeder')
        args.update(options)
        return wf.run_scan_request('sim', lambda: wf.import_stack(self.session,**args))

    def test_accept_duplex_capture_single_submission_and_reopen(self):
        second = paper(2)
        with patch('core.scan_capture.capture_scan',return_value=[self.back,self.front,second,self.back]) as scan, \
                patch('core.student_card_layout.build_student_card_layout',
                      return_value=([dict(self.front,student_card_template=True)], [])):
            result = self.run_scan()
            self.assertTrue(scan.call_args.args[3])
            self.assertEqual(scan.call_args.kwargs['scan_mode'],'feeder_duplex')
        self.assertFalse(result['setup']['card_scan_warning'])
        self.assertEqual(result['count'],2)
        reopened = WorkspaceSession(self.root/'reopen')
        reopened.open_project(str(self.session.path))
        self.assertEqual([image_base64_hash(p) for s in reopened.project['submissions'] for p in s['pages']],
                         [image_base64_hash(self.front),image_base64_hash(second)])

    def test_ambiguous_leaves_recovery_and_no_batch(self):
        folder = self.root/'recovery'
        folder.mkdir()
        saved = folder/'GradeDesk1.png'
        saved.write_bytes(b'synthetic')
        def scan(settings,paper,progress,duplex,cancel,**kw):
            cancel.webscan_folder = folder
            return [self.front,self.back,self.front,self.front]
        with patch('core.scan_capture.capture_scan',side_effect=scan):
            with self.assertRaisesRegex(ValueError,'第 2 张.*两面都有印刷内容'):
                self.run_scan()
        self.assertTrue(saved.exists())
        self.assertFalse(self.session.project['submissions'] or self.session.project['blank'])
        self.assertIsNone(self.session.scan_stop)

    def test_hint_on_regular_scan_persists_without_losing_pages(self):
        with patch('core.scan_capture.capture_scan',return_value=[self.back]*2) as scan, \
                patch('core.student_card_layout.build_student_card_layout',
                      return_value=([dict(self.back,student_card_template=True)], [])):
            result = self.run_scan(auto_card_side=False)
            self.assertFalse(scan.call_args.args[3])
        self.assertIn('透印',result['setup']['card_scan_warning'])
        reopened = WorkspaceSession(self.root/'reopen')
        reopened.open_project(str(self.session.path))
        self.assertIn('过浅',wf.get_setup_state(reopened)['card_scan_warning'])
        self.assertEqual(len(reopened.project['submissions']),2)

    def test_no_implicit_device_or_source_changes(self):
        with patch('core.scan_capture.capture_scan') as scan:
            for opts in ({'duplex':True}, {'scan_mode':'profile'}, {'source':'pdf','paths':['test.pdf']},
                         {'answer_source':'teacher'}):
                with self.assertRaisesRegex(ValueError,'自动选正面'):
                    self.run_scan(**opts)
            self.session.local_preferences.devices['scanner_profile'] = 'twain:sim'
            with self.assertRaisesRegex(ValueError,'WebScan'):
                self.run_scan()
            scan.assert_not_called()

    def test_mixed_direction_reports_number_and_preserves_pages(self):
        with patch('core.scan_capture.capture_scan',return_value=[self.front,self.back,self.front]), \
                patch('core.student_card_layout.build_student_card_layout',
                      return_value=([dict(self.front,student_card_template=True)], [])):
            result = self.run_scan(auto_card_side=False)
        self.assertEqual(result['count'],3)
        self.assertIn('002',result['setup']['card_scan_warning'])
        reopened = WorkspaceSession(self.root/'reopen')
        reopened.open_project(str(self.session.path))
        self.assertIn('002',wf.get_setup_state(reopened)['card_scan_warning'])
        reopened.project['submissions'][1]['pages'] = [self.front]
        self.assertFalse(wf.get_setup_state(reopened)['card_scan_warning'])
