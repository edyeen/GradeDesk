"""Exercise custom gateways over loopback without credentials or paid requests."""
import io
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
import unittest
from unittest.mock import patch

from core.engine import call_model, parse_json
from core.model_registry import (
    build_hub_answer_config, build_hub_grade_connections, default_hub_config,
    discover_vendor_models, probe_vendor_connection, summarize_hub_routes,
)
from core.version import APP_VERSION


class GatewayHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def reply(self, status, data):
        raw = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'text/plain' if isinstance(data, bytes) else 'application/json')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def allowed(self):
        self.server.calls.append((self.command, self.path))
        if self.headers.get('User-Agent') != f'GradeDesk/{APP_VERSION}' or self.server.blocked:
            self.reply(403, b'error code: 1010\nprivate response text')
            return False
        if self.headers.get('Authorization') != 'Bearer unit-key':
            self.reply(401, {'message': 'private response text'})
            return False
        return True

    def do_GET(self):
        if self.allowed():
            self.reply(200, self.server.catalog)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        if not self.allowed():
            return
        if body.get('model') != 'relay-vision':
            return self.reply(400, {})
        answer = {'digits': '58241'} if 'image_url' in str(body['messages']) else {'sum': 42}
        self.reply(200, {'choices': [{'message': {'content': json.dumps(answer)}, 'finish_reason': 'stop'}]})


