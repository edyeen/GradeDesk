"""第 1 步豆包拆题路由。使用合成双面试卷并在 HTTP 发送边界截获所有请求。"""
import io
import json
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from PIL import Image, ImageDraw

from core.model_registry import (build_hub_answer_config, model_http_error, normalize_hub_config,
                                 resolve_hub_stages, summarize_hub_routes)
from server import workflow_ops as wf
from server.session import WorkspaceSession


MINI = 'doubao-seed-2-0-mini-260428'
LITE = 'doubao-seed-2-0-lite-260428'
BASE = 'https://ark.cn-beijing.volces.com/api/v3'
TARGET = BASE + '/chat/completions'


def profile(model=MINI, preset='smart_tier'):
    return normalize_hub_config(dict(enabled=True, active_vendor='volcengine', preset=preset,
                                     vendors={'volcengine':dict(key='simulated', model=model)}))


class AnalyzeRouteTests(unittest.TestCase):
    def test_拆题沿用方舟默认模型不改其他分层(self):
        for model in (MINI, LITE, 'ep-test-mini-endpoint', 'ep-test', 'doubao-mini-custom'):
            for preset in ('smart_tier','cross_family','custom_stages','single_direct'):
                with self.subTest(model=model, preset=preset):
                    hub = profile(model,preset)
                    original = deepcopy(hub)
                    self.assertEqual(build_hub_answer_config(hub,{})['model'],model)
                    summary = summarize_hub_routes(hub)
                    self.assertEqual(summary['resolved_stages']['analyze']['model'],model)
                    self.assertEqual(summary['inherited_defaults']['analyze'],model)
                    self.assertEqual(hub,original)
        resolved = resolve_hub_stages(profile(),{})
        self.assertEqual([resolved[k]['model'] for k in ('primary','review','judge')],[MINI,LITE,LITE])

    def test_保留显式阶段和第1步独立选择(self):
        hub = profile(preset='custom_stages')
        hub['stages']['analyze'].update(vendor='volcengine',model=LITE)
        self.assertEqual(build_hub_answer_config(hub,{})['model'],LITE)
        hub['vendors']['custom'].update(key='simulation',url='https://gateway.invalid/v1',model='other-vl')
        hub['analyze_override'] = dict(vendor='custom',model='other-vl')
        route = build_hub_answer_config(hub,{})
        self.assertEqual((route['url'],route['model']),('https://gateway.invalid/v1','other-vl'))
        hub.pop('analyze_override')
        hub['stages']['analyze'].update(vendor='custom',model='')
        self.assertEqual(build_hub_answer_config(hub,{})['model'],'other-vl')

    def test_自定义接入点名称含mini也不能推断其他型号(self):
        model = 'ep-test-mini-endpoint'
        stages = resolve_hub_stages(profile(model),{})
        self.assertEqual({stages[k]['model'] for k in ('analyze','primary','review','judge')},{model})

    def test_纯文本不暗换模型和其他厂商不改路由(self):
        with self.assertRaisesRegex(ValueError,'图片'):
            build_hub_answer_config(profile('deepseek-v3-250324'),{})
        hub = profile()
        hub['active_vendor'] = 'dashscope'
        hub['vendors']['dashscope'].update(key='simulation',model='qwen3.8-flash')
        self.assertEqual(build_hub_answer_config(hub,{})['model'],'qwen3.8-max')

    def test_错误地址和非结构化内容不可断言模型无权限(self):
        for url, body in ((BASE+'/private-path','{"error":{"code":"InvalidEndpointOrModel.NotFound"}}'),
                          (BASE,'hidden-response InvalidEndpointOrModel.NotFound'),
                          (BASE,'{"error":{"message":"InvalidEndpointOrModel.NotFound"}}'),
                          (BASE,'{"error":null}')):
            message = model_http_error(404,body,config=dict(url=url,model='ep-private-model'))
            self.assertIn('地址',message)
            for secret in ('private','hidden-response','无权访问','InvalidEndpointOrModel'):
                self.assertNotIn(secret,message)
        self.assertIn(BASE,model_http_error(404,config=dict(url=BASE+'/private-path')))


class DuplexTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.s = WorkspaceSession(root/'work')
        self.s.model_profile['hub'] = profile()
        self.enterContext(patch('secrets.randbelow',return_value=48241))
        opener = self.enterContext(patch('urllib.request.build_opener'))
        opener.return_value.open.side_effect = self.respond
        self.calls = []
        self.fail_page = 0
        self.fail_status = 404
        self.error = {'error':{'code':'InvalidEndpointOrModel.NotFound','message':'hidden-response'}}
        self.sides = []
        for i in (1,2):
            path = root/f'page-{i}.png'
            image = Image.new('RGB',(420,594),'white')
            ImageDraw.Draw(image).text((40,110),f'Page {i}  1 + {i} = ___',fill='black')
            image.save(path)
            self.sides.append(str(path))

    def respond(self, request, **kwargs):
        body = json.loads(request.data)
        content = body['messages'][-1]['content']
        images = sum(c['type']=='image_url' for c in content)
        self.calls.append((request.full_url,body['model'],images))
        if images == 1:
            result = {'digits':'58241'}
        else:
            side = sum(n == 2 for _,_,n in self.calls)
            if self.fail_page == side or body['model'] == LITE:
                raise HTTPError(request.full_url,self.fail_status,'hidden-response',
                                {'Content-Type':'application/json'},io.BytesIO(json.dumps(self.error).encode()))
            q = dict(id='Q',label='1',page=side,type='填空',prompt='合成题',answer=str(side+1),
                     rubric='答案正确',needs_context=False,bbox=[.32,.17,.45,.21])
            result = {'questions':[q]}
        response = io.BytesIO(json.dumps({'choices':[{'message':{'content':json.dumps(result)},
                                                     'finish_reason':'stop'}]}).encode())
        response.status = 200
        response.headers = {'Content-Type':'application/json'}
        return response

    def analyze(self):
        wf.import_setup_files(self.s, kind='blank', paths=self.sides, duplex=True)
        with patch.object(wf,'_submit_project_task',side_effect=lambda s,t,k,fn:fn(lambda *_:None,None)), \
                patch('core.auto_layout.ocr_rows',return_value=[]), \
                patch('core.vision_layout._locate',side_effect=AssertionError('不得调用其他厂商')), \
                patch('core.vision_layout.primary_layout',side_effect=lambda rows,*args:(rows,[],'')):
            return wf.start_analyze_task(self.s,None)

    def test_模型测试通过双面实际均使用同一地址和模型(self):
        hub = self.s.model_profile['hub']
        hub['vendors']['volcengine']['url'] = TARGET + '/'
        self.assertTrue(self.s.probe_model(dict(vendor_id='volcengine'))['ok'])
        self.assertEqual(self.analyze()['question_count'],2)
        self.assertEqual(self.calls,[(TARGET,MINI,1),(TARGET,MINI,2),(TARGET,MINI,2)])
        self.assertEqual([q['page'] for q in self.s.project['questions']],[1,2])

    def test_主动指定另一个拆题模型返回404不切换或自动重发(self):
        hub = self.s.model_profile['hub']
        hub['analyze_override'] = {'vendor':'volcengine','model':LITE}
        self.assertTrue(self.s.probe_model(dict(vendor_id='volcengine'))['ok'])
        with self.assertRaises(ValueError) as caught:
            self.analyze()
        error = str(caught.exception)
        for word in ('HTTP 404','第1/2页','拆题',LITE,'接入点','权限','单独选择'):
            self.assertIn(word,error)
        self.assertNotIn('hidden-response',error)
        self.assertEqual(self.calls,[(TARGET,MINI,1),(TARGET,LITE,2)])
        self.assertFalse(self.s.project['questions'])

    def test_明确选择自定义阶段且第二面出错保留已选接入点(self):
        hub = self.s.model_profile['hub']
        hub['preset'] = 'custom_stages'
        hub['stages']['analyze'].update(vendor='volcengine',model='ep-private-mini')
        self.fail_page = 2
        with self.assertRaisesRegex(ValueError,'自定义拆题阶段') as caught:
            self.analyze()
        self.assertNotIn('ep-private-mini',str(caught.exception))
        self.assertEqual(self.calls,[(TARGET,'ep-private-mini',2)]*2)
        self.assertEqual(hub['stages']['analyze']['model'],'ep-private-mini')

    def test_第二面404隐藏接入点和私有网关不把提示文本误作方舟错误(self):
        hub = self.s.model_profile['hub']
        hub['vendors']['volcengine'].update(model='ep-private-mini',url='https://secret.invalid/tenant/private',
                                           key='simulated-one\nsimulated-two')
        self.fail_page = 2
        self.error = {'error':{'message':'InvalidEndpointOrModel.NotFound hidden-response'}}
        with self.assertRaises(ValueError) as caught:
            self.analyze()
        error = str(caught.exception)
        for word in ('HTTP 404','第2/2页','协议','地址'):
            self.assertIn(word,error)
        for word in ('ep-private','simulated','secret.invalid','tenant','hidden-response','InvalidEndpointOrModel',
                     '双面不支持','密钥无效','未开通'):
            self.assertNotIn(word,error)
        self.assertEqual(self.calls,[('https://secret.invalid/tenant/private/chat/completions','ep-private-mini',2)]*2)
        self.assertEqual(self.s.project['records'][-1]['error'],error)
        self.assertFalse(self.s.project['questions'])

    def test_非404保持原诊断(self):
        self.fail_page = 1
        self.fail_status = 403
        with self.assertRaisesRegex(ValueError,'HTTP 403') as caught:
            self.analyze()
        self.assertNotIn('接入点',str(caught.exception))
        self.assertEqual(len(self.calls),1)
