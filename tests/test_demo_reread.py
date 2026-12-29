"""独立 AI 重读流程。所有模型回复与纸面均为离线合成。"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from core.card_layout import default_card_rubric
from core.project_store import load_project, write_project
from server import demo_reread as ai, workflow_ops as wf
from server.session import WorkspaceSession
from test_desktop_demo_card import InlineTasks
from test_omr_pair import card, page, row


class RereadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(TemporaryDirectory())
        self.s = WorkspaceSession(self.tmp)
        self.s.model_profile['fields'].update(mode_connection=wf.OFFICIAL,mode_flash_key='simulated')
        self.p = self.s.project
        self.p.update(card_mode=True, blank=[page(card())], questions=[row(i) for i in range(4)],
                      context=[page(card(filled=True),answer_key=True,teacher_demo=True,name='隐私文件名')])
        self.p['settings'].update(privacy_mask_enabled=True,privacy_bands=[0,0,0,6])
        self.tasks = InlineTasks()
        self.enterContext(patch('core.engine._call_model_network',side_effect=AssertionError('禁止联网')))
        self.call = self.enterContext(patch('core.engine.call_model',
            return_value=('{"answers":{"P1Q1":"C","P1Q2":"B","P1Q3":"A","P1Q4":"Z"}}',dict(http_status=200))))
        wf.start_analyze_task(self.s,self.tasks)
        self.call.assert_not_called()
        self.qs = self.p['questions']
        self.qs[0].update(confirmed=True)
        self.qs[2].update(answer='B',rubric='自定义规则')
        self.prior = deepcopy(self.qs)

    def prepare(self):
        self.preview = ai.preview(self.s)
        self.payload = dict(preview_id=self.preview['preview_id'],consent=True)

    def read(self):
        return ai.start(self.s,self.tasks,self.payload)

    def test_先本机后独立重读有分歧也供选择且不覆盖教师结果(self):
        self.prepare()
        self.call.assert_not_called()
        self.assertEqual((self.preview['count'],self.preview['bubbles']), (4,4))
        with patch('core.demo_answers.check_key',side_effect=AssertionError), \
                patch('core.demo_answers._local_answers',side_effect=AssertionError):
            result = self.read()
        self.assertEqual(self.call.call_count,1)
        config, prompt, images = self.call.call_args.args
        self.assertIn('P1Q1',prompt)
        self.assertNotIn('自定义规则', prompt)
        self.assertNotIn('隐私文件名',str(images))
        self.assertEqual([image['image'] for image in images],[self.preview['images'][0].split(',')[1]])
        self.assertTrue(config['_cache_namespace'].startswith('demo-reread-'))
        self.assertEqual(self.p['questions'],self.prior)
        self.assertEqual((result['same'],result['skipped']),(1,1))
        self.assertEqual([(x['id'],x['before'],x['after']) for x in result['changes']],
                         [('P1Q1','A','C'),('P1Q3','B','A')])
        apply = dict(proposal_id=result['proposal_id'],ids=['P1Q1'])
        with self.assertRaisesRegex(ValueError,'替换'):
            ai.apply_selected(self.s,apply)
        for ids in ([],['P1Q2'],['P1Q1','P1Q1'],['P1Q4']):
            with self.assertRaises(ValueError):
                ai.apply_selected(self.s,dict(apply,ids=ids,replace=True))
        self.assertEqual(self.p['questions'],self.prior)
        apply.update(replace=True,answer='D')
        ai.apply_selected(self.s,apply)
        with self.assertRaisesRegex(ValueError,'过期'):
            ai.apply_selected(self.s,apply)
        path = Path(self.tmp)/'reread.gradedesk.json'
        write_project(path,self.p)
        saved = load_project(path)['questions']
        self.assertEqual(saved[1:],self.prior[1:])
        self.assertFalse(saved[0]['confirmed'])
        self.assertEqual(saved[0]['answer'],'C')
        self.assertEqual(saved[0]['rubric'], default_card_rubric(saved[0],'C'))
        self.assertNotIn('teacher_fill_levels',saved[0])
        self.assertEqual(saved[0]['demo_answer_source'],'ai_reread')

    def test_混合卷重读全部题目且选用时保留手调规则(self):
        self.qs.append(dict(id='hand',page=1,label='5',type='填空题',answer='已有手写答案'))
        self.prepare()
        self.call.return_value = ('{"answers":{"P1Q3":"A","hand":"新建议"}}',{})
        result = self.read()
        prompt = self.call.call_args.args[1]
        self.assertTrue('P1Q1' in prompt and 'hand' in prompt)
        self.assertNotIn('已有手写答案',prompt)
        self.assertEqual([c['id'] for c in result['changes']],['P1Q3','hand'])
        ai.apply_selected(self.s,dict(proposal_id=result['proposal_id'],ids=['P1Q3'],replace=True))
        self.assertEqual(self.p['questions'][2]['rubric'],'自定义规则')
        self.assertEqual(self.p['questions'][-1],self.qs[-1])

    def test_未同意换模型换卡或过期预览不发请求(self):
        self.prepare()
        with self.assertRaises(ValueError):
            ai.start(self.s,self.tasks,dict(self.payload,consent=False))
        config = dict(wf._answer_config(self.s), model='另一个模拟模型')
        with patch.object(wf,'_answer_config',return_value=config):
            with self.assertRaises(ValueError):
                self.read()
            self.prepare()
            self.assertEqual(self.preview['model'],config['model'])
            self.p['context'][0] = dict(self.p['blank'][0],teacher_demo=True,answer_key=True)
            with self.assertRaises(ValueError):
                self.read()
        self.call.assert_not_called()

    def test_重读预览遮盖底图与示范卡各自的卷头并拦截变更(self):
        from core.geometry import decode,encode
        demo = self.p['context'][0]
        image = decode(demo)
        h,w = image.shape[:2]
        image[int(.16*h):int(.19*h),int(.15*w):int(.85*w)] = 0
        demo.update(encode(image),header_box=[.15,.16,.38,.19])
        self.p['blank'][0]['header_box'] = [.58,.16,.85,.19]
        self.prepare()
        shown = decode(dict(image=self.preview['images'][0].split(',')[1]))
        self.assertEqual([int(shown[int(.17*h),int(x*w),0]) for x in (.22,.5,.67)],[255,0,255])
        demo['header_box'][2] = .4
        with self.assertRaises(ValueError):
            self.read()
        self.call.assert_not_called()

    def test_手工大题同号按大题识别乱序结果且不接受无分组歧义(self):
        import json
        rows = self.p['questions']
        for i,q in enumerate(rows):
            q.update(group='一' if i<2 else '二',label=str(i%2+1),answer='',confirmed=False)
        def answer(q,text):
            return dict(group=q['group'], label=q['label'],page=1,kind='单选',
                        option_count=4,answer=text,needs_context=False,context_note='')
        self.call.return_value = (json.dumps(dict(items=[answer(q,a) for q,a in zip(rows,'DCAB')][::-1])),{})
        self.prepare()
        result = self.read()
        self.assertEqual([(c['label'],c['after']) for c in result['changes']],
                         [('一·1','D'),('一·2','C'),('二·1','A'),('二·2','B')])
        self.assertNotIn('P1Q1',self.call.call_args.args[1])
        for bad in ('','一','第1大题'):
            rows[2]['group']=bad
            with self.assertRaisesRegex(ValueError,'无法唯一对应'):
                self.prepare()
        self.assertEqual(self.call.call_count,1)

    def test_多面示范卡凭据变化后停止下一面(self):
        self.p['context'].append(deepcopy(self.p['context'][0]))
        self.p['blank'].append(deepcopy(self.p['blank'][0]))
        self.p['questions'].append(row(0,side=2))
        self.prepare()
        def change(*args):
            self.s.model_profile['fields']['mode_flash_key']='changed'
            return self.call.return_value
        self.call.side_effect=change
        with self.assertRaisesRegex(ValueError,'停止发送'):
            self.read()
        self.assertEqual(self.call.call_count,1)
        self.assertIsNone(self.s._demo_proposal)

    def test_教师后编辑或有批改结果禁止套用旧建议(self):
        self.prepare()
        result = self.read()
        self.p['questions'][0]['answer'] = 'D'
        with self.assertRaisesRegex(ValueError,'过期'):
            ai.apply_selected(self.s,dict(proposal_id=result['proposal_id'],ids=['P1Q1'],replace=True))
        self.assertEqual(self.p['questions'][0]['answer'],'D')
        self.p['runs'] = [dict(submission=0,results=[])]
        self.prepare()
        self.assertTrue(self.preview['compare_only'])
        compared = self.read()
        self.assertTrue(compared['compare_only'])
        self.assertTrue(compared['changes'])
        self.assertFalse(compared['proposal_id'])
        self.assertIsNone(self.s._demo_proposal)
        with self.assertRaisesRegex(ValueError,'已有批改结果'):
            ai.apply_selected(self.s,dict(proposal_id=result['proposal_id'],ids=['P1Q1'],replace=True))
        self.assertEqual(self.p['questions'][0]['answer'],'D')

    def test_失败取消及重复点击不覆盖或自动重发(self):
        self.prepare()
        self.call.side_effect = TimeoutError('模拟超时')
        with self.assertRaises(TimeoutError):
            self.read()
        with self.assertRaises(ValueError):
            self.read()
        self.assertEqual(self.call.call_count,1)
        self.assertEqual(self.p['questions'],self.prior)
        def cancel(config,*args):
            config['_cancel_event'].set()
            return '{"answers":{"P1Q1":"D"}}',dict(output='候选答案原文',usage={'total_tokens':17})
        self.call.side_effect = cancel
        self.prepare()
        self.assertIsNone(self.read())
        self.assertNotIn('候选答案原文',str(self.p['records']))
        self.assertEqual(self.p['records'][-1]['usage']['total_tokens'],17)
        self.assertEqual(self.p['questions'],self.prior)

    def test_歧义回包和跨来源拒绝(self):
        self.prepare()
        self.call.return_value = ('{"answers":{"P1Q1":"A","P1Q1":"C"}}',{})
        with self.assertRaises(ValueError):
            self.read()
        self.assertEqual(self.p['questions'],self.prior)
        for attr in ('student_card_template','card_paper'):
            self.p['context'][0][attr] = True
            with self.assertRaises(ValueError):
                self.prepare()
            self.p['context'][0].pop(attr)
        self.assertEqual(self.call.call_count,1)


if __name__ == '__main__':
    unittest.main()
