"""Offline simulated feeder notifications; no device or model access."""
import io
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

from core.geometry import encode,decode
from core.hanvon_webscan import PROFILE
from core.image_store import image_bytes
from core.project_store import load_project
from core.scan_size import scan_problem
from core.scan_capture import capture_scan
from core.dual_review import shared_reviewer
from core.spending import guarded_call, SpendingStop
from server import scan_grade as live, workflow_ops as wf
from server.session import WorkspaceSession
from server.tasks import TaskManager, TaskStop


class Tasks:
    def __init__(self):
        self.cancel=Event()
        self.progress=[]

    def submit(self,kind,fn,on_start,on_finish):
        on_start('stream')
        try:
            return fn(lambda message,*args:self.progress.append(message),self.cancel)
        finally:
            on_finish('stream')


class StreamTests(unittest.TestCase):
    def setUp(self):
        self.s=WorkspaceSession(Path(self.enterContext(TemporaryDirectory())))
        self.tasks=Tasks()
        self.enterContext(patch.object(live.sys,'platform','win32'))
        self.enterContext(patch.dict(self.s.local_preferences.devices,scanner_profile=PROFILE))
        a=np.full((891,630,3),255,np.uint8)
        blank=dict(encode(a),paper_reference='physical_blank_v093',pdf_mm=[210,297])
        self.s.project.update(blank=[blank],settings={'paper':[210,297]},layout_engine_version=86)
        wf.add_question(self.s,dict(id='Q1',type='问答',prompt='测试',answer='yes',
                        rubric='正确得分',confirm=True,write_box=[.14,.20,.60,.24]))
        wf.approve_question_layout(self.s)
        self.pages=[]
        for i in range(3):
            a[180+i:190+i,150:310]=0
            pg=encode(a)
            self.pages.append(dict(pg,scan_policy='normal',raw_scan=pg,pdf_mm=[210,297]))
        self.enterContext(patch('core.engine._call_model_network',side_effect=AssertionError('禁止网络')))
        self.connections=self.enterContext(patch.object(wf,'_build_grade_connections',return_value=(
            dict(model='offline',provider='test',key='fake',grading_max_workers=2),None,'issues')))
        self.started=Event()
        self.grade=self.enterContext(patch.object(wf,'grade_with_review',side_effect=self.fake_grade))
        self.capture=self.enterContext(patch('core.scan_capture.capture_scan',side_effect=self.feeder))

    def fake_grade(self,cfg,qs,templates,sub,paper,record,progress,**kw):
        self.started.set()
        record(dict(model='offline'))
        return dict(results=[dict(id='Q1',page=1,verdict='correct',reviewed=True,
                                  mark_box=[.15,.2,.25,.24],transcription='yes')],
                    coordinate_space='template',registrations={'1':{'alignment_checked':True}},
                    review_pages={'1':sub['pages'][0]})

    def feeder(self,settings,paper,progress,duplex,cancel,**kwargs):
        self.assertFalse(duplex)
        settings['_notify_pages'](self.pages[:1])
        if not self.started.wait(4):
            raise AssertionError('首份没有在输稿结束前进入批改')
        self.assertFalse(self.s.project['runs'])
        settings['_notify_pages'](self.pages[:2])
        settings['_notify_pages'](self.pages[:2])
        return self.pages

    def start(self,**opts):
        return live.start(self.s,self.tasks,name='新批次',class_id='',mode='fast',**dict({'confirmed':True},**opts))

    def naps(self,driver='wia'):
        root=Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict('os.environ',LOCALAPPDATA=str(root)))
        self.recovery=root/'GradeDesk'/'ScanRecovery'
        exe=root/'NAPS2.Console.exe'
        exe.touch()
        self.s.local_preferences.devices.update(scanner_profile=driver+':模拟设备',scanner_exe=str(exe))
        self.capture.side_effect=capture_scan
        self.console=self.enterContext(patch('core.scan_control.console'))
        self.console.return_value=subprocess.CompletedProcess([],0,b'',b'')
        self.folder=lambda args: Path(args[args.index('-o')+1]).parent

    @staticmethod
    def jpeg(color='white',size=(2480,3508)):
        stream=io.BytesIO()
        Image.new('RGB',size,color).save(stream,'JPEG',dpi=(300,300))
        return stream.getvalue()

    def test_naps_requires_confirmation_device_and_single_template(self):
        self.naps()
        for confirmed in (False,None,1,'true'):
            with self.assertRaisesRegex(ValueError,'先确认'):
                self.start(confirmed=confirmed)
        for profile in ('','wia: ','twain:', '默认配置','mac-ic:模拟','汉王 HW-3125（直连）'):
            with patch.dict(self.s.local_preferences.devices,scanner_profile=profile), self.assertRaises(ValueError):
                self.start()
        with patch.object(live.sys,'platform','darwin'), self.assertRaises(ValueError):
            self.start()
        with patch.dict(self.s.local_preferences.devices,scanner_exe=''), self.assertRaises(ValueError):
            self.start()
        self.s._detected_scanners=[dict(name='wia:模拟设备',note='平板 · 单面')]
        with self.assertRaisesRegex(ValueError,'输稿器'):
            self.start()
        self.s._detected_scanners=[]
        with patch.dict(self.s.project,pending_scan={'name':'未完成配对','fronts':[]}), self.assertRaisesRegex(ValueError,'草稿'):
            self.start()
        self.s.project['blank']*=2
        with self.assertRaisesRegex(ValueError,'单面模板'):
            self.start()
        self.console.assert_not_called()
        self.connections.assert_not_called()
        self.grade.assert_not_called()

    def test_naps_wia_waits_for_first_complete_page_and_keeps_exact_order(self):
        self.naps()
        first,second=self.jpeg(),self.jpeg('gray')
        def driver(args,cancel,timeout,on_line,**kw):
            self.assertEqual(args[args.index('--source')+1],'feeder')
            self.assertEqual(args[args.index('--driver')+1],'wia')
            self.assertEqual(args[args.index('--pagesize')+1],'210x297mm')
            self.assertEqual(timeout,1200)
            on_line('Scanned page 2.')
            folder=self.folder(args)
            (folder/'page-0002.jpg').write_bytes(second)
            path=folder/'page-0001.jpg'
            path.write_bytes(first[:300])
            self.assertFalse(self.started.wait(.55))
            with path.open('wb') as stream:
                stream.write(first)
                stream.flush()
                if os.name=='nt':
                    self.assertFalse(self.started.wait(.55),'写入句柄仍在使用')
            self.assertTrue(self.started.wait(5))
            self.assertFalse(self.s.project['runs'])
            return self.console.return_value
        self.console.side_effect=driver
        result=self.start()
        self.assertEqual(result['completed'],2)
        self.assertEqual(self.grade.call_count,2)
        project=load_project(self.s.path)
        self.assertEqual(len(project['records']),2)
        self.assertEqual([image_bytes(s['pages'][0]) for s in project['submissions']],[first,second])
        self.assertEqual(list(self.recovery.iterdir()),[])

    def test_naps_twain_final_export_custom_size_and_dimension_hold(self):
        self.naps('twain')
        self.s.project['settings']['paper']=[184,260]
        one,two=self.jpeg(size=(2173,3071)),self.jpeg(size=(2300,3071))
        def driver(args,*a,**kw):
            self.assertEqual(args[args.index('--driver')+1],'twain')
            self.assertEqual(args[args.index('--pagesize')+1],'184x260mm')
            folder=self.folder(args)
            (folder/'page-0001.jpg').write_bytes(one)
            (folder/'page-0002.jpg').write_bytes(two)
            self.grade.assert_not_called()
            return self.console.return_value
        self.console.side_effect=driver
        result=self.start()
        self.assertEqual((result['completed'],result['failed']),(1,1))
        self.assertEqual(self.grade.call_count,1)
        self.assertEqual(self.grade.call_args.args[4],[184,260])
        pages=load_project(self.s.path)['submissions'][1]['pages']
        self.assertTrue(scan_problem(pages))

    def test_naps_callback_failure_stops_driver_without_retry(self):
        self.naps()
        raw=self.jpeg()
        stopped=Event()
        def driver(args,cancel,**kw):
            (self.folder(args)/'page-0001.jpg').write_bytes(raw)
            if cancel.abort.wait(4):
                stopped.set()
            return self.console.return_value
        self.console.side_effect=driver
        with patch.object(live.ScanStaging,'push',side_effect=ValueError('回调失败')), self.assertRaisesRegex(ValueError,'回调失败'):
            self.start()
        self.assertTrue(stopped.is_set())
        self.console.assert_called_once()
        self.grade.assert_not_called()
        self.assertEqual([p.read_bytes() for p in self.recovery.glob('*/verified/*.jpg')],[raw])

    def test_naps_replacement_or_cancel_recovers_original_without_resubmission(self):
        self.naps('twain')
        first=self.jpeg()
        for stop in (False,True):
            self.started.clear()
            def driver(args,*a,**kw):
                path=self.folder(args)/'page-0001.jpg'
                path.write_bytes(first)
                self.assertTrue(self.started.wait(5))
                if stop:self.tasks.cancel.set()
                else:path.write_bytes(self.jpeg('gray'))
                return self.console.return_value
            self.console.side_effect=driver
            with self.assertRaisesRegex(ValueError,'恢复目录') as err:
                self.start()
            if stop:self.assertNotIn('再扫',str(err.exception))
            self.assertFalse(self.s.project['runs'] or self.s.project['submissions'])
            self.assertEqual(self.grade.call_count,1+int(stop))
            self.assertEqual(len(self.s.project['records']),1+int(stop))
        self.assertEqual([p.read_bytes() for p in self.recovery.glob('*/verified/*.jpg')],[first,first])

    def test_naps_gap_unfinished_timeout_error_and_count_mismatch(self):
        self.naps()
        raw=self.jpeg()
        for kind,reason in [('gap','编号不连续'),('partial','不完整'),('timeout','20 分钟'),
                            ('error','扫描未完成'),('count','报数'),('extra','额外')]:
            def driver(args,cancel,timeout,on_line,**kw):
                folder=self.folder(args)
                if kind=='gap':
                    (folder/'page-0002.jpg').write_bytes(raw)
                else:
                    (folder/'page-0001.jpg').write_bytes(raw[:-20] if kind=='partial' else raw)
                if kind=='timeout':raise subprocess.TimeoutExpired(args,timeout)
                if kind=='error':return subprocess.CompletedProcess(args,1,b'',b'')
                if kind=='count':on_line('Exporting image 1 of 2')
                if kind=='extra':(folder/'out.part').touch()
                return self.console.return_value
            self.console.side_effect=driver
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError,reason):
                self.start()
            self.assertFalse(self.s.project['runs'] or self.s.project['submissions'])
        self.grade.assert_not_called()
        self.assertEqual(len(list(self.recovery.glob('*/driver/*.jpg'))),6)

    def test_naps_ordinary_scan_never_grades_and_failed_checkpoint_keeps_verified_page(self):
        self.naps()
        raw=self.jpeg()
        def driver(args,*a,**kw):
            (self.folder(args)/'page-0001.jpg').write_bytes(raw)
            return self.console.return_value
        self.console.side_effect=driver
        pages=wf.capture(self.s,[210,297],False,'feeder')
        self.assertEqual(image_bytes(pages[0]),raw)
        self.grade.assert_not_called()
        self.assertFalse(self.recovery.exists())
        save=self.s.checkpoint
        def failing_commit():
            if self.s.project['submissions']:
                raise OSError('写入失败')
            return save()
        with patch.object(self.s,'checkpoint',side_effect=failing_commit), self.assertRaisesRegex(ValueError,'恢复目录'):
            self.start()
        self.assertEqual(self.grade.call_count,1)
        self.assertFalse(self.s.project['runs'] or self.s.project['submissions'])
        self.assertEqual([p.read_bytes() for p in self.recovery.glob('*/verified/*.jpg')],[raw])

    def test_first_page_starts_early_but_only_complete_order_commits(self):
        result=self.start()
        self.assertEqual((result['count'],result['completed'],result['failed']),(3,3,0))
        self.assertEqual(self.grade.call_count,3)
        self.assertTrue(any('已收 1 面' in x for x in self.tasks.progress))
        project=load_project(self.s.path)
        self.assertEqual([r['submission'] for r in project['runs']],[0,1,2])
        for sub,pg in zip(project['submissions'],self.pages):
            self.assertEqual(sub['batch_id'],result['batch_id'])
            self.assertEqual(image_bytes(sub['pages'][0]['raw_scan']),image_bytes(pg))
        self.assertEqual(len(project['records']),3)

    def test_stopped_or_reordered_has_no_grades(self):
        for stop in (False,True):
            def scanner(*args,**kwargs):
                pages=self.feeder(*args,**kwargs)
                if stop:self.tasks.cancel.set()
                return pages[::-1]
            self.capture.side_effect=scanner
            with self.assertRaises(ValueError):
                self.start()
            for key in ('submissions','runs','batches'):
                self.assertEqual(self.s.project.get(key,[]),[])
            self.assertTrue(self.s.project.get('records'))

    def test_failing_model_or_invalid_sheet_retains_scans(self):
        self.pages[1]['scan_policy']='rescan'
        def grade(*args,**kw):
            self.started.set()
            raise ValueError('offline')
        self.grade.side_effect=grade
        result=self.start()
        self.assertEqual(self.grade.call_count,2)
        self.assertEqual(result['failed'],3)
        self.assertEqual(len(self.s.project['submissions']),3)
        self.assertFalse(self.s.project['runs'])

    def test_no_implicit_billing(self):
        with self.assertRaises(ValueError):
            self.start(confirmed=False)
        self.s.project['pending_scan']={'fronts':self.pages[:1]}
        with self.assertRaises(ValueError):
            self.start()
        self.capture.assert_not_called()
        self.grade.assert_not_called()

    def test_faint_card_never_reaches_model_even_after_save(self):
        self.s.project['card_mode']=True
        pg=dict(self.s.project['blank'][0],scan_policy='normal')
        self.capture.side_effect=lambda *a,**kw:[pg]
        result=self.start()
        self.grade.assert_not_called()
        self.assertIn('001',result['summary_message'])
        sub=load_project(self.s.path)['submissions'][0]
        self.assertFalse(sub['paper_confirmed'])
        self.assertIn('过浅',scan_problem(sub['pages']))

    def test_explicit_budget_and_shared_cancellation(self):
        self.connections.return_value[0].update(_auto_max_calls=False,max_calls=1)
        self.start()
        cfg=self.grade.call_args_list[0].args[0]
        self.assertNotIn('scan_call_limit',cfg['_meter'])
        reviewer=shared_reviewer(cfg,dict(model='offline2',key='fake'))
        self.assertIs(reviewer['_cancel_event'],cfg['_cancel_event'])
        self.tasks.cancel.set()
        with self.assertRaises(SpendingStop):
            guarded_call(reviewer,'test',[],lambda *a:self.fail('取消后不得新发请求'))

    def test_automatic_budget_is_shared_with_early_worker(self):
        self.start()
        cfg=self.grade.call_args_list[0].args[0]
        self.assertEqual(cfg['_meter']['scan_call_limit'],cfg['max_calls']*3)
        cfg['_meter']['calls']=cfg['max_calls']
        result,_=guarded_call(cfg,'test',[],lambda *a:('ok',{'usage':{}}))
        self.assertEqual(result,'ok')

    def test_cancel_during_commit_keeps_success_status(self):
        stopped=TaskStop()
        self.assertTrue(stopped.request())
        self.assertFalse(stopped.begin_save())
        manager=TaskManager()
        self.addCleanup(manager._pool.shutdown)
        saving=Event()
        release=Event()
        def job(report,stop):
            self.assertTrue(stop.begin_save())
            saving.set()
            release.wait(4)
            return {'saved':True}
        tid=manager.submit('grade',job)['id']
        try:
            self.assertTrue(saving.wait(4))
            self.assertNotEqual(manager.cancel(tid)['message'],'正在取消…')
        finally:
            release.set()
        list(manager.iter_events(tid))
        self.assertEqual(manager.cancel(tid)['status'],'done')

    def test_save_failure_rolls_back_and_thumbnails_are_small(self):
        self.capture.side_effect=lambda settings,*a,**k:(settings['_notify_pages'](self.pages) or self.pages)
        with patch.object(self.s,'checkpoint',side_effect=OSError('磁盘写入失败')), self.assertRaises(OSError):
            wf.import_pending_pages(self.s,side='fronts',paths=[],scan=True,scan_mode='feeder')
        self.assertFalse(self.s.project.get('pending_scan'))
        wf.import_pending_pages(self.s,side='fronts',paths=[],scan=True,scan_mode='feeder')
        raw,_=wf.read_extra_media(self.s,'pending_front',0)
        self.assertEqual(raw,image_bytes(self.pages[0]))
        thumb,mime=wf.scan_thumbnail(raw)
        self.assertEqual(mime,'image/jpeg')
        self.assertLessEqual(max(Image.open(io.BytesIO(thumb)).size),320)
        self.assertEqual(len(load_project(self.s.path)['pending_scan']['fronts']),3)
