"""第 1 步只切换拆题模型。全部使用隔离配置、合成图片和模拟调用。"""
import copy
import json
import tempfile
import unittest
from unittest.mock import Mock, patch

import numpy as np

from core.geometry import encode
from core.model_registry import analyze_choices, resolve_hub_stages
from server import workflow_ops
from server.session import ProjectConflictError, WorkspaceSession


class AnalyzePickerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.session = WorkspaceSession(tmp.name)
        self.saved = self.session.local_preferences.save_models = Mock()
        self.hub = self.session.model_profile['hub']
        self.hub['enabled'] = True
        self.hub['vendors']['dashscope']['key'] = 'synthetic-primary'
        self.hub['vendors']['custom'].update(
            url='https://gateway.invalid/v1', key='synthetic-secondary', model='sample-vl')
        self.pick = {'vendor': 'custom', 'model': 'sample-vl'}

    def test_choices_are_local_visual_and_have_no_credentials(self):
        self.hub['vendors']['gemini'].update(enabled=False, key='synthetic-disabled')
        self.hub['vendors']['ollama'].update(enabled=True)
        self.hub['stages']['review'].update(vendor='custom', model='manual-vision')
        choices = self.session.state_summary()['route_summary']['analyze_choices']
        pairs = {(c['vendor'], c['model']) for c in choices}
        self.assertEqual(len(pairs), len(choices))
        self.assertIn(('dashscope', 'qwen3.7-plus'), pairs)
        self.assertIn(('custom', 'sample-vl'), pairs)
        self.assertIn(('custom', 'manual-vision'), pairs)
        self.assertIn(('ollama', 'qwen2.5vl:7b'), pairs)
        self.assertNotIn(('dashscope', 'deepseek-v3'), pairs)
        self.assertFalse({'gemini', 'openai', 'lmstudio'} & {v for v, _ in pairs})
        self.assertNotIn('synthetic-', json.dumps(choices))
        self.assertNotIn('gateway.invalid', json.dumps(choices))
        self.saved.assert_not_called()

    def test_presets_and_all_other_settings_survive_selection_reload_and_reset(self):
        for preset in ('smart_tier', 'single_direct', 'cross_family', 'custom_stages'):
            with self.subTest(preset=preset):
                hub = self.session.model_profile['hub']
                hub.update(preset=preset, secondary_vendor='custom')
                hub['stages']['analyze'].update(vendor='dashscope', model='qwen4-max', thinking='off')
                hub['stages']['review']['vendor'] = 'disabled'
                original = copy.deepcopy(self.session.model_profile)
                before = resolve_hub_stages(hub, {})
                old = self.session.route_summary()
                state = self.session.select_analyze_model(self.pick)
                summary = state['route_summary']
                self.assertEqual(summary['analyze_label'], '自定义网关 · sample-vl')
                self.assertEqual(summary['analyze_default_label'], old['analyze_label'])
                for key in ('fast_label', 'precise_label', 'preset', 'disable_review'):
                    self.assertEqual(summary[key], old[key])
                self.assertEqual(summary['resolved_stages']['analyze']['vendor_id'], 'custom')
                saved = self.saved.call_args.args[0]
                with patch.object(self.session.local_preferences, 'load_models', return_value=saved):
                    reloaded = self.session._load_model_profile()['hub']
                self.assertEqual(reloaded['analyze_override'], self.pick)
                after = resolve_hub_stages(reloaded, {})
                for stage in ('primary', 'review', 'judge'):
                    self.assertEqual(after[stage], before[stage])
                self.session.select_analyze_model({'reset': True})
                self.assertEqual(self.session.model_profile, original)
                self.assertEqual(self.session.route_summary(), old)

    def test_official_smart_tier_label_and_model_match(self):
        pick = {'vendor': 'dashscope', 'model': 'qwen3.7-plus'}
        summary = self.session.select_analyze_model(pick)['route_summary']
        self.assertEqual(summary['analyze_label'], '百炼 Qwen · qwen3.7-plus')
        self.assertEqual(workflow_ops._answer_config(self.session)['model'], 'qwen3.7-plus')
        self.assertEqual(self.session.model_profile['hub']['preset'], 'smart_tier')
        self.session.select_analyze_model(pick)
        self.saved.assert_called_once()

    def test_invalid_busy_legacy_and_failed_writes_preserve_profile(self):
        original = copy.deepcopy(self.session.model_profile)
        for payload in ({}, {'reset': 1}, dict(self.pick, key='changed'), dict(self.pick, model='unknown'),
                        {'vendor': 'dashscope', 'model': 'deepseek-v3'}):
            with self.assertRaises(ValueError):
                self.session.select_analyze_model(payload)
        self.session.register_project_task('busy')
        with self.assertRaises(ProjectConflictError):
            self.session.select_analyze_model(self.pick)
        self.session.unregister_project_task('busy')
        self.hub['enabled'] = False
        self.assertFalse(analyze_choices(self.hub))
        with self.assertRaises(ValueError):
            self.session.select_analyze_model(self.pick)
        self.hub['enabled'] = True
        self.saved.assert_not_called()
        self.saved.side_effect = OSError('模拟保存失败')
        with self.assertRaises(OSError):
            self.session.select_analyze_model(self.pick)
        self.assertEqual(original, self.session.model_profile)

    def test_analysis_and_card_solution_pass_selected_endpoint_to_model_boundary(self):
        page = encode(np.full((200, 140, 3), 255, dtype=np.uint8))
        self.session.project['blank'] = [page]
        def inline(session, tasks, kind, work):
            return work(lambda *_: None, None)
        with (patch.object(workflow_ops, '_submit_project_task', side_effect=inline),
              patch.object(workflow_ops, 'detects_coloured_answers', return_value=False),
              patch('core.engine.call_model', side_effect=RuntimeError('模拟调用边界')) as call,
              patch('core.vision_layout._locate', side_effect=AssertionError('不应触发百炼辅助定位'))):
            self.session.select_analyze_model(self.pick)
            call.assert_not_called()
            for mode in ('exercise', 'blank', 'student'):
                if mode != 'exercise':
                    self.session.project.update(card_mode=True, questions=[{'id':'a', 'label':'1', 'page':1}],
                                                context=[dict(page, card_paper=mode, answer_key=True)])
                with self.assertRaisesRegex(RuntimeError, '模拟调用边界'):
                    workflow_ops.start_analyze_task(self.session, None)
                config = call.call_args.args[0]
                self.assertEqual(config['model'], 'sample-vl')
                self.assertEqual(config['key'], 'synthetic-secondary')
                self.assertEqual(config['url'], 'https://gateway.invalid/v1')
                call.reset_mock()
