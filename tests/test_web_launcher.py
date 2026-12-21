from contextlib import contextmanager
import gc
import io
import json
import os
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib import error as urlerror, request as urlrequest

import uvicorn

from core import app_log, native_dialog
from server.app import create_app
import web_launcher


def _http_request(base_url, path, *, method='GET', headers=None, body=None):
    req_headers = dict(headers or {})
    data = None
    if body is not None:
        req_headers['Content-Type'] = 'application/json'
        data = json.dumps(body, ensure_ascii=False).encode('utf-8')
    req = urlrequest.Request(base_url + path, data=data, headers=req_headers, method=method)
    try:
        with urlrequest.urlopen(req, timeout=5) as resp:
            return resp.status, resp.read().decode('utf-8')
    except urlerror.HTTPError as exc:
        return exc.code, exc.read().decode('utf-8')


@contextmanager
def _live_server(app):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(('127.0.0.1', 0))
    sock.listen(32)
    port = sock.getsockname()[1]
    base_url = f'http://127.0.0.1:{port}'
    server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=port, log_level='error', access_log=False))
    thread = threading.Thread(target=server.run, kwargs={'sockets': [sock]}, daemon=True)
    gc.collect()
    thread.start()
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                status, text = _http_request(base_url, '/api/health')
                if status == 200 and json.loads(text).get('ok'):
                    break
            except OSError:
                time.sleep(0.05)
        else:
            raise RuntimeError('Local test backend failed to start')
        yield base_url
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        sock.close()


