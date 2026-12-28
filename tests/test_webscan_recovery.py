"""Virtual clock and synthetic frames only. Never connect to the scanner service."""
import base64
from contextlib import nullcontext
import io
import json
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from core import hanvon_webscan as web
from core.scan_control import ScanStopped
from server import workflow_ops as wf


class WebScanRecovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.recovery = self.root / 'GradeDesk' / 'ScanRecovery'
        self.now = 0
        self.ws = Mock()
        self.stop = threading.Event()
        self.progress = []
        self.paper = [120*25.4/300, 180*25.4/300]
        stream = io.BytesIO()
        Image.new('RGB', (120,180), 'white').save(stream, 'PNG', dpi=(300,300))
        self.data = stream.getvalue()
        self.image = '$@$' + base64.b64encode(self.data).decode()
        clock = SimpleNamespace(monotonic=lambda: self.now, strftime=time.strftime)
        for p in (patch.dict('os.environ', LOCALAPPDATA=tmp.name),
                  patch.object(web, 'time', clock),
                  patch.object(web, '_connection', return_value=nullcontext(self.ws))):
            p.start()
            self.addCleanup(p.stop)

    def frames(self, *events):
        queue = iter(('@HWDevice@'+web.TWAIN_DEVICE, *events))

        def receive(timeout):
            value = next(queue)
            if callable(value):
                return value()
            if isinstance(value, int):
                self.now += value
                raise TimeoutError
            return value

        self.ws.recv.side_effect = receive

    def scan(self, ui=True):
        return web.scan_web(self.root, self.paper, False, self.progress.append, driver_ui=ui, cancel=self.stop)

    def commands(self):
        return [json.loads(call.args[0])['command'] for call in self.ws.send.call_args_list]

    def log(self):
        return (self.recovery / 'scan_timing.log').read_text(encoding='utf8')

    def routes(self, profile=web.PROFILE, quality='driver'):
        from server.app import create_app
        with patch('server.app.configure_logging'):
            app = create_app(data_dir=self.root/'session')
        self.addCleanup(app.state.tasks.shutdown)
        session = app.state.session
        session.local_preferences.devices.update(scanner_profile=profile, hanvon_quality=quality)
        session.project.setdefault('settings', {})['paper'] = self.paper
        return session, {r.path: r.endpoint for r in app.routes if hasattr(r, 'endpoint')}

    def test_saved_driver_stack_without_ui_24_faces_keeps_originals_on_reopen(self):
        from core.project_store import load_project
        from server.app import StackImportBody
        session, routes = self.routes()
        before = dict(session.local_preferences.devices)
        images = []
        for i in range(24):
            stream = io.BytesIO()
            im = Image.new('RGB', (120,180), 'white')
            im.putpixel((5+i,9), (204,204,204))
            im.save(stream, 'PNG', dpi=(300,300))
            images.append(stream.getvalue())
        self.frames(*images, '@HWNum@12', '@HWStateInfo@-1')
        body = StackImportBody(duplex=True, scan_mode='feeder_duplex', hanvon_batch_driver=True)
        result = routes['/api/setup/import-stack'](body, 'stack')
        self.assertEqual((result['teacher_pages'],result['count']), (2,11))
        self.assertEqual(self.commands(), ['GetDeviceList','scan'])
        params = json.loads(self.ws.send.call_args.args[0])
        self.assertEqual([params[k] for k in ('showui','scannerdefaultsettings','resolution','pixeltype','duplex')],
                         [0,0,300,2,1])
        self.assertIn('start_feed 1', self.log())
        self.assertNotIn('wait_twain', self.log())
        self.assertEqual(session.local_preferences.devices, before)
        project = load_project(session.path)
        pages = project['blank'] + [p for row in project['submissions'] for p in row['pages']]
        self.assertTrue(all(p['scan_enhanced'] for p in pages))
        self.assertEqual([wf.image_bytes(p['raw_scan']) for p in pages], images)
        self.assertFalse(list(self.recovery.rglob('Page*.png')))

    def test_pending_driver_option_and_old_twain_profile_cannot_open_window(self):
        from server.app import PendingImportBody
        session, routes = self.routes(web.DRIVER_UI)
        session.project['blank'] = [{'name':'front'}, {'name':'back'}]
        for side, use_ui in [('fronts',True), ('backs',False)]:
            self.frames(*([self.image]*7), '@HWStateInfo@-1')
            opts = {'hanvon_batch_driver':True} if use_ui else {}
            body = PendingImportBody(scan=True, side=side, paths=[], scan_mode='feeder', **opts)
            routes['/api/batches/pending/import'](body, side)
            params = json.loads(self.ws.send.call_args.args[0])
            self.assertEqual((params['showui'],params['duplex']), (0,0))
            pages = session.project['pending_scan'][side]
            self.assertEqual(len(pages), 7)
            self.assertTrue(all(p['scan_enhanced'] for p in pages))
        self.assertEqual(session.local_preferences.devices['scanner_profile'], web.DRIVER_UI)
        self.assertEqual(self.commands().count('scan'), 2)

    def test_single_sided_stack_and_no_configuration(self):
        from fastapi import HTTPException
        from server.app import StackImportBody
        session, routes = self.routes('')
        with self.assertRaisesRegex(HTTPException,'设备设置'):
            routes['/api/setup/import-stack'](StackImportBody(scan_mode='feeder'), 'unset')
        self.ws.send.assert_not_called()
        session.local_preferences.devices['scanner_profile'] = web.PROFILE
        self.frames(*([self.image]*9), '@HWNum@9', '@HWStateInfo@-1')
        result = routes['/api/setup/import-stack'](StackImportBody(scan_mode='feeder'), 'simplex')
        self.assertEqual((result['teacher_pages'], result['count']), (1,8))
        params = json.loads(self.ws.send.call_args.args[0])
        self.assertEqual((params['showui'],params['duplex']), (0,0))
        self.assertEqual(session.local_preferences.devices['scanner_profile'], web.PROFILE)

    def test_fit_working_copy_after_preserving_a4_and_enhance_once(self):
        from core import scan_quality
        from core.scan_size import measurement
        def png(size):
            stream = io.BytesIO()
            Image.new('RGB',size,'white').save(stream, 'PNG', dpi=(300,300))
            return stream.getvalue()
        paper = [195,270]
        original = png((2480,3508))
        fitted = png((2303,3189))
        before = web._page(original, paper, 1)
        self.frames(original, '@HWStateInfo@-1')

        def fit(page, target):
            self.assertEqual(target, paper)
            self.assertEqual(page, before)
            self.assertEqual(next(self.recovery.rglob('Page*.png')).read_bytes(), original)
            # 即使几何处理改写传入对象，也不得污染原始纸张测量。
            page['scan_px'][0] = 0
            page.update(measurement((2303,3189), target))
            page['image'] = base64.b64encode(fitted).decode()
            return page

        settings = dict(scanner_profile=web.DRIVER_UI, hanvon_quality='driver', _hanvon_batch_driver=True)
        with patch('core.hanvon_paper.fit_hanvon_page', side_effect=fit) as adjust, \
                patch.object(scan_quality, 'enhance', wraps=scan_quality.enhance) as enhance:
            page, = web.capture_webscan(settings,self.root,paper,False,self.progress.append,self.stop)
            self.assertEqual(page['raw_scan'], before)
            self.assertEqual(wf.image_bytes(page['raw_scan']), original)
            self.assertEqual(page['scan_px'], [2303,3189])
            self.assertEqual(page['pdf_mm'], paper)
            self.assertTrue(page['scan_enhanced'])
            repeat = scan_quality.enhanced_scan(lambda *a,**kw:[page], self.root,paper,False,
                                                self.progress.append,None,self.stop)
            self.assertEqual(repeat, [page])
            self.assertEqual(adjust.call_count,1)
            self.assertEqual(enhance.call_count,1)
        self.assertEqual(self.commands(), ['GetDeviceList','scan'])
        self.assertEqual(json.loads(self.ws.send.call_args.args[0])['showui'], 0)

    def test_uncertain_edge_preserves_measurement_and_scan_policy(self):
        self.frames(self.data, self.data, '@HWStateInfo@-1')
        def uncertain(page, paper):
            page['scan_px'][0] = 0
            raise ValueError('纸边不可靠')
        with patch('core.hanvon_paper.fit_hanvon_page', side_effect=uncertain):
            pages = web.capture_webscan({},self.root,[195,270],True,self.progress.append,self.stop)
        self.assertEqual(len(pages), 2)
        for page in pages:
            self.assertEqual(page['scan_px'], [120,180])
            self.assertEqual(page['scan_policy'], 'rescan')
            self.assertEqual(page['pdf_mm'], page['raw_scan']['pdf_mm'])
            self.assertIsNot(page['scan_px'], page['raw_scan']['scan_px'])
            self.assertEqual(wf.image_bytes(page['raw_scan']), self.data)

    def test_failed_worker_does_not_abort_reception_or_remove_recovery_files(self):
        failed = threading.Event()
        def fail(*args):
            failed.set()
            raise ValueError('增强编码失败')
        def second_page():
            self.assertTrue(failed.wait(3))
            return self.data
        self.frames(self.data,second_page,*([self.data]*5),'@HWStateInfo@-1')
        with patch('core.scan_quality.enhance',side_effect=fail), self.assertRaisesRegex(ValueError,'保留了 7 面'):
            web.capture_webscan({},self.root,self.paper,False,self.progress.append,self.stop)
        self.assertEqual(self.commands(), ['GetDeviceList','scan'])
        self.assertEqual([f.read_bytes() for f in self.recovery.rglob('Page*.png')], [self.data]*7)

    def test_cancel_skips_queued_enhancement_and_publication(self):
        from core.scan_quality import enhanced_scan
        notify = Mock()
        def stop_on_first(page):
            self.stop.set()
            return page
        with patch('core.scan_quality.enhance',side_effect=stop_on_first) as enhance:
            with self.assertRaises(ScanStopped):
                enhanced_scan(lambda *a,**kw: [{'image':self.image[3:]} for _ in range(30)], self.root, self.paper, False,
                              self.progress.append, notify, self.stop)
        self.assertLessEqual(enhance.call_count, 2)
        notify.assert_not_called()

    def test_card_paper_and_teacher_template_always_use_no_ui(self):
        from server.app import SetupImportBody
        session, routes = self.routes()
        self.frames(self.image, '@HWStateInfo@-1')
        routes['/api/setup/import'](SetupImportBody(kind='blank',paths=[],scan=True,scan_mode='feeder'), 'template')
        self.assertEqual(json.loads(self.ws.send.call_args.args[0])['showui'], 0)
        self.assertTrue(session.project['blank'][0]['scan_enhanced'])
        session.project['card_mode'] = True
        self.frames(*([self.image]*6), '@HWStateInfo@-1')
        body = SetupImportBody(kind='context',paths=[],scan=True,scan_mode='feeder',card_paper='blank',answer_key=True)
        routes['/api/setup/import'](body, 'paper')
        self.assertEqual(json.loads(self.ws.send.call_args.args[0])['showui'], 0)
        self.assertEqual(len(session.project['context']), 6)
        self.assertTrue(all(p['card_paper']=='blank' for p in session.project['context']))

    def test_legacy_configuration_uses_same_feed_clock(self):
        self.frames('@HWStateInfo@0', '@HWNum@0', 300, '@HWNum@1', 350, '@HWNum@2',
                    320, self.image, 320, self.data, '@HWStateInfo@-1')
        self.assertEqual(len(self.scan()), 2)
        self.assertEqual(json.loads(self.ws.send.call_args.args[0])['showui'], 0)
        self.assertNotIn('wait_twain', self.log())
        self.assertIn('990.0 秒', self.progress[-1])
        self.assertIn('300.00 first', self.log())
        self.assertIn('complete 2', self.log())
        self.assertFalse(list(self.recovery.rglob('*.png')))

    def test_count_only_stall_cannot_publish_or_extend_indefinitely(self):
        self.frames('@HWNum@5', 300, '@HWNum@5', '@|@private-synthetic', 61, '@HWStateInfo@5')
        with self.assertRaisesRegex(ValueError, '6 分钟') as err:
            self.scan()
        self.assertIn('没有可恢复', str(err.exception))
        self.assertIn('驱动报数 5，已收到 0 面', self.progress[-1])
        self.assertIn('idle_timeout 0', self.log())
        self.assertIn('stop_ack 5', self.log())
        self.assertNotIn('private-synthetic', self.log())

    def test_total_limit_and_software_limit(self):
        self.frames(*[s for i in range(1,12) for s in (320, '@HWNum@'+str(i))], 81, '@HWStateInfo@5')
        with self.assertRaisesRegex(ValueError, '一小时'):
            self.scan()
        self.frames(361, '@HWStateInfo@5')
        with self.assertRaisesRegex(ValueError, '6 分钟'):
            self.scan(ui=False)

    def test_busy_previous_job_and_foreign_request_never_stopped(self):
        self.ws.recv.return_value = '@|@等待上次扫描结束'
        with self.assertRaisesRegex(ValueError, '滚轮.*其他扫描.*托盘.*整叠 PDF'):
            self.scan()
        self.assertEqual(self.commands(), ['GetDeviceList'])
        self.frames('{"command":"scan","device":"other"}')
        with self.assertRaisesRegex(ValueError, '其他扫描请求'):
            self.scan()
        self.assertNotIn('stopscan', self.commands())

    def test_five_images_driver_error_keeps_pages_and_state(self):
        self.frames(*([self.image]*5), '@HWStateInfo@20')
        with self.assertRaisesRegex(ValueError, '卡纸'):
            self.scan()
        self.assertIn('state 20', self.log())
        self.assertEqual(len(list(self.recovery.rglob('Page*.png'))), 5)

    def test_no_file_and_no_ack_before_first_page(self):
        def cancel():
            self.stop.set()
            raise TimeoutError

        self.frames(304, cancel, 2)
        with self.assertRaises(ScanStopped) as err:
            self.scan()
        self.assertIn('未收到驱动停止回执', str(err.exception))
        self.assertIn('没有可恢复', str(err.exception))
        self.assertNotIn('idle_timeout', self.log())
        self.assertEqual(self.commands(), ['GetDeviceList','scan','stopscan'])

    def test_disk_and_returned_images_are_kept_separate_on_idle_timeout(self):
        def disk():
            folder = Path(json.loads(self.ws.send.call_args.args[0])['storepath'])
            path = folder/'GradeDesk000000.png'
            path.write_bytes(self.data)
            return '@HWPathInfo@'+str(path)

        self.frames(disk, self.image, 10, 361, '@HWStateInfo@5')
        with self.assertRaisesRegex(ValueError, '6 分钟') as err:
            self.scan()
        self.assertIn('只选一组', str(err.exception))
        self.assertEqual(len(list(self.recovery.rglob('GradeDesk*.png'))), 1)
        self.assertEqual(len(list(self.recovery.rglob('Page*.png'))), 1)
        self.assertIn('idle_timeout 1', self.log())

    def test_manual_finish_aborts_if_more_data_arrives_before_ack(self):
        def finish():
            self.stop.finish_count = 1
            self.now += 35
            raise TimeoutError

        self.frames(self.image, finish, self.image, '@HWStateInfo@5')
        with self.assertRaisesRegex(ValueError, '页数变化'):
            self.scan()
        self.assertIn('late_data', self.log())
        self.assertEqual(self.commands().count('stopscan'), 1)

    def test_invalid_control_frame_does_not_reach_import(self):
        self.frames(b'x' * 1_000_000, '@HWStateInfo@5')
        with self.assertRaisesRegex(ValueError, '控制消息过大'):
            self.scan()
        self.assertFalse(list(self.recovery.rglob('*.png')))

    def test_cancel_during_last_large_frame_saves_but_does_not_publish(self):
        def final_image():
            self.stop.set()
            return self.image

        self.frames(final_image, b'@HWStateInfo@5')
        notify = Mock()
        with self.assertRaises(ScanStopped):
            web.scan_web(self.root, self.paper, False, self.progress.append, notify, True, self.stop)
        notify.assert_not_called()
        self.assertEqual(next(self.recovery.rglob('Page*.png')).read_bytes(), self.data)
        self.assertIn('stop_ack 5', self.log())

    def test_stack_cancel_after_five_no_ack_scoped_to_this_job(self):
        from fastapi import HTTPException
        from server.app import StackImportBody
        session, routes = self.routes(web.DRIVER_UI)
        stop = routes['/api/scan/stop']
        status = routes['/api/scan/status']

        def cancel():
            self.assertIn('5 面', status('job')['message'])
            self.assertFalse(stop('old')['active'])
            self.assertFalse(stop()['active'])
            self.assertFalse(status('job')['stopping'])
            self.assertTrue(stop('job')['active'])
            self.assertTrue(status('job')['stopping'])
            raise TimeoutError

        self.frames(*([self.image]*5), cancel, b'x' * 1_000_000, 2)
        with self.assertRaises(HTTPException) as err:
            routes['/api/setup/import-stack'](StackImportBody(scan_mode='feeder'), 'job')
        self.assertIn('未收到驱动停止回执', err.exception.detail)
        self.assertIn('保留了 5 面', err.exception.detail)
        self.assertFalse(status('job')['active'])
        self.assertFalse(session.project.get('blank') or session.project.get('batches'))
        self.assertEqual(self.commands(), ['GetDeviceList','scan','stopscan'])
        self.assertIn('start_feed 0', self.log())
        self.assertEqual(len(list(self.recovery.rglob('Page*.png'))), 5)
        for stage in ('start', 'first', 'received 5', 'user_stop', 'stop_timeout'):
            self.assertIn(stage, self.log())
        for sensitive in (str(self.root), self.image, 'storepath'):
            self.assertNotIn(sensitive, self.log())

    def test_delayed_stop_or_failed_import_retains_images(self):
        from server.session import WorkspaceSession
        session = WorkspaceSession(self.root/'session')
        session.local_preferences.devices['scanner_profile'] = web.DRIVER_UI

        def delayed(settings, paper, progress, duplex, event, **kwargs):
            result = web.scan_web(self.root, paper, duplex, progress, driver_ui=True, cancel=event)
            event.set()
            return result

        self.frames(self.data, '@HWStateInfo@-1')
        with patch('core.scan_capture.capture_scan', side_effect=delayed):
            with self.assertRaisesRegex(ValueError, '已取消') as err:
                wf.capture(session, self.paper, False)
        self.assertIn('保留了 1 面', str(err.exception))

        def reject():
            wf.capture(session, self.paper, False)
            raise ValueError('模拟导入校验失败')

        self.frames(self.data, '@HWStateInfo@-1')
        with self.assertRaisesRegex(ValueError, '模拟导入校验失败'):
            wf.run_scan_request('reject', reject)
        self.frames(self.data, '@HWStateInfo@-1')
        wf.run_scan_request('success', lambda: wf.capture(session, self.paper, False))
        self.assertEqual(len(list(self.recovery.rglob('Page*.png'))), 2)
