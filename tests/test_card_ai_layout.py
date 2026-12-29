"""仅用合成底图验证教师预览、AI 建议与选择应用的隔离。"""
import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import numpy as np

from core import card_ai_layout as ai
from core.geometry import encode,decode
from core.layout_approval import approve
from server import card_ai,workflow_ops as wf
from server.question_batch import layout_token
from server.session import WorkspaceSession
from test_card_paper_workflow import InlineTasks


def row(i, label, y, group='二·任务一'):
    return [i,group,label,0,[190,y,540,y+32],[155,y+4,175,y+26]]


def source():
    im = np.full((1000,1000,3),255,np.uint8)
    im[:110] = 12
    im[:,960:] = 14
    for y in (305,401,490,700):
        im[y+6:y+24,164:168] = 0
        im[y+29:y+31,190:540] = 0
    blank = dict(encode(im,'隐私文件名'),student_card_template=True,raw_scan=encode(im,'原卡'))
    qs = [dict(id=str(i),group='二·任务一',label='待核1' if i==1 else str(i),page=1,
               type='填空题',answer='',rubric='',prompt='题号待核对（填空题）',needs_context=True,
               layout_source='card_print',layout_confirmed=False,card_number_source='pending',
               card_number_pending=True,confirmed=False,write_box=[v/1000 for v in row(i,i,y)[4]])
          for i,y in enumerate((305,401),1)]
    return blank,qs


class LayoutFixture:
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.s=WorkspaceSession(self.root/'ws')
        self.s.model_profile['fields'].update(mode_connection=wf.OFFICIAL,mode_flash_key='simulated')
        self.p=self.s.project
        self.page,self.qs=source()
        self.p.update(card_mode=True,blank=[self.page],questions=self.qs,
                      context=[dict(encode(np.zeros((40,40,3),np.uint8),'不要发送'),card_paper='blank')])
        self.p['settings'].update(privacy_mask_enabled=True,privacy_bands=[0,0,0,6])
        self.s.checkpoint()
        self.output=[row(1,'1',305),row(2,'2',401),row(0,'3',490)]
        guard=patch('core.engine.call_model',side_effect=self.model)
        self.call=guard.start()
        self.addCleanup(guard.stop)

    def model(self, config,prompt,pages):
        self.assertNotIn('不要发送',prompt)
        self.assertNotIn('隐私文件名',str([page.get('name') for page in pages]))
        self.assertNotIn('raw_scan',pages[0])
        self.assertEqual(len(pages),1)
        self.assertEqual(pages[0]['image'],self.preview['images'][0].split(',')[1])
        image=decode(pages[0])
        self.assertTrue((image[:140]==255).all() and (image[:,940:]==255).all())
        return json.dumps({'items':self.output}),dict(http_status=200,output='不记录模型原文')

    def prepare(self):
        self.token=layout_token(self.s)
        self.preview=card_ai.preview(self.s,self.token)
        self.payload=dict(layout_token=self.token,preview_id=self.preview['preview_id'],consent=True)

    def start(self):
        return card_ai.start(self.s,InlineTasks(),self.payload)

    def propose(self):
        self.prepare()
        result=self.start()
        self.apply=dict(layout_token=self.token,proposal_id=result['proposal_id'],
                        ids=[item['id'] for item in result['changes']])
        return result['changes']

