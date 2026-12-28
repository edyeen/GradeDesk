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

    def test_configuration_and_progress_have_separate_clocks(self):
        self.frames('@HWStateInfo@0', '@HWNum@0', 450, '@HWNum@1', 350, '@HWNum@2',
                    320, self.image, 320, self.data, '@HWStateInfo@-1')
        self.assertEqual(len(self.scan()), 2)
        self.assertIn('等待汉王 TWAIN', self.progress[0])
        self.assertIn('990.0 秒', self.progress[-1])
        self.assertIn('450.00 first', self.log())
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
        self.frames(3601, '@HWStateInfo@5')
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

    def test_no_file_and_no_ack_during_configuration(self):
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
        from server.app import StackImportBody, create_app
        with patch('server.app.configure_logging'):
            app = create_app(data_dir=self.root/'session')
        self.addCleanup(app.state.tasks.shutdown)
        session = app.state.session
        session.local_preferences.devices['scanner_profile'] = web.DRIVER_UI
        session.project.setdefault('settings', {})['paper'] = self.paper
        routes = {r.path: r.endpoint for r in app.routes if hasattr(r, 'endpoint')}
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
