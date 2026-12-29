"""合成空白卡和整叠底图，禁止真实请求。"""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

import cv2

from test_card_ai_layout import LayoutFixture, row
from core import card_ai_layout as ai
from core.geometry import decode, encode
from core.layout_approval import approve
from server import card_ai, workflow_ops as wf
from server.question_batch import layout_token
from server.session import WorkspaceSession


def item(label, y, group='二·任务一'):
    _,group,label,_,area,number = row(0,label,y,group)
    return [group,label,area,number,[]]


class RedoTests(LayoutFixture, TestCase):
    def setUp(self):
        self.engine_call = ai.engine.call_model
        super().setUp()
        self.page.pop('student_card_template')
        self.p['context'][0].update(teacher_demo=True,answer_key=True)
        self.output = [item('2',401),item('1',305),item('3',490)]

    def model(self,config,prompt,pages):
        self.assertEqual(ai.REDO_TASK,prompt)
        return super().model(config,prompt,pages)

    def prepare(self):
        self.token = layout_token(self.s)
        self.preview = card_ai.preview(self.s,self.token,redo=True)
        self.assertTrue(self.preview['redo'])
        self.payload = dict(layout_token=self.token,preview_id=self.preview['preview_id'],consent=True)

    def propose(self):
        self.prepare()
        result = self.start()
        self.apply = dict(layout_token=self.token,proposal_id=result['proposal_id'],
                          ids=[c['id'] for c in result['changes'] if not c['locked']])
        return result['changes']

    def undo(self,res):
        return wf.edit_question_batch(self.s,dict(action='undo',layout_token=res['questions']['layout_token'],
                                                  undo_id=res['undo_id']))

    def test_header_below_default_top_mask_is_private_and_changing_it_revokes_consent(self):
        # 顶边默认只遮 14%。放在 20% 处的独立卷头也必须被遮住。
        im = decode(self.page)
        im[200:220,230:450] = 0
        self.page.update(encode(im), header_box=[.23,.20,.45,.22])
        self.prepare()
        preview = decode(dict(image=self.preview['images'][0].split(',')[1]))
        self.assertTrue((preview[200:220,230:450] == 255).all())
        self.assertTrue((decode(self.page)[200:220,230:450] == 0).all())
        self.assertTrue((preview[310:330,160:170] == 0).any())
        self.page['header_box'][3] = .24
        with self.assertRaises(ValueError):
            self.start()
        self.call.assert_not_called()

    def test_blank_demo_no_questions_same_number_across_sections_and_undo(self):
        self.p.update(questions=[],notes='原有备注')
        self.output = [item('1',305,'一'),item('1',401,'二')]
        changes = self.propose()
        self.assertEqual(['一·1','二·1'],[q['after'] for q in changes])
        self.assertFalse(self.p['questions'])
        res = card_ai.apply_selected(self.s,self.apply)
        self.assertEqual(len(self.p['questions']),2)
        self.assertTrue(all(not q['answer'] and not q['confirmed'] for q in self.p['questions']))
        self.undo(res)
        self.assertEqual(self.p['questions'],[])
        self.assertEqual(self.p['notes'],'原有备注')
        with self.assertRaises(ValueError):
            self.undo(res)

    def test_spatial_pair_not_model_order_keep_points_and_missing_question(self):
        self.page['student_card_template'] = True
        self.qs[0].update(label='1',paper_points=2.5,card_number_source='printed',card_number_pending=False)
        self.qs[1].update(label='2',paper_points=4)
        self.output[1][2][0] = 199
        changes = self.propose()
        self.assertEqual([c['id'] for c in changes[:2]],['2','1'])
        self.assertEqual(changes[1]['old_write_box'],self.qs[0]['write_box'])
        self.assertEqual(changes[1]['kind'],'box')
        self.apply['ids'] = ['1',changes[2]['id']]
        res = card_ai.apply_selected(self.s,self.apply)
        restored = WorkspaceSession(self.root/'reopen')
        restored.open_project(str(self.s.path))
        one,two,three = restored.project['questions']
        self.assertEqual((one['paper_points'],two['paper_points']),(2.5,4))
        self.assertEqual(one['write_box'][0],.199)
        self.assertEqual(two,self.qs[1])
        self.assertFalse(three['answer'])
        self.undo(res)
        self.assertEqual(self.p['questions'],self.qs)

    def test_number_swap_must_not_leak_answers_or_apply_half(self):
        self.qs[0].update(label='1',paper_points=2)
        self.output = [item('1',401),item('2',305)]
        self.propose()
        with self.assertRaisesRegex(ValueError,'题号重复'):
            card_ai.apply_selected(self.s,dict(self.apply,ids=['2']))
        card_ai.apply_selected(self.s,self.apply)
        self.assertEqual([q['label'] for q in self.p['questions']],['2','1'])
        self.assertEqual(self.p['questions'][0]['paper_points'],2)

    def test_locked_manual_answer_and_unmatched_are_not_editable(self):
        for changes in (dict(confirmed=True),dict(layout_source='manual'),dict(card_layout_edited=True),
                        dict(card_number_source='teacher'),dict(answer='B',rubric='教师规则')):
            with self.subTest(changes=changes):
                self.p['questions'] = deepcopy(self.qs)
                self.p['questions'][0].update(changes)
                self.output = [item('9',305)]
                one,two = self.propose()
                self.assertTrue(one['locked'])
                self.assertEqual(two['kind'],'keep')
                for k in ('1','2'):
                    with self.assertRaises(ValueError):
                        card_ai.apply_selected(self.s,dict(self.apply,ids=[k]))

    def test_approved_or_graded_compare_only(self):
        for graded in (True,False):
            self.p['runs'] = [{'results':[{'manual':True}]}] if graded else []
            if not graded:
                approve(self.p)
            before = deepcopy(self.p)
            changes = self.propose()
            self.assertTrue(self.preview['read_only'])
            self.assertTrue(all(c['locked'] for c in changes))
            with self.assertRaisesRegex(ValueError,'只允许对照'):
                card_ai.apply_selected(self.s,dict(self.apply,ids=[changes[-1]['id']]))
            for k in ('questions','runs','revision','blank'):
                self.assertEqual(self.p[k],before[k])

    def test_independent_option_cells_type_confirmation_and_bad_order(self):
        self.p['questions'] = []
        im = decode(self.page)
        for x in (190,238):
            cv2.rectangle(im,(x,305),(x+31,330),(0,0,0),2)
        self.page.update(encode(im))
        options = [['A',[190,305,221,330]],['B',[238,305,269,330]]]
        self.output = [['','1',[190,305,269,330],[155,309,175,331],options[::-1]]]
        self.assertFalse(self.propose())
        self.output[0][-1] = options
        with patch('core.omr.detect',side_effect=AssertionError('不能依赖本地检出')):
            change, = self.propose()
        with self.assertRaisesRegex(ValueError,'单选或多选'):
            card_ai.apply_selected(self.s,self.apply)
        params = dict(self.apply,types={change['id']:'涂卡多选'})
        card_ai.apply_selected(self.s,params)
        q, = self.p['questions']
        self.assertEqual(q['omr_boxes'][1],[.238,.305,.269,.33])
        self.assertEqual(q['type'],'涂卡多选')

    def test_student_pair_cleanup_undo_restores_exact_template(self):
        self.p['questions'] = []
        self.page.update(student_card_template=True,local_ocr=['缓存'])
        im = decode(self.page)
        for x in (190,238):
            cv2.rectangle(im,(x,305),(x+31,330),(0,0,0),2)
        self.page.update(encode(im))
        self.s.checkpoint()
        original = deepcopy(self.page)
        self.output = [['二','1',[190,305,269,330],[155,309,175,331],
                        [['A',[190,305,221,330]],['B',[238,305,269,330]]]]]
        change, = self.propose()
        def change_pixels(rgb,light,targets):
            rgb[310:320,195:203] = 0
        with patch('core.card_gaps.clear_fills',side_effect=change_pixels):
            res = card_ai.apply_selected(self.s,dict(self.apply,types={change['id']:'涂卡单选'}))
        self.assertNotIn('local_ocr',self.p['blank'][0])
        self.assertFalse((decode(self.p['blank'][0]) == im).all())
        self.undo(res)
        self.assertTrue((decode(self.p['blank'][0]) == im).all())
        self.assertEqual(self.p['blank'],[original])
        self.assertEqual(self.p['questions'],[])

    def test_no_model_consent_or_changed_config(self):
        with patch.object(wf,'_answer_config',return_value={}):
            with self.assertRaises(ValueError):
                self.prepare()
        self.prepare()
        self.payload['consent'] = False
        with self.assertRaises(ValueError):
            self.start()
        self.payload['consent'] = True
        self.s.model_profile['fields']['mode_flash_key'] = 'different'
        with self.assertRaises(ValueError):
            self.start()
        self.call.assert_not_called()
        self.propose()
        self.s.model_profile['fields']['mode_flash_key'] = 'switched'
        with self.assertRaises(ValueError):
            card_ai.apply_selected(self.s,self.apply)

    def test_blank_card_manual_text_edit_kept_and_separate_location_requires_empty_answer(self):
        self.qs[0].update(label='1',card_number_pending=False,card_number_source='printed')
        self.output = [item('1',700)]
        self.assertEqual(self.propose()[0]['id'],'1')
        self.assertEqual(self.apply['ids'],['1'])
        self.qs[0].update(answer='A')
        self.assertTrue(self.propose()[0]['locked'])
        self.qs[0].update(answer='')
        wf.update_question(self.s,'1',{'prompt':'教师修改题干'})
        self.assertTrue(self.propose()[0]['locked'])
        self.assertFalse(self.apply['ids'])

    def test_two_pages_consent_revoked_mid_request(self):
        self.p['blank'].append(deepcopy(self.page))
        self.prepare()
        def change_settings(config,prompt,images):
            self.p['settings']['privacy_bands'] = [20,0,0,6]
            return self.model(config,prompt,images)
        self.call.side_effect = change_settings
        with self.assertRaises(ValueError):
            self.start()
        self.assertEqual(self.call.call_count,1)
        self.assertEqual(self.p['questions'],self.qs)
        self.assertIsNone(self.s._card_ai_proposal)

    def test_two_page_preview_matches_transport_without_demo(self):
        back = decode(self.page)
        back[800:820,200:220] = 0
        self.p['blank'].append(encode(back,'另一面'))
        self.p['questions'] = []
        self.prepare()
        sent = []
        def transport(config,prompt,pages):
            import json
            self.assertEqual(prompt,ai.REDO_TASK)
            sent.extend(ai.engine.upload_image(p) for p in pages)
            group = '一' if len(sent)==1 else '二'
            return json.dumps({'items':[item('1',305,group)]}),dict(http_status=200)
        self.assertNotEqual(*self.preview['images'])
        self.call.side_effect = self.engine_call
        with patch.object(ai.engine,'_call_model_network',side_effect=transport):
            result = self.start()
        self.assertEqual(sent,self.preview['images'])
        self.assertEqual([1,2],[c['page'] for c in result['changes']])
        self.assertEqual(['一·1','二·1'],[c['after'] for c in result['changes']])

    def test_failure_stale_and_snapshot_protection(self):
        self.propose()
        with patch.object(self.s,'checkpoint',side_effect=OSError('磁盘满')):
            with self.assertRaises(OSError):
                card_ai.apply_selected(self.s,self.apply)
        self.assertEqual(self.p['questions'],self.qs)
        self.p['questions'][0]['paper_points'] = 7
        with self.assertRaises(ValueError):
            card_ai.apply_selected(self.s,self.apply)
        self.propose()
        res = card_ai.apply_selected(self.s,self.apply)
        self.p['notes'] = '新备注'
        with self.assertRaises(ValueError):
            self.undo(res)
        self.assertEqual(self.p['notes'],'新备注')
        self.assertEqual(len(self.p['questions']),3)

    def test_ambiguity_and_empty_ink_do_not_manufacture_questions(self):
        self.output = [item('1',305),item('1',401),item('2',570),item('3',640)]
        self.assertTrue(all(c['kind']=='keep' for c in self.propose()))
        self.assertFalse(self.apply['ids'])

    def test_duplex_cancel_after_first_face(self):
        self.p['blank'].append(deepcopy(self.page))
        self.prepare()
        self.assertEqual(len(self.preview['images']),2)
        def stop(config,prompt,images):
            config['_cancel_event'].set()
            return self.model(config,prompt,images)
        self.call.side_effect = stop
        self.assertIsNone(self.start())
        self.assertEqual(self.call.call_count,1)
        self.assertEqual(self.p['questions'],self.qs)
        self.assertIsNone(self.s._card_ai_proposal)