class LayoutTests(LayoutFixture, unittest.TestCase):
    def test_mask_consent_model_and_one_use(self):
        self.prepare()
        for value in (False,1,'true',None):
            self.payload['consent']=value
            with self.assertRaises(ValueError):
                self.start()
        self.payload['consent']=True
        with patch.object(wf,'_answer_config',return_value=dict(model='other')):
            with self.assertRaises(ValueError):
                self.start()
        self.call.assert_not_called()
        before=deepcopy(self.p['questions'])
        self.start()
        self.assertEqual(self.p['questions'],before)
        self.assertEqual(self.p['records'][-1]['output'],'')
        with self.assertRaises(ValueError):
            self.start()
        self.assertEqual(self.call.call_count,1)

    def test_apply_only_selected_and_reopen(self):
        changes=self.propose()
        self.assertEqual([c['kind'] for c in changes],['number','number','add'])
        self.assertEqual(len(self.p['questions']),2)
        other=deepcopy(self.qs[1])
        self.apply['ids'].remove('2')
        with patch.object(self.s,'checkpoint',side_effect=OSError('full')):
            with self.assertRaises(OSError):
                card_ai.apply_selected(self.s,self.apply)
        self.assertEqual(self.p['questions'],self.qs)
        card_ai.apply_selected(self.s,self.apply)
        again=WorkspaceSession(self.root/'reopen')
        again.open_project(str(self.s.path))
        one,two,three=again.project['questions']
        self.assertEqual(one['label'],'1')
        self.assertFalse(one.get('card_number_pending'))
        self.assertEqual(two,other)
        self.assertEqual(three['label'],'3')
        self.assertFalse(three['answer'] or three['confirmed'] or three['layout_confirmed'])
        with self.assertRaises(ValueError):
            card_ai.apply_selected(self.s,self.apply)

    def test_teacher_edits_and_answers(self):
        one,two=self.qs
        one.update(card_layout_edited=True,number_bbox=[.154,.309,.173,.331],layout_confirmed=True)
        two.update(confirmed=True,answer='B',rubric='核定')
        before=deepcopy(two)
        self.output[0][4]=[.19,.304,.36,.339]
        self.output.pop()
        changes=self.propose()
        self.assertEqual(len(changes),1)
        card_ai.apply_selected(self.s,self.apply)
        first,last=self.p['questions']
        self.assertEqual(last,before)
        for field in ('write_box','number_bbox'):
            self.assertEqual(first[field],one[field])

    def test_collision_wrong_side_and_invalid_number_rejected(self):
        for items in ([row(1,'1',305),row(2,'1',401)],[row(0,'1',305)],[row(1,'1',700)],
                      [row(1,'1',305),row(1,'2',305)],[row(0,'4',600)],[row(1,'A',305)]):
            self.output=items
            self.assertEqual(self.propose(),[])

    def test_expired_and_forged_proposal(self):
        self.propose()
        for ids in ([],['fake'],['1','1'],[1]):
            with self.assertRaises(ValueError):
                card_ai.apply_selected(self.s,dict(self.apply,ids=ids))
        self.qs[0].update(label='5')
        with self.assertRaises(ValueError):
            card_ai.apply_selected(self.s,self.apply)
        self.assertEqual(len(self.p['questions']),2)

    def test_no_blank_approval_or_race(self):
        self.prepare()
        self.p['runs']=[{}]
        with self.assertRaises(ValueError):
            self.start()
        self.p['runs']=[]
        approve(self.p)
        with self.assertRaises(ValueError):
            self.prepare()
        self.call.assert_not_called()

    def test_broken_responses(self):
        for raw in ('{"items": [','{"items":[],"items":[]}','{"answers":[]}', '{}'):
            with self.assertRaises(ValueError):
                ai._parse(raw)

    def test_empty_layout(self):
        self.p['questions']=[]
        self.output=[row(0,'1',305)]
        self.assertEqual(self.propose()[0]['kind'],'add')
        card_ai.apply_selected(self.s,self.apply)
        self.assertEqual(len(self.p['questions']),1)

    def test_repair_missing_group_and_insert_in_order(self):
        self.qs[0].update(label='1',group='',card_number_pending=False,card_number_source='printed')
        self.qs[1].update(label='3',card_number_pending=False,card_number_source='printed')
        self.output=[row(1,'1',305),row(0,'2',490)]
        self.assertEqual(len(self.propose()),2)
        card_ai.apply_selected(self.s,self.apply)
        self.assertEqual([q['label'] for q in self.p['questions']],['1','2','3'])
        self.assertEqual(self.p['questions'][0]['group'],'二·任务一')

    def test_legacy_manual_box_cannot_be_replaced(self):
        q=self.qs[0]
        q.pop('layout_source')
        q.update(prompt='教师手工输入',label='4')
        self.output=[row(1,'1',305)]
        self.assertEqual(self.propose(),[])
        self.output=[row(1,'4',305)]
        self.output[0][4]=[190,305,361,337]
        self.assertEqual(self.propose()[0]['kind'],'number')
        card_ai.apply_selected(self.s,self.apply)
        self.assertEqual(self.p['questions'][0]['prompt'],'教师手工输入')
        self.assertEqual(self.p['questions'][0]['write_box'],q['write_box'])

    def test_new_choices_require_teacher_type_and_actual_cells(self):
        self.p['questions']=[]
        self.output=[[0,'三','1',2,[190,305,265,337],[155,309,175,331]]]
        with patch('core.omr.detect', return_value=[]):
            self.assertFalse(self.propose())
        cells=[[.19,.305,.224,.337],[.23,.305,.265,.337]]
        with patch('core.omr.detect', return_value=[cells]):
            change,=self.propose()
        with self.assertRaisesRegex(ValueError,'单选或多选'):
            card_ai.apply_selected(self.s,self.apply)
        card_ai.apply_selected(self.s,dict(self.apply,types={change['id']:'涂卡多选'}))
        self.assertEqual(self.p['questions'][0]['type'],'涂卡多选')
        self.assertEqual(self.p['questions'][0]['omr_boxes'],cells)

    def test_new_settings_or_modified_template_revoke_consent(self):
        self.prepare()
        self.p['settings']['privacy_bands']=[0,0,0,15]
        with self.assertRaises(ValueError):
            self.start()
        self.prepare()
        self.p['blank'][0].update(encode(np.zeros((40,40,3),np.uint8)))
        with self.assertRaises(ValueError):
            self.start()
        self.call.assert_not_called()

    def test_realistic_thin_one_inside_a_manual_number_box(self):
        self.qs[0].update(number_bbox=[.15,.299,.18,.341],layout_source='manual',label='1',
                          card_layout_edited=True,layout_confirmed=True)
        self.output[0][-1]=[164,313,168,324]
        self.assertEqual(self.propose()[0]['id'],'1')
        card_ai.apply_selected(self.s,self.apply)
        self.assertEqual(self.p['questions'][0]['number_bbox'],self.qs[0]['number_bbox'])
