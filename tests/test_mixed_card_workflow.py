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

    def test_grouped_blank_uses_task_and_number_for_repeated_labels(self):
        self.p['blank'][0].pop('student_card_template')
        self.p['submissions'] = []
        for source in ('blank','demo','key'):
            with self.subTest(source=source):
                self.p['questions'] = layout()[0]
                page = dict(self.p['blank'][0],answer_key=True)
                if source == 'blank':
                    page.update(card_paper='blank')
                if source == 'demo':
                    page.update(teacher_demo=True)
                self.p['context'] = [page]
                result = wf.start_analyze_task(self.s,InlineTasks())
                self.assertEqual(result['matched_count'],22)
                self.assertEqual([q['answer'] for q in self.p['questions']],[i['answer'] for i in self.items])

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

    def incomplete(self):
        # 二·任务二仅有 3、4、6。其余组的小题号可重复。
        self.rows[:] = [q for q in self.rows if q['group'] != '二·任务二' or q['label'] in ('3','4','6')]
        for i in (9,11,12,13,16,17,18):
            self.rows[i]['card_number_pending'] = True
        outcome = wf.start_analyze_task(self.s,InlineTasks())
        self.assertEqual((outcome['question_count'],outcome['matched_count'],outcome['pending_count']),(19,12,7))
        self.p['drafts'][-1].pop('generated_ids')  # 兼容上一版的原试题解题草稿
        self.request.reset_mock()
        self.assertTrue(wf.get_setup_state(self.s)['can_redetect_card'])
        self.assertEqual(wf.get_setup_state(self.s)['retry_answers'],12)
        return wf.get_questions_state(self.s)['layout_token']

    def retry(self, token, mode='locate_solve'):
        return wf.start_analyze_task(self.s,InlineTasks(),card_retry=mode,layout_token=token)

    def test_retry_from_legacy_draft_locates_and_solves_atomically(self):
        token = self.incomplete()
        before = deepcopy(self.p)
        rows = layout()[0]
        for i,q in enumerate(rows):
            q['id'] = f'new-{i}'
        with patch('core.student_card_layout.build_student_card_layout',
                   return_value=(deepcopy(self.p['blank']),rows)), patch.object(
                       wf,'_answer_config',return_value=dict(model='new-model', url='https://example.invalid',key='fake')):
            result = self.retry(token)
        self.assertEqual(result,dict(question_count=22,matched_count=22,pending_count=0))
        self.assertEqual([q['answer'] for q in self.p['questions']],[item['answer'] for item in self.items])
        self.assertEqual(self.p['submissions'],before['submissions'])
        self.assertEqual(self.p['context'],before['context'])
        self.assertEqual(self.request.call_count,1)
        config,_,pages = self.request.call_args.args
        self.assertEqual(config['model'],'new-model')
        self.assertEqual(len(pages),1)
        self.assertEqual(pages[0]['tag'],'原试题第1页')
        self.assertEqual(wf.get_setup_state(self.s)['retry_answers'],22)
        with self.assertRaisesRegex(ValueError,'刷新'):
            self.retry(token)

    def test_redetect_reuses_only_unique_draft_answers_without_call(self):
        token = self.incomplete()
        rows = layout()[0]
        for i,q in enumerate(rows):
            q['id'] = f'new-{i}'
        with patch('core.student_card_layout.build_student_card_layout',return_value=(deepcopy(self.p['blank']),rows)):
            wf.redetect_card(self.s,token)
        self.assertEqual(len(self.p['questions']),22)
        self.assertEqual(wf.get_setup_state(self.s)['retry_answers'],12)
        for q,item in zip(self.p['questions'],self.items):
            if q['answer']:
                self.assertEqual(q['answer'],item['answer'])
        self.request.assert_not_called()

    def test_retry_does_not_erase_answers_on_error_cancel_or_stale_card(self):
        token = self.incomplete()
        original = deepcopy(self.p)
        def cancel(config, *_):
            config['_cancel_event'].set()
            return '',{}
        with patch('core.student_card_layout.build_student_card_layout',
                   return_value=(deepcopy(self.p['blank']),layout()[0])):
            self.request.side_effect=ValueError('模型不可用')
            with self.assertRaisesRegex(ValueError,'模型不可用'):
                self.retry(token)
            self.request.side_effect=cancel
            self.assertIsNone(self.retry(token))
            self.assertEqual(self.p,original)
            self.request.side_effect=None
            with patch.object(wf,'_checkpoint',side_effect=OSError('disk')):
                with self.assertRaises(OSError):
                    self.retry(token)
            self.assertEqual(self.p,original)

    def test_重新解题失败保留十八题手动重试只补四题(self):
        missing = {5, 9, 15, 19}
        first = [item for i, item in enumerate(self.items) if i not in missing]
        rest = [item for i, item in enumerate(self.items) if i in missing]
        self.request.return_value = (json.dumps(dict(items=first)), {})
        initial = wf.start_analyze_task(self.s, InlineTasks())
        self.assertEqual(initial['matched_count'], 18)
        self.p['questions'][0].update(confirmed=True, answer='teacher')
        saved = deepcopy(self.p['questions'])
        token = wf.get_questions_state(self.s)['layout_token']
        self.request.reset_mock()
        raw = json.dumps(dict(items=rest, answers=first))
        self.request.return_value = (raw, dict(output=raw))
        with self.assertRaisesRegex(ValueError, '多份'):
            self.retry(token, 'solve')
        self.request.assert_called_once()
        self.assertEqual(self.p['questions'], saved)
        self.assertEqual(self.p['records'][-1]['output'], '')
        self.request.reset_mock()
        raw = json.dumps(dict(data=dict(questions=rest[::-1])))
        self.request.return_value = (raw, dict(output=raw))
        result = self.retry(token, 'solve')
        self.request.assert_called_once()
        self.assertEqual(result['matched_count'], 4)
        self.assertEqual(sum(bool(q['answer']) for q in self.p['questions']), 22)
        for i, q in enumerate(self.p['questions']):
            if i in missing:
                self.assertEqual(q['answer'], self.items[i]['answer'])
                self.assertFalse(q['confirmed'])
            else:
                self.assertEqual(q, saved[i])

    def test_solve_again_skips_edits_missing_response_and_pending_groups(self):
        self.incomplete()
        questions = self.p['questions']
        questions[0].update(confirmed=True,answer='teacher')
        questions[1].update(answer='manual',card_layout_edited=True)
        self.assertFalse(wf.get_setup_state(self.s)['can_redetect_card'])
        token=wf.get_questions_state(self.s)['layout_token']
        with self.assertRaisesRegex(ValueError,'保留'):
            self.retry(token)
        self.request.assert_not_called()
        before = deepcopy(questions)
        self.request.return_value=(json.dumps(dict(items=[dict(self.items[3],answer='new')])),{})
        result = self.retry(token,'solve')
        self.assertEqual(result['matched_count'],1)
        for i,q in enumerate(self.p['questions']):
            if i == 3:
                self.assertEqual(q['answer'],'new')
            else:
                self.assertEqual(q,before[i])

    def test_retry_never_sends_student_card_on_wrong_source(self):
        token = self.incomplete()
        self.p['context'][0].pop('card_paper')
        with self.assertRaisesRegex(ValueError,'对应试题'):
            self.retry(token)
        self.request.assert_not_called()

    def test_weaker_redetection_is_not_committed_or_sent(self):
        token = self.incomplete()
        before = deepcopy(self.p)
        for rebuild in (layout()[0][:1], layout()[0]):
            rebuild[0]['label']='99'
            with patch('core.student_card_layout.build_student_card_layout', return_value=(self.p['blank'],rebuild)):
                with self.assertRaisesRegex(ValueError,'保留'):
                    wf.redetect_card(self.s,token)
                with self.assertRaisesRegex(ValueError,'保留'):
                    self.retry(token)
                self.assertEqual(before,self.p)
        self.request.assert_not_called()

    def test_electronic_keys_are_never_independent_solve_candidates(self):
        from server.card_groups import generated_ids
        self.incomplete()
        draft = deepcopy(self.p['drafts'][0])
        draft['data']['notes']='按电子答案生成 1 道候选答案，请逐题核对后确认。'
        draft['data']['questions']=draft['data']['questions'][:1]
        self.p['drafts'].insert(0,draft)
        self.assertEqual(len(generated_ids(self.p)),11)
        self.assertNotIn(self.p['questions'][0]['id'], generated_ids(self.p))
        self.assertFalse(wf.get_setup_state(self.s)['can_redetect_card'])