class WebLauncherAndDialogTests(unittest.TestCase):
    def tearDown(self):
        app_log.close_logging()

    def test_desktop_origins_can_reach_authenticated_backend(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.addCleanup(app_log.close_logging)
        with patch.dict(os.environ, {'GRADEDESK_LOG_DIR': tmp}):
            token = 'desktop-test-session'
            app = create_app(data_dir=Path(tmp) / 'data', token=token)
            with _live_server(app) as base_url:
                url = base_url + '/api/system/info'
                for origin in ('tauri://localhost', 'http://tauri.localhost', 'https://tauri.localhost',
                               'http://127.0.0.1:1420'):
                    with self.subTest(origin=origin):
                        preflight = urlrequest.Request(url, method='OPTIONS', headers={
                            'Origin': origin, 'Access-Control-Request-Method': 'GET',
                            'Access-Control-Request-Headers': 'authorization',
                        })
                        with urlrequest.urlopen(preflight, timeout=5) as response:
                            self.assertEqual(response.headers['Access-Control-Allow-Origin'], origin)
                        request = urlrequest.Request(url, headers={
                            'Origin': origin, 'Authorization': f'Bearer {token}',
                        })
                        with urlrequest.urlopen(request, timeout=5) as response:
                            self.assertEqual(response.headers['Access-Control-Allow-Origin'], origin)
                            self.assertEqual(len(json.load(response)['steps']), 5)

                status, _ = _http_request(base_url, '/api/system/info', headers={'Origin': 'tauri://localhost'})
                self.assertEqual(status, 401)
                status, _ = _http_request(base_url, '/api/system/info', method='OPTIONS', headers={
                    'Origin': 'https://tauri.localhost.example.invalid', 'Access-Control-Request-Method': 'GET',
                })
                self.assertEqual(status, 400)

    def test_native_dialog_clean_extensions_and_win_filter(self):
        self.assertEqual(native_dialog._clean_extensions(['.PDF', 'png', 'PNG', '../bad', 'jpg']), ['pdf', 'png', 'jpg'])
        flt = native_dialog._win_filter('选择试卷', ['pdf', 'png'])
        self.assertEqual(flt, '选择试卷 (*.pdf;*.png)|*.pdf;*.png|所有文件 (*.*)|*.*')

    def test_native_dialog_macos_cancel_returns_none_or_empty(self):
        cancelled = subprocess.CompletedProcess(args=['osascript'], returncode=1, stdout='', stderr='User canceled. (-128)')
        with patch('core.native_dialog.is_macos', return_value=True), \
             patch('core.native_dialog.subprocess.run', return_value=cancelled):
            self.assertIsNone(native_dialog.pick_path('file', title='打开', extensions=['json']))
            self.assertEqual(native_dialog.pick_path('multiple', title='导入', extensions=['pdf']), [])

        ok = subprocess.CompletedProcess(args=['osascript'], returncode=0, stdout='/tmp/a.pdf\n/tmp/b.pdf\n', stderr='')
        with patch('core.native_dialog.is_macos', return_value=True), \
             patch('core.native_dialog.subprocess.run', return_value=ok):
            self.assertEqual(native_dialog.pick_path('multiple', title='导入', extensions=['pdf']), ['/tmp/a.pdf', '/tmp/b.pdf'])

    def test_native_dialog_windows_file_selection_via_powershell(self):
        ok = subprocess.CompletedProcess(args=['powershell'], returncode=0, stdout='C:\\work\\test.gradedesk.json\n', stderr='')
        with patch('core.native_dialog.is_macos', return_value=False), \
             patch('core.native_dialog.is_windows', return_value=True), \
             patch('core.native_dialog.subprocess.run', return_value=ok) as mocked:
            picked = native_dialog.pick_path('save', title='保存项目', extensions=['json'], default_name='demo.json')
        self.assertEqual(picked, 'C:\\work\\test.gradedesk.json')
        env = mocked.call_args.kwargs['env']
        self.assertEqual(env['GD_DLG_KIND'], 'save')
        self.assertEqual(env['GD_DLG_DEFAULT'], 'demo.json')

    def test_api_pick_path_shutdown_and_static_ui_mount(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dist = root / 'dist'
            dist.mkdir()
            (dist / 'index.html').write_text('<!doctype html><div id="root"></div>', encoding='utf-8')
            shutdown_called = []

            with patch.dict(os.environ, {'GRADEDESK_LOG_DIR': str(root / 'logs')}):
                app = create_app(
                    data_dir=root / 'data',
                    token='tok-web-test-12345',
                    static_dir=dist,
                    on_shutdown_request=lambda: shutdown_called.append(True),
                )
                with _live_server(app) as base_url:
                    # Static UI root is public (no auth header needed)
                    ui_code, ui_text = _http_request(base_url, '/')
                    self.assertEqual(ui_code, 200)
                    self.assertIn('<div id="root">', ui_text)

                    # API routes still strictly require Bearer token
                    unauth_code, _ = _http_request(
                        base_url, '/api/system/pick-path', method='POST', body={'kind': 'file'}
                    )
                    self.assertEqual(unauth_code, 401)

                    auth = {'Authorization': 'Bearer tok-web-test-12345'}
                    with patch('server.app.native_pick_path', return_value=['/tmp/1.pdf', '/tmp/2.pdf']):
                        pick_code, pick_text = _http_request(
                            base_url,
                            '/api/system/pick-path',
                            method='POST',
                            headers=auth,
                            body={'kind': 'multiple', 'title': '导入', 'extensions': ['pdf']},
                        )
                    self.assertEqual(pick_code, 200)
                    self.assertEqual(json.loads(pick_text), {'paths': ['/tmp/1.pdf', '/tmp/2.pdf'], 'cancelled': False})

                    with patch('server.app.threading.Timer') as timer_cls:
                        stop_code, _ = _http_request(base_url, '/api/system/shutdown', method='POST', headers=auth)
                    self.assertEqual(stop_code, 200)
                    timer_cls.assert_called_once()
                    # Trigger scheduled callback synchronously to verify wiring
                    timer_cls.call_args.args[1]()
                    self.assertEqual(shutdown_called, [True])
                app_log.close_logging()

    def test_web_launcher_startup_check_runs_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            dist = Path(tmp) / 'dist'
            dist.mkdir()
            (dist / 'index.html').write_text('<!doctype html><div id="root"></div>', encoding='utf-8')
            with patch.dict(os.environ, {'GRADEDESK_LOG_DIR': str(Path(tmp) / 'logs')}):
                rc = web_launcher.run_startup_check(dist)
            self.assertEqual(rc, 0)

    def test_safe_print_handles_cp1252_and_none_stdout(self):
        raw = io.BytesIO()
        cp1252_stream = io.TextIOWrapper(raw, encoding='cp1252')
        with patch.object(web_launcher.sys, 'stdout', cp1252_stream):
            web_launcher._safe_print('GradeDesk 自检通过 OK')
        cp1252_stream.flush()
        self.assertIn(b'GradeDesk', raw.getvalue())
        self.assertIn(b'OK', raw.getvalue())

        with patch.object(web_launcher.sys, 'stdout', None):
            web_launcher._safe_print('windowed-mode-no-console')


if __name__ == '__main__':
    unittest.main()
