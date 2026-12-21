from contextlib import contextmanager
import gc
import json
import logging
import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib import error as urlerror, request as urlrequest

import uvicorn

from core import app_log
from server.app import create_app
from server.tasks import TaskManager


def _http_json(base_url, path, *, method='GET', headers=None, body=None):
    req_headers = dict(headers or {})
    data = None
    if body is not None:
        req_headers['Content-Type'] = 'application/json'
        data = json.dumps(body, ensure_ascii=False).encode('utf-8')
    req = urlrequest.Request(base_url + path, data=data, headers=req_headers, method=method)
    try:
        with urlrequest.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode('utf-8'))
    except urlerror.HTTPError as exc:
        payload = exc.read().decode('utf-8')
        return exc.code, json.loads(payload) if payload else {}


@contextmanager
def _live_server(app):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(('127.0.0.1', 0))
    sock.listen(32)
    port = sock.getsockname()[1]
    base_url = f'http://127.0.0.1:{port}'
    server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=port, log_config=None, log_level='error', access_log=False))
    thread = threading.Thread(target=server.run, kwargs={'sockets': [sock]}, daemon=True)
    gc.collect()
    thread.start()
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                status, data = _http_json(base_url, '/api/health')
                if status == 200 and data.get('ok'):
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


class AppLogTests(unittest.TestCase):
    def tearDown(self):
        app_log.close_logging()

    def test_redact_text_masks_tokens_keys_and_home_path(self):
        home = str(Path.home())
        app_log.register_secret('sess_tok_987654321')
        sample = (
            f'Authorization: Bearer my_secret_bearer_token_123 '
            f'url=http://127.0.0.1:8000/api/media/0?token=abcdef123456 '
            f'openai=sk-proj-ABCDEF1234567890 '
            f'gemini=AIzaSyA1234567890abcdefghijk '
            f'session=sess_tok_987654321 '
            f'path={home}/Documents/exam.pdf'
        )
        clean = app_log.redact_text(sample)
        for forbidden in (
            'my_secret_bearer_token_123',
            'abcdef123456',
            'sk-proj-ABCDEF1234567890',
            'AIzaSyA1234567890abcdefghijk',
            'sess_tok_987654321',
            home,
        ):
            self.assertNotIn(forbidden, clean)
        self.assertIn('[REDACTED]', clean)
        self.assertIn('~/Documents/exam.pdf', clean)

    def test_format_exception_safe_uses_basenames_and_redacts_secrets(self):
        try:
            try:
                raise ValueError('bad key sk-secret1234567890abcde')
            except ValueError as inner:
                raise RuntimeError('outer failed with Bearer secret_token_xyz99') from inner
        except RuntimeError as exc:
            summary = app_log.format_exception_safe(exc)

        self.assertIn('test_app_log.py:', summary)
        self.assertIn('caused by:', summary)
        self.assertNotIn('sk-secret1234567890abcde', summary)
        self.assertNotIn('secret_token_xyz99', summary)
        self.assertNotIn(str(Path(__file__).parent), summary)

    def test_private_input_never_enters_an_exception_report(self):
        private = '示例班级/示例作答_测试卷.pdf'
        try:
            try:
                raise FileNotFoundError(private)
            except FileNotFoundError as cause:
                raise ValueError('无法导入 ' + private) from cause
        except ValueError as exc:
            summary = app_log.format_exception_safe(exc)
        self.assertIn('ValueError', summary)
        self.assertIn('FileNotFoundError', summary)
        self.assertIn('test_app_log.py:', summary)
        self.assertNotIn('示例作答', summary)

    def test_redaction_handles_quoted_fields_and_launch_fragment(self):
        sample = """{"api_key": "sample-key", 'access_token': 'sample-token'} /#local=sample-session"""
        self.assertNotIn('sample-', app_log.redact_text(sample))

    def test_service_and_app_rotate_the_same_log(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.addCleanup(app_log.close_logging)
        with patch.dict(os.environ, {'GRADEDESK_LOG_DIR': tmp}), patch.object(app_log, 'MAX_LOG_BYTES', 480):
            logger = app_log.configure_logging()
            service_log = logging.getLogger('uvicorn.error')
            self.assertIn(logger.handlers[0], service_log.handlers)
            for i in range(12):
                logger.warning('模拟任务 %d', i)
                service_log.error('模拟服务 %d', i)
            self.assertTrue((Path(tmp) / 'backend.log.1').is_file())
            tail = (Path(tmp) / 'backend.log').read_text('utf-8')
            self.assertIn('模拟服务 11', tail)

    def test_configure_logging_and_diagnostic_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_root = Path(tmp) / 'logs'
            with patch.dict(os.environ, {'GRADEDESK_LOG_DIR': str(log_root)}):
                app_log.configure_logging('backend', secret_tokens=('tok_live_secret_99',))
                logger = app_log.get_logger('test.module')
                logger.info('normal start token=tok_live_secret_99')
                (log_root / 'launcher.log').write_text(
                    '2026-12-21 08:00:00Z [INFO] tauri.launcher: 握手成功 Bearer abcdef123456789\n',
                    encoding='utf-8',
                )
                recent = app_log.read_recent_logs(50)
                report = app_log.build_diagnostic_report({'测试项': '正常'}, max_lines=50)
                app_log.close_logging()

            self.assertEqual(Path(recent['log_dir']), log_root)
            backend_text = '\n'.join(recent['entries']['backend'])
            launcher_text = '\n'.join(recent['entries']['launcher'])
            self.assertIn('normal start token=[REDACTED]', backend_text)
            self.assertNotIn('tok_live_secret_99', backend_text)
            self.assertIn('Bearer [REDACTED]', launcher_text)
            self.assertNotIn('abcdef123456789', launcher_text)
            self.assertIn('纸羽 GradeDesk 脱敏运行诊断报告', report)
            self.assertIn('测试项：正常', report)
            self.assertNotIn('tok_live_secret_99', report)

    def test_task_manager_logs_redacted_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_root = Path(tmp) / 'logs'
            with patch.dict(os.environ, {'GRADEDESK_LOG_DIR': str(log_root)}):
                app_log.configure_logging('backend')
                tm = TaskManager(max_workers=1)
                try:
                    snap = tm.submit(
                        'unit_fail',
                        lambda _r, _c: (_ for _ in ()).throw(RuntimeError('boom sk-tasksecret123456789')),
                    )
                    for _ in range(50):
                        cur = tm.get(snap['id'])
                        if cur and cur['status'] == 'error':
                            break
                        time.sleep(0.02)
                finally:
                    tm.shutdown()
                    app_log.close_logging()
                content = (log_root / 'backend.log').read_text(encoding='utf-8')
            self.assertIn('后台任务失败 kind=unit_fail', content)
            self.assertNotIn('sk-tasksecret123456789', content)

    def test_http_log_endpoints_and_401_logging(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            log_root = root / 'logs'
            data_root = root / 'data'
            export_file = root / 'out' / 'diag.txt'
            token = 'server_local_token_abc123'

            with patch.dict(os.environ, {'GRADEDESK_LOG_DIR': str(log_root)}):
                app = create_app(data_dir=data_root, token=token)
                with _live_server(app) as base_url:
                    code, _ = _http_json(base_url, '/api/private-test-name')
                    self.assertEqual(code, 401)
                    # Unauthorized call is logged as 401 without leaking token
                    code401, _ = _http_json(
                        base_url,
                        '/api/system/logs',
                        headers={'Authorization': 'Bearer wrong_secret_99999'},
                    )
                    self.assertEqual(code401, 401)

                    auth = {'Authorization': f'Bearer {token}'}
                    code_logs, payload = _http_json(base_url, '/api/system/logs?lines=50', headers=auth)
                    self.assertEqual(code_logs, 200)
                    self.assertEqual(Path(payload['log_dir']), log_root)
                    joined = '\n'.join(payload['entries']['backend'])
                    self.assertIn('/api/system/logs -> 401', joined)
                    self.assertNotIn('wrong_secret_99999', joined)
                    self.assertNotIn('private-test-name', joined)
                    self.assertNotIn(token, joined)

                    code_rep, rep_payload = _http_json(base_url, '/api/system/logs/report?lines=40', headers=auth)
                    self.assertEqual(code_rep, 200)
                    self.assertIn('脱敏运行诊断报告', rep_payload['report'])

                    code_exp, _ = _http_json(
                        base_url,
                        '/api/system/logs/export',
                        method='POST',
                        headers=auth,
                        body={'path': str(export_file), 'lines': 60},
                    )
                    self.assertEqual(code_exp, 200)
                    self.assertTrue(export_file.is_file())
                    exported = export_file.read_text(encoding='utf-8-sig')
                    self.assertIn('脱敏运行诊断报告', exported)
                    self.assertNotIn(token, exported)

                    with patch('server.app.open_path') as mocked_open:
                        code_open, _ = _http_json(base_url, '/api/system/logs/open', method='POST', headers=auth)
                        self.assertEqual(code_open, 200)
                        mocked_open.assert_called_once_with(log_root)
                app_log.close_logging()


if __name__ == '__main__':
    unittest.main()
