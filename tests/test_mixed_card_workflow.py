"""合成整叠卡的题组、题号、部分解题及手动重新定位。"""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from core.geometry import encode
from core.student_card_numbers import number_candidates, bind_sections
from server import workflow_ops as wf
from server.session import WorkspaceSession
from test_card_paper_workflow import InlineTasks
from test_card_task_groups import example


def layout():
    rows, items = example()
    headings = [('一、题组',.2),('二、题组',.32),('任务一 判断',.35),('任务二 填空',.47),
                ('三、题组',.60),('任务1 选择',.63),('任务二 判断',.77)]
    words = [dict(text=t,score=.98,box=[.11,y,.34,y+.015]) for t,y in headings]
    for i,q in enumerate(rows):
        x=.12 + int(q['label'])*.11
        y=.26 if i<5 else .39 if i<9 else .51 if i<15 else .68 if i<19 else .82
        q.update(write_box=[x,y,x+.09,y+.02], _printed_number=int(q['label']),layout_source='card_print')
        q.pop('group')
    # 选项检测器先返回涂卡，后追加横线。最终题单必须按纸面分组。
    rows.sort(key=lambda q: not q.get('omr_boxes'))
    bind_sections(rows,words)
    return number_candidates(rows), items


class MixedCardWorkflow(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.s = WorkspaceSession(root/'ws')
        self.s.model_profile['fields'].update(mode_connection=wf.OFFICIAL,mode_flash_key='fake')
        self.rows,self.items = layout()
        self.p = self.s.project
        raw = encode(np.full((150,100,3),255,np.uint8))
        self.p.update(card_mode=True,blank=[dict(raw,student_card_template=True)],
                      context=[dict(raw,card_paper='blank',answer_key=True)],questions=self.rows,
                      submissions=[dict(pages=[raw],mapping=[1],batch_id='fake')])
        self.request = self.enterContext(patch('core.engine.call_model',
                                       return_value=(json.dumps(dict(items=self.items[::-1])),{})))

    def test_section_task_label_order_and_full_match(self):
        self.assertEqual(len(set(q['id'] for q in self.rows)),22)
        self.assertFalse(any(q.get('card_number_pending') for q in self.rows))
        self.assertEqual([(r['group'],r['label']) for r in self.rows],
                         [(r['group'],r['label']) for r in example()[0]])
        outcome = wf.start_analyze_task(self.s,InlineTasks())
        self.assertEqual((outcome['matched_count'],outcome['pending_count']),(22,0))
        self.assertEqual([r['answer'] for r in self.p['questions']],[i['answer'] for i in self.items])
        self.assertEqual(len(self.request.call_args.args[2]),1)

    def test_partial_is_not_a_whole_project_gate_or_an_index_zip(self):
        self.rows[1].update(card_number_pending=True,card_number_source='pending')
        self.rows[5].update(answer='B',confirmed=True,needs_context=False)
        self.rows[6].update(card_number_pending=True)
        before = deepcopy(self.rows)
        outcome = wf.start_analyze_task(self.s,InlineTasks())
        self.assertEqual((outcome['matched_count'],outcome['pending_count']),(19,2))
        full = self.p['questions']
        self.assertEqual(full,self.p['drafts'][-1]['data']['questions'])
        self.assertEqual([q['id'] for q in full],[q['id'] for q in before])
        for i,q in enumerate(full):
            if i in (1,5,6):
                self.assertEqual(q,before[i])
            else:
                self.assertEqual(q['answer'],self.items[i]['answer'])

    def test_no_call_if_all_pending_or_no_group(self):
        for q in self.rows:
            q['card_number_pending']=True
        with self.assertRaisesRegex(ValueError,'重新定位'):
            wf.start_analyze_task(self.s,InlineTasks())
        self.rows[0].update(group='',card_number_pending=False)
        with self.assertRaisesRegex(ValueError,'核对题号'):
            wf.start_analyze_task(self.s,InlineTasks())
        self.request.assert_not_called()

    def test_redetect_opt_in_no_other_data_changes_or_external_calls(self):
        self.rows[0].update(card_number_pending=True)
        self.s.checkpoint()
        token = wf.get_questions_state(self.s)['layout_token']
        previous = deepcopy(self.p)
        with patch('core.student_card_layout.build_student_card_layout',
                   return_value=(deepcopy(self.p['blank']),layout()[0])) as local:
            with self.assertRaisesRegex(ValueError,'刷新'):
                wf.redetect_card(self.s,'old')
            local.assert_not_called()
            with patch.object(self.s,'checkpoint',side_effect=OSError('no space')):
                with self.assertRaises(OSError):
                    wf.redetect_card(self.s,token)
            self.assertEqual(self.p,previous)
            result = wf.redetect_card(self.s,token)
        self.assertEqual(len(result['questions']['items']),22)
        self.assertFalse(self.p['questions'][0].get('card_number_pending'))
        self.assertEqual(self.p['context'],previous['context'])
        self.assertEqual(self.p['submissions'],previous['submissions'])
        self.request.assert_not_called()

    def test_edited_and_answered_sheets_protected(self):
        for flags in (dict(layout_source='manual'),dict(answer='A'),dict(card_layout_edited=True)):
            before=deepcopy(self.p)
            self.rows[0].update(flags)
            token=wf.get_questions_state(self.s)['layout_token']
            with self.assertRaisesRegex(ValueError,'保留'):
                wf.redetect_card(self.s,token)
            self.rows[0] = before['questions'][0]
        self.request.assert_not_called()