class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.http = ThreadingHTTPServer(('127.0.0.1', 0), GatewayHandler)
        self.addCleanup(self.http.server_close)
        self.http.blocked = False
        self.http.calls = []
        self.http.catalog = {'object': 'list', 'data': [{'id': 'relay-vision'}]}
        thread = Thread(target=self.http.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.http.shutdown)
        self.origin = f'http://127.0.0.1:{self.http.server_port}'
        self.config = dict(vendor_id='custom', url=self.origin, key='unit-key', protocol='openai')

    def test_domain_only_discovery_and_probe_use_the_same_v1_api(self):
        discovery = discover_vendor_models(**self.config)
        self.assertEqual(discovery['models'], ['relay-vision'])
        with patch('secrets.randbelow', return_value=48241):
            result = probe_vendor_connection(**self.config, model=discovery['models'][0])
        self.assertTrue(result['ok'], result['message'])
        self.assertEqual(self.http.calls, [('GET', '/v1/models'), ('POST', '/v1/chat/completions')])

    def test_gateway_selected_as_primary_explains_a_missing_pinned_provider(self):
        hub = default_hub_config()
        hub.update(enabled=True, active_vendor='custom', preset='custom_stages')
        hub['vendors']['custom'].update(url=self.origin, key='unit-key', model='relay-vision')
        hub['stages']['primary'].update(vendor='dashscope', model='old-model')
        summary = summarize_hub_routes(hub)
        self.assertFalse(summary['configured'])
        self.assertTrue(any('初读' in warning and '百炼' in warning for warning in summary['warnings']))
        hub['preset'] = 'single_direct'
        self.assertFalse(summarize_hub_routes(hub)['warnings'])

    def test_single_gateway_ignores_pinned_slots_when_analyzing_and_grading(self):
        hub = default_hub_config()
        hub.update(enabled=True, active_vendor='custom', preset='single_direct')
        hub['vendors']['custom'].update(url=self.origin + '/', key='unit-key', model='relay-vision')
        hub['stages']['primary'].update(vendor='dashscope', model='different-model')
        self.assertTrue(summarize_hub_routes(hub)['configured'])
        first = build_hub_answer_config(hub, {})
        grader, reviewer, _ = build_hub_grade_connections(hub, {}, 'precise')
        self.assertIsNone(reviewer)
        for cfg in (first, grader):
            self.assertEqual(cfg['vendor_id'], 'custom')
            self.assertEqual(parse_json(*call_model(cfg, 'test', [])), {'sum': 42})
        self.assertEqual(self.http.calls, [('POST', '/v1/chat/completions')] * 2)

    def test_second_gateway_keeps_explicit_prefix_without_repeating_endpoint(self):
        for suffix in ('/', '/chat/completions/', '/models'):
            config = dict(self.config, vendor_id='custom_secondary', url=self.origin + '/tenant/api/v2' + suffix)
            self.assertEqual(discover_vendor_models(**config)['count'], 1)
            self.assertTrue(probe_vendor_connection(**config, model='relay-vision', vision='no')['ok'])
        self.assertEqual(self.http.calls, [('GET', '/tenant/api/v2/models'), ('POST', '/tenant/api/v2/chat/completions')] * 3)

    def test_gateway_block_is_distinct_from_a_rejected_key_and_does_not_echo_body(self):
        for blocked, code in ((True, 'Cloudflare 1010'), (False, '401')):
            self.http.blocked = blocked
            config = dict(self.config, key='unit-invalid', url=self.origin + '/v1')
            with self.assertRaisesRegex(ValueError, code) as exc:
                discover_vendor_models(**config)
            self.assertNotIn('private response text', str(exc.exception))
            for mode in ('yes', 'no'):
                probe = probe_vendor_connection(**config, model='relay-vision', vision=mode)
                self.assertFalse(probe['ok'])
                self.assertIn(code, probe['message'])
                self.assertNotIn('private response text', probe['message'])
        self.assertEqual(len(self.http.calls), 6)

    def test_long_catalog_does_not_hide_an_available_model_or_duplicate_it(self):
        self.http.catalog = {'data': [{'id': f'm{i}'} for i in range(200)] + ['relay-vision', {'id': 'relay-vision'}]}
        result = discover_vendor_models(**self.config, current_model='relay-vision')
        self.assertTrue(result['current_model_available'])
        self.assertEqual(result['models'][-1], 'relay-vision')
        self.assertEqual(len(result['models']), result['count'])
        self.assertEqual(result['count'], 201)

    def test_opencode_go_inference_sends_a_generated_session_header(self):
        from core.dual_review import shared_reviewer
        from core.model_registry import model_api_request, opencode_session_id
        from core.spending import init_request_runtime

        response = io.BytesIO(json.dumps({'choices': [{'message': {'content': '{"digits": "58241"}'},
                                                        'finish_reason': 'stop'}]}).encode())
        response.status = 200
        response.headers = {'Content-Type': 'application/json'}
        config = dict(vendor_id='custom', url='https://opencode.ai/inference/go/openai/v1',
                      key='unit-key', protocol='openai')
        with patch('core.engine.urllib.request.build_opener') as opener, \
             patch('secrets.randbelow', return_value=48241):
            opener.return_value.open.return_value = response
            result = probe_vendor_connection(**config, model='relay-vision', vision='yes')
            req = opener.return_value.open.call_args.args[0]
        self.assertTrue(result['ok'], result['message'])
        self.assertTrue(result['vision_tested'])
        self.assertIn('image_url', req.data.decode())
        session_id = req.get_header('X-opencode-session')
        self.assertRegex(session_id or '', r'^ses_[0-9a-f]{32}$')

        task = {'url': 'https://opencode.ai/inference/go/openai/v1'}
        init_request_runtime(task)
        self.assertRegex(task['_opencode_session'], r'^ses_[0-9a-f]{32}$')
        self.assertEqual(opencode_session_id(task), task['_opencode_session'])
        reviewer = shared_reviewer(task, {'url': task['url'], 'model': 'review-model'})
        reviewer_req = model_api_request(
            task['url'] + '/chat/completions', {}, session_id=reviewer['_opencode_session'])
        self.assertEqual(reviewer_req.get_header('X-opencode-session'), task['_opencode_session'])

        mixed_task = {'url': 'https://gateway.invalid/v1'}
        init_request_runtime(mixed_task)
        mixed_reviewer = shared_reviewer(
            mixed_task, {'url': 'https://opencode.ai/inference/go/openai/v1', 'model': 'review-model'})
        self.assertRegex(mixed_task['_opencode_session'], r'^ses_[0-9a-f]{32}$')
        self.assertEqual(mixed_reviewer['_opencode_session'], mixed_task['_opencode_session'])
        self.assertEqual(req.full_url, 'https://opencode.ai/inference/go/openai/v1/chat/completions')

    def test_non_opencode_and_model_discovery_requests_do_not_get_session_header(self):
        from core.model_registry import model_api_request

        ordinary = model_api_request('https://gateway.invalid/v1/chat/completions', {})
        discovery = model_api_request('https://opencode.ai/inference/go/openai/v1/models', {})
        self.assertIsNone(ordinary.get_header('X-opencode-session'))
        self.assertIsNone(discovery.get_header('X-opencode-session'))
