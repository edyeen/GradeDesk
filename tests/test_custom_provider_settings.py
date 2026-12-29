"""#44 模型设置、重开与实际分工。仅合成凭据、隔离目录，不访问模型。"""
from copy import deepcopy
import json
import os
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from server.session import WorkspaceSession
from server.workflow_ops import _answer_config, _build_grade_connections


class ProviderSettingsTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        if os.name != 'nt':
            # 其他平台不触碰登录钥匙串，Windows 使用隔离目录实测加密重开。
            stored = {}
            self.enterContext(patch('core.local_preferences.LocalPreferences.load_models',
                                    side_effect=lambda: deepcopy(stored)))
            self.enterContext(patch('core.local_preferences.LocalPreferences.save_models',
                                    side_effect=lambda profile: stored.update(deepcopy(profile))))
        self.s = WorkspaceSession(self.root)
        self.hub = self.s.get_model_settings()['hub']
        self.hub.update(enabled=True, active_vendor='custom', preset='single_direct')
        self.hub['vendors']['custom'].update(
            url='https://gateway.invalid/tenant/v1/chat/completions', key='test-secret', model='sample-vl')
        blocked = patch('core.engine._call_model_network', side_effect=AssertionError('模型设置不能发送请求'))
        self.network = blocked.start()
        self.addCleanup(blocked.stop)
        self.addCleanup(self.network.assert_not_called)

    def test_only_custom_survives_save_restart_and_limit_only_patch(self):
        body = {'hub': self.hub}
        self.assertTrue(self.s.preview_model_settings(body)['configured'])
        self.assertTrue(self.s.save_model_settings(body)['configured'])
        for change in ({'fields': {'token_limit':'45000'}}, {'timeout_seconds':'90'},
                       {'fields': {'max_output_tokens':'8192'}, 'hub':None}):
            self.assertTrue(self.s.preview_model_settings(change)['configured'])
            self.assertTrue(self.s.save_model_settings(change)['configured'])
        session = WorkspaceSession(self.root)
        settings = session.get_model_settings()
        self.assertTrue(settings['configured'])
        self.assertEqual(settings['fields']['mode_flash_key'], '')
        self.assertEqual(settings['fields']['token_limit'], '45000')
        self.assertEqual(settings['fields']['timeout_seconds'], '90')
        summary = session.state_summary()['route_summary']
        self.assertNotIn('test-secret', json.dumps(summary))
        self.assertEqual(summary['ready_vendors'], ['custom'])
        for mode in ('fast','precise'):
            grader, reviewer, _ = _build_grade_connections(session, mode)
            self.assertIsNone(reviewer)
            for cfg in (_answer_config(session), grader):
                self.assertEqual((cfg['model'],cfg['vendor_id'],cfg['protocol']), ('sample-vl','custom','openai'))
                self.assertEqual(cfg['key'],'test-secret')
                self.assertEqual(cfg['url'],self.hub['vendors']['custom']['url'])

    def test_pinned_analyzer_requires_explicit_change_no_automatic_fallback(self):
        self.hub['analyze_override'] = dict(vendor='dashscope', model='qwen3.7-plus')
        summary = self.s.preview_model_settings({'hub': self.hub})
        self.assertFalse(summary['configured'])
        self.assertEqual(summary['ready_vendors'], ['custom'])
        self.assertEqual(summary['resolved_stages']['analyze']['vendor_id'], 'dashscope')
        self.hub.pop('analyze_override')
        self.assertTrue(self.s.preview_model_settings({'hub': self.hub})['configured'])

    def test_keyless_ollama_requires_explicit_enable_local_address_and_visual_model(self):
        hub = self.s.get_model_settings()['hub']
        self.assertNotIn('ollama', self.s.route_summary()['ready_vendors'])
        hub.update(enabled=True, active_vendor='ollama', preset='single_direct')
        self.assertFalse(self.s.preview_model_settings({'hub':hub})['configured'])
        vendor = hub['vendors']['ollama']
        vendor.update(enabled=True, model='qwen2.5vl:3b')
        self.assertTrue(self.s.save_model_settings({'hub':hub})['configured'])
        self.assertEqual(_answer_config(WorkspaceSession(self.root))['model'],'qwen2.5vl:3b')
        for text in ('deepseek-r1:14b','llama3:8b'):
            vendor['model'] = text
            self.assertFalse(self.s.preview_model_settings({'hub':hub})['configured'])
            with self.assertRaisesRegex(ValueError, '读图'):
                self.s.save_model_settings({'hub':hub})
        self.assertEqual(_answer_config(WorkspaceSession(self.root))['model'],'qwen2.5vl:3b')

    def test_saved_text_only_or_missing_model_is_never_replaced_by_a_catalog_entry(self):
        from core.model_registry import resolve_hub_stages
        for preset in ('single_direct','smart_tier','custom_stages'):
            for model in ('deepseek-r1:14b','llama3:8b',''):
                with self.subTest(preset=preset,model=model):
                    hub = self.s.model_profile['hub']
                    hub.update(enabled=True,active_vendor='ollama',preset=preset)
                    hub['vendors']['ollama'].update(enabled=True,model=model)
                    resolved = resolve_hub_stages(hub,{})
                    self.assertEqual(resolved['analyze']['model'],model)
                    self.assertEqual(resolved['primary']['model'],model)
                    self.assertFalse(self.s.model_is_configured())
                    with self.assertRaises(ValueError):
                        _answer_config(self.s)
                    with self.assertRaises(ValueError):
                        _build_grade_connections(self.s,'fast')

    def test_explicit_reviewer_cannot_be_replaced_by_another_model_or_vendor(self):
        from core.model_registry import resolve_hub_stages
        hub = self.hub
        hub.update(preset='cross_family',secondary_vendor='ollama')
        hub['vendors']['openai'].update(enabled=True,key='simulated')
        self.s.model_profile['hub'] = hub
        for enabled in (False, True):
            hub['vendors']['ollama'].update(enabled=enabled,model='deepseek-r1:14b')
            resolved = resolve_hub_stages(hub,{})
            self.assertFalse(self.s.model_is_configured())
            self.assertEqual(resolved['effective_secondary'],'ollama' if enabled else '')
            with self.assertRaises(ValueError):
                _build_grade_connections(self.s,'fast')

    def test_single_direct_does_not_request_a_second_layout_model(self):
        from core.vision_layout import route
        hub = self.hub
        hub.update(active_vendor='dashscope')
        hub['vendors']['dashscope'].update(key='simulated',model='qwen3.8-flash')
        self.s.model_profile['hub'] = hub
        config = _answer_config(self.s)
        self.assertEqual(config['model'],'qwen3.8-flash')
        self.assertIsNone(route(config, config['key']))
        hub.update(preset='smart_tier')
        self.assertIsNotNone(route(_answer_config(self.s), 'simulated'))

    def test_probe_and_discovery_do_not_carry_a_saved_key_to_a_new_endpoint(self):
        self.s.model_profile['hub'] = self.hub
        for method, target in [(self.s.probe_model, 'server.session.probe_vendor_connection'),
                               (self.s.discover_models, 'server.session.discover_vendor_models')]:
            with self.subTest(method=method.__name__), patch(target) as probe:
                method(dict(vendor_id='custom'))
                self.assertEqual(probe.call_args.kwargs['key'],'test-secret')
                method(dict(vendor_id='custom',url='https://other.invalid/v1'))
                self.assertEqual(probe.call_args.kwargs['key'],'')
                method(dict(vendor_id='custom',key=''))
                self.assertEqual(probe.call_args.kwargs['key'],'')
                method(dict(vendor_id='custom',url='https://other.invalid/v1',key='second'))
                self.assertEqual(probe.call_args.kwargs['key'],'second')

    def test_remote_host_requires_https_and_key_including_ollama(self):
        for vendor in ('ollama', 'custom'):
            for url, key in [('https://gateway.invalid/v1',''), ('http://gateway.invalid/v1','test-secret')]:
                hub = deepcopy(self.hub)
                hub['active_vendor'] = vendor
                hub['vendors'][vendor].update(enabled=True,url=url,key=key)
                self.assertFalse(self.s.preview_model_settings({'hub':hub})['configured'])
                if url.startswith('http:'):
                    with self.assertRaises(ValueError):
                        self.s.save_model_settings({'hub':hub})
        self.hub['vendors']['custom'].update(url='http://127.0.0.1:11434/v1',key='')
        self.assertFalse(self.s.preview_model_settings({'hub':self.hub})['configured'])

    def test_legacy_relay_alone_is_available_for_explicit_choice_only(self):
        fields = dict(mode_relay_url='https://gateway.invalid/v1',mode_relay_key='test-secret')
        self.s.save_model_settings({'fields':fields})
        session = WorkspaceSession(self.root)
        settings = session.get_model_settings()
        self.assertFalse(settings['configured'])
        self.assertIn('custom',settings['route_summary']['ready_vendors'])
        self.assertFalse(settings['hub']['enabled'])
        self.assertEqual(settings['hub']['vendors']['custom']['key'],'test-secret')
        settings['hub'].update(enabled=True,active_vendor='custom',preset='single_direct')
        settings['hub']['vendors']['custom']['model']='chosen-vl'
        self.assertTrue(session.save_model_settings({'hub':settings['hub']})['configured'])
        self.assertEqual(_answer_config(WorkspaceSession(self.root))['model'],'chosen-vl')

    def test_old_manual_connection_remains_opt_in_and_keeps_original_credentials(self):
        fields = dict(url='https://old.invalid/v1', model='old-vl', key='test-only',
                      legacy_grade=False, mode_flash_key='', mode_relay_key='')
        self.s.local_preferences.save_models({'fields':fields})
        settings = WorkspaceSession(self.root).get_model_settings()
        self.assertFalse(settings['configured'])
        self.assertFalse(settings['hub']['enabled'])
        for k, value in fields.items():
            self.assertEqual(settings['fields'][k], value)
        self.assertFalse(settings['hub']['vendors']['custom']['key'])
        hub = settings['hub']
        hub.update(enabled=True,active_vendor='custom',preset='single_direct')
        hub['vendors']['custom'].update({k:fields[k] for k in ('url','model','key')})
        self.s.save_model_settings({'fields':settings['fields'], 'hub':hub})
        cfg = _answer_config(WorkspaceSession(self.root))
        self.assertEqual((cfg['url'],cfg['key'],cfg['model']), (fields['url'],fields['key'],fields['model']))
