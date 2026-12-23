"""Offline TLS regression with a temporary trust root and a loopback model."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import base64
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import tempfile
from threading import Thread
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import URLError

from core import engine, model_registry, model_tls
from scripts.mac_ca_samples import sample


class ModelHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def reply(self, data):
        raw = json.dumps(data).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self.server.paths.append(self.path)
        if self.server.redirect:
            self.send_response(302)
            self.send_header('Location', '/other')
            self.end_headers()
            return
        self.reply({'data': [{'id': 'test-vision'}]})

    def do_POST(self):
        self.server.paths.append(self.path)
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        if ':generateContent' in self.path:
            data = {'items': [dict(id='Q1', transcription='42', is_blank=False, uncertain=False)]}
            self.reply({'candidates': [{'content': {'parts': [{'text': json.dumps(data)}]}}]})
            return
        if self.path.endswith('/messages'):
            data = {'items': [dict(id='Q1', verdict='correct', reason='42')]}
            self.reply({'content': [{'type': 'text', 'text': json.dumps(data)}]})
            return
        self.server.saw_image = 'data:image/' in str(body['messages'])
        if '五位数字' in str(body['messages']):
            answer = {'digits': '58241'}
        else:
            answer = {'questions': [dict(id='Q1', page=1, prompt='19+23', answer='42',
                                         label='1', type='填空', rubric='', needs_context=False)]}
        self.reply({'choices': [{'message': {'content': json.dumps(answer)}, 'finish_reason': 'stop'}]})


class FrozenMac(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name) / '纸羽 临时目录' / '_internal'
        self.pem = self.root / 'certifi' / 'cacert.pem'
        self.pem.parent.mkdir(parents=True)
        runtime = SimpleNamespace(platform='darwin', frozen=True, _MEIPASS=str(self.root))
        self.enterContext(patch.object(model_tls, 'sys', runtime))
        self.enterContext(patch.dict(os.environ, {'NO_PROXY': '*'}))
        for key in ('SSL_CERT_FILE', 'SSL_CERT_DIR', 'SSLKEYLOGFILE'):
            os.environ.pop(key, None)
        self.addCleanup(model_tls._mac_context.cache_clear)


class TrustSelection(FrozenMac):
    def test_non_frozen_and_other_systems_leave_urllib_defaults(self):
        for os_name, frozen in [('darwin', False), ('win32', True), ('linux', True)]:
            with patch.object(model_tls, 'sys', SimpleNamespace(platform=os_name, frozen=frozen)):
                self.assertEqual(model_tls._context(), (None, ''))

    def test_broken_bundle_is_visible_and_does_not_send(self):
        for contents in (None, 'not a certificate'):
            if contents:
                self.pem.write_text(contents)
            with patch('urllib.request.build_opener') as builder:
                self.assertIn('内置证书加载失败', model_tls.model_ca_status())
                with self.assertRaisesRegex(ValueError, '内置证书加载失败'):
                    model_registry.discover_vendor_models(vendor_id='custom',
                        url='https://unit.invalid/v1', key='local-test')
                builder.assert_not_called()

    def test_tls_hints_do_not_echo_paths_tokens_or_confuse_timeouts(self):
        exc = ssl.SSLCertVerificationError('private-path private-token')
        for error in (exc, URLError(exc)):
            message = model_tls.tls_hint(error)
            self.assertIn('证书', message)
            self.assertNotIn('private', message)
        self.assertEqual(model_tls.tls_hint(URLError(TimeoutError())), '')

    def test_direct_certificate_errors_are_not_json_errors(self):
        import certifi
        shutil.copyfile(certifi.where(), self.pem)
        with patch('core.model_tls.urllib.request.build_opener') as builder:
            builder.return_value.open.side_effect = ssl.SSLCertVerificationError('private-token')
            for protocol in ('openai', 'gemini', 'anthropic'):
                config = dict(url='https://unit.invalid/v1', model='test', key='local-test', protocol=protocol)
                _, record = engine._call_model_network(config, '测试', [])
                self.assertEqual(record['transport_failure'], '证书/TLS连接失败')
                self.assertIn('无法验证', record['error'])
                self.assertNotIn('private', record['error'])


@unittest.skipUnless(shutil.which('openssl'), '回环 TLS 测试需要 OpenSSL')
class LoopbackTLS(FrozenMac):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        base = Path(tmp.name)
        (base / 'test.cnf').write_text(
            '[req]\nprompt=no\ndistinguished_name=dn\nx509_extensions=extensions\n'
            '[dn]\nCN=localhost-test\n[extensions]\nsubjectAltName=IP:127.0.0.1\n'
            'basicConstraints=critical,CA:true\n', encoding='ascii')
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                        '-config', 'test.cnf', '-keyout', 'key.pem', '-out', 'test.pem'],
                       cwd=base, capture_output=True, check=True, timeout=20)
        cls.cert = base / 'test.pem'
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cls.cert, base / 'key.pem')
        cls.http = ThreadingHTTPServer(('127.0.0.1', 0), ModelHandler)
        cls.addClassCleanup(cls.http.server_close)
        cls.http.socket = context.wrap_socket(cls.http.socket, server_side=True)
        worker = Thread(target=cls.http.serve_forever, args=(0.03,), daemon=True)
        worker.start()
        cls.addClassCleanup(worker.join)
        cls.addClassCleanup(cls.http.shutdown)

    def setUp(self):
        super().setUp()
        shutil.copyfile(self.cert, self.pem)
        self.http.paths = []
        self.http.redirect = False
        self.options = dict(vendor_id='dashscope', url=f'https://127.0.0.1:{self.http.server_port}/v1',
                            key='local-test')

    def test_models_digits_questions_transcription_and_grading(self):
        ctx, status = model_tls._context()
        self.assertEqual(status, '模型连接使用内置证书')
        self.assertTrue(ctx.check_hostname)
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertEqual(model_registry.discover_vendor_models(**self.options)['models'], ['test-vision'])
        with patch('secrets.randbelow', return_value=48241):
            result = model_registry.probe_vendor_connection(**self.options, model='test-vision', vision='yes')
        self.assertTrue(result['ok'], result)
        self.assertTrue(self.http.saw_image)
        config = dict(self.options, provider='百炼', model='test-vision', stream=False)
        blank, submission = [dict(name='匿名样题', image=base64.b64encode(sample(i)).decode())
                             for i in (False, True)]
        raw, record = engine.call_model(config, '识题', [blank])
        questions = engine.validate_questions(engine.parse_json(raw, record), 1)['questions']
        config.update(protocol='gemini', model='gemini-2.5-flash',
                      _text_grader=dict(self.options, provider='Anthropic', protocol='anthropic',
                                        model='claude-sonnet-4', stream=False))
        self.assertEqual(engine.grade(config, questions, [submission])[0]['verdict'], 'correct')
        self.assertEqual(len(self.http.paths), 5)
        self.assertNotIn('SSL_CERT_FILE', os.environ)

    def test_valid_custom_file_has_priority_and_is_preserved(self):
        self.pem.unlink()
        os.environ['SSL_CERT_FILE'] = str(self.cert)
        self.assertIn('自定义', model_tls.model_ca_status())
        self.assertTrue(model_registry.discover_vendor_models(**self.options)['ok'])
        self.assertEqual(os.environ['SSL_CERT_FILE'], str(self.cert))

    def test_custom_ca_directory_remains_usable(self):
        import certifi
        shutil.copyfile(certifi.where(), self.pem)
        # Use an ASCII OpenSSL hash directory even on Windows, while the
        # bundled CA file stays under a Unicode path with spaces.
        folder = self.cert.parent / 'school'
        folder.mkdir()
        subject = subprocess.check_output(['openssl', 'x509', '-in', self.cert.name, '-noout',
                                           '-subject_hash'], cwd=self.cert.parent, text=True).strip()
        shutil.copyfile(self.cert, folder / (subject + '.0'))
        os.environ['SSL_CERT_DIR'] = str(folder)
        self.assertIn('自定义证书目录', model_tls.model_ca_status())
        self.assertTrue(model_registry.discover_vendor_models(**self.options)['ok'])

    def test_stale_overrides_use_bundle_without_rewriting_environment(self):
        invalid = self.root / 'old.pem'
        for content in (None, 'empty'):
            if content:
                invalid.write_text(content)
            os.environ['SSL_CERT_FILE'] = str(invalid)
            model_tls._mac_context.cache_clear()
            self.assertIn('无效', model_tls.model_ca_status())
            self.assertTrue(model_registry.discover_vendor_models(**self.options)['ok'])
            self.assertEqual(os.environ['SSL_CERT_FILE'], str(invalid))

    def test_wrong_host_and_untrusted_ca_block_both_list_and_probe(self):
        import certifi
        for mismatch in (True, False):
            options = dict(self.options)
            if mismatch:
                options['url'] = options['url'].replace('127.0.0.1', 'localhost')
            else:
                os.environ['SSL_CERT_FILE'] = certifi.where()
            with self.assertRaisesRegex(ValueError, '证书'):
                model_registry.discover_vendor_models(**options)
            for vision in ['yes', 'no']:
                result = model_registry.probe_vendor_connection(**options, model='test-vision', vision=vision)
                self.assertFalse(result['ok'])
                self.assertIn('证书', result['message'])
                self.assertNotIn('超时', result['message'])
        self.assertEqual(self.http.paths, [])

    def test_credentials_are_not_redirected(self):
        self.http.redirect = True
        with self.assertRaisesRegex(ValueError, '302'):
            model_registry.discover_vendor_models(**self.options)
        self.assertEqual(self.http.paths, ['/v1/models'])
