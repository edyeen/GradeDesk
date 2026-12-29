import tempfile
import unittest
from copy import deepcopy
from threading import Event
from unittest.mock import patch

from server import workflow_ops as wf
from server.session import WorkspaceSession
from core.demo_answers import read_demo
from core.geometry import encode
import numpy as np


class InlineTasks:
    def submit(self, kind, work, on_start, on_finish):
        on_start('demo-test')
        try:
            return work(lambda *args: None, Event())
        finally:
            on_finish('demo-test')


class DemoCardTests(unittest.TestCase):
    def test_demo_file_and_scan_replace_key_not_template(self):
        with tempfile.TemporaryDirectory() as tmp:
            from pathlib import Path
            s = WorkspaceSession(tmp)
            s.project['card_mode'] = True
            page = encode(np.full((400,300,3),255,np.uint8))
            s.project['blank'] = [page]
            path = Path(tmp) / 'demo.png'
            path.touch()
            with patch.object(wf,'load_pages',return_value=[dict(page)]):
                wf.import_setup_files(s,kind='context',paths=[str(path)],teacher_demo=True)
            self.assertTrue(s.project['context'][0]['teacher_demo'])
            self.assertTrue(s.project['context'][0]['answer_key'])
            with patch.object(wf,'capture',return_value=[dict(page)]):
                wf.import_setup_files(s,kind='context',paths=[],scan=True,answer_key=True)
            self.assertEqual(len(s.project['context']),1)
            self.assertTrue(s.project['context'][0]['teacher_demo'])
            with patch.object(wf,'load_pages',return_value=[dict(page),dict(page)]):
                with self.assertRaises(ValueError):
                    wf.import_setup_files(s,kind='context',paths=[str(path)],teacher_demo=True)
            self.assertEqual(len(s.project['context']),1)
            self.assertFalse(s.project['blank'][0].get('teacher_demo'))

    def test_read_only_demo_and_preserve_layout(self):
        page = encode(np.full((400,300,3),255,np.uint8))
        rows = [dict(id='q', label='1', page=1, type='填空题', write_box=[.1,.2,.3,.4]),
                dict(id='k', label='2', page=1, confirmed=True, answer='keep')]
        cfg = dict(url='https://dashscope.aliyuncs.com/compatible-mode/v1', model='example')
        with patch('core.engine.call_model', return_value=('{"answers":{"q":"word","k":"other"}}',{})) as call:
            out = read_demo(cfg, rows, [page], lambda r:None, lambda *a:None, Event())
        self.assertEqual(call.call_count,1)
        self.assertEqual(len(call.call_args.args[2]),1)
        self.assertTrue(call.call_args.args[0]['stream'])
        self.assertEqual([q['answer'] for q in out['questions']],['word','keep'])
        self.assertEqual(out['questions'][0]['write_box'],rows[0]['write_box'])
        self.assertNotIn('answer',rows[0])

    def test_empty_demo_response_preserves_questions(self):
        records=[]
        rows=[dict(id='q',label='1',page=1,answer='old'),dict(id='empty',label='2',page=1)]
        with patch('core.engine.call_model', return_value=('',{'error':'timeout'})):
            with self.assertRaisesRegex(ValueError,'timeout'):
                read_demo(dict(model='test'),rows,[{'image':'mock'}],records.append,lambda *a:None,Event())
        self.assertEqual(rows[0]['answer'],'old')
        self.assertEqual(records[0]['stage'],'教师示范卡 第1面')

    def test_mask_demo_for_remote_read_without_changing_local_marks(self):
        from core.geometry import decode
        page = encode(np.zeros((100,100,3),np.uint8))
        rows = [dict(id='q', label='1', page=1, type='填空题', write_box=[.1,.2,.3,.4])]
        with patch('core.engine.call_model',return_value=('{"answers":{"q":"ink"}}',{})) as call:
            read_demo(dict(model='test',_privacy_bands=(14,0,0,0)),rows,[page],
                      lambda r:None,lambda *a:None,Event())
        image = decode(call.call_args.args[2][0])
        self.assertTrue((image[:14] == 255).all())
        self.assertFalse(image[14:].any())
        self.assertFalse(decode(page).any())

    def test_handwriting_only_cards_keep_their_own_header_mask_and_no_original_layer(self):
        from core.geometry import decode
        for grouped in (False, True):
            with self.subTest(grouped=grouped), tempfile.TemporaryDirectory() as tmp:
                s = WorkspaceSession(tmp)
                s.model_profile['fields'].update(mode_connection=wf.OFFICIAL, mode_flash_key='test-only')
                page = encode(np.zeros((240,180,3),np.uint8))
                row = dict(id='q', label='1', page=1, type='填空题', write_box=[.3,.6,.7,.7],answer='')
                if grouped:
                    row.update(group='一',card_number_source='printed')
                demo = dict(page, teacher_demo=True,answer_key=True,header_box=[.5,.16,.8,.3],native_fields=['模拟卷头'])
                s.project.update(card_mode=True,blank=[dict(page,header_box=[.1,.2,.3,.4])],context=[demo],questions=[row])
                result = ('{"items":[{"group":"一","label":"1","page":1,"kind":"其他","option_count":0,'
                          '"answer":"word","needs_context":false,"context_note":""}]}'
                          if grouped else '{"answers":{"q":"word"}}')
                with patch('core.engine.call_model',return_value=(result,{})) as call:
                    wf.start_analyze_task(s,InlineTasks())
                self.assertEqual(call.call_count,1)
                sent = call.call_args.args[2][0]
                self.assertNotIn('native_fields',sent)
                self.assertEqual(decode(sent)[60,[32,75,120],0].tolist(),[255,0,255])
                self.assertFalse(decode(demo).any())

    def test_unlocated_duplex_demo_matches_each_side_even_with_extra_material(self):
        from core.geometry import decode
        from core.privacy import masked_card_sources
        page = encode(np.zeros((100,100,3),np.uint8))
        templates = [dict(page,header_box=[.1,.2,.3,.35]),dict(page,header_box=[.7,.4,.9,.5])]
        demo = dict(page,teacher_demo=True,header_box=[.4,.6,.6,.7],native_fields=['模拟文字层'])
        source = [*templates, page, demo, page, demo]
        outbound = masked_card_sources(source,templates,{'_privacy_bands':(5,0,0,0)})
        for i,item in enumerate(outbound):
            img = decode(item)
            self.assertTrue((img[:5]==255).all())
            self.assertEqual(int(img[26,20,0]),255 if i in (0,3) else 0)
            self.assertEqual(int(img[45,80,0]),255 if i in (1,5) else 0)
            self.assertEqual(int(img[65,50,0]),255 if i in (3,5) else 0)
            self.assertNotIn('native_fields',item)
        with self.assertRaisesRegex(ValueError,'页数'):
            masked_card_sources(source[:-1],templates,{})
        self.assertFalse(decode(page).any())

    def test_invalid_header_blocks_upload_instead_of_ignoring_mask(self):
        page = encode(np.zeros((100,100,3),np.uint8))
        rows = [dict(id='q',label='1',page=1)]
        for box in (False, {}, [0,0,1], [False,0,1,.2], [0,0,1,1.1]):
            with self.subTest(box=box), patch('core.engine.call_model') as call:
                with self.assertRaisesRegex(ValueError,'卷头'):
                    read_demo(dict(model='test'),rows,[page],lambda r:None,lambda *a:None,Event(),
                              header_templates=[{'header_box':box}])
                call.assert_not_called()

    def test_only_empty_targets_and_pages_preserve_edits_even_with_extra_response(self):
        rows = [
            dict(id='saved', page=1, label='1', answer='A', rubric='教师规则', confirmed=False),
            dict(id='empty', page=1, label='2', answer='', rubric='允许同义词', card_layout_edited=True),
            dict(id='locked', page=1, label='3', confirmed=True, answer='T'),
            dict(id='alternates', page=1, label='4', accepted_answers=['X']),
            dict(id='other_side', page=2, label='5', answer='已有', confirmed=False),
            dict(id='zero', page=2, label='6', answer=0),
            dict(id='override', page=2, label='7', answer='', teacher_override_note='单独核对'),
        ]
        before = deepcopy(rows)
        pages = [encode(np.full((160,120,3), level,np.uint8)) for level in (255,224)]
        pages[0].update(name='原文件名',native_fields=['附加文字'])
        reply = '{"answers":{"saved":"B","empty":"C","locked":"F","alternates":"Z","other_side":"D"}}'
        args = (pages,lambda r:None,lambda *a:None,Event())
        with patch('core.engine.call_model',return_value=(reply,{})) as model:
            result = read_demo(dict(model='test'),rows,*args)['questions']
            self.assertEqual(rows,before)
            self.assertEqual(result[0],before[0])
            self.assertEqual(result[2:],before[2:])
            self.assertEqual(result[1]['answer'],'C')
            self.assertEqual(result[1]['rubric'],'允许同义词')
            self.assertFalse(result[1]['confirmed'])
            model.assert_called_once()
            _,prompt,images = model.call_args.args
            self.assertIn('"empty"',prompt)
            for text in ('"saved"','"locked"','"alternates"','教师规则','允许同义词'):
                self.assertNotIn(text,prompt)
            self.assertEqual([p['tag'] for p in images],['教师示范卡第1面'])
            self.assertEqual(images[0]['image'],pages[0]['image'])
            self.assertNotIn('native_fields',images[0])
            self.assertNotIn('原文件名',str(images))
            with self.assertRaisesRegex(ValueError,'空题'):
                read_demo(dict(model='test'),result,*args)
            model.assert_called_once()

    def test_demo_reimport_and_edit_while_reading(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = WorkspaceSession(tmp)
            s.model_profile['fields'].update(mode_connection=wf.OFFICIAL, mode_flash_key='test-only')
            page = encode(np.full((240,180,3),255,np.uint8))
            rows = [dict(id='a',label='1',page=1,answer='A',rubric='手写规则',confirmed=False),
                    dict(id='b',label='2',page=1,answer='',rubric='')]
            s.project.update(card_mode=True,blank=[page],questions=rows)
            def add_demo():
                with patch.object(wf,'capture',return_value=[dict(page)]):
                    wf.import_setup_files(s,kind='context',paths=[],scan=True,answer_key=True)
            def edit_during_call(*args):
                s.project['questions'][1].update(answer='教师修改',rubric='保留规则')
                return '{"answers":{"a":"B","b":"C"}}',{}
            with patch('core.engine.call_model',side_effect=edit_during_call) as model:
                add_demo()
                with self.assertRaisesRegex(ValueError,'变更'):
                    wf.start_analyze_task(s,InlineTasks())
                self.assertEqual(s.project['questions'][1]['answer'],'教师修改')
                self.assertEqual(s.project['questions'][1]['rubric'],'保留规则')
                self.assertFalse(s.project.get('drafts'))
                s.project['questions'][1]['answer'] = ''
                def replace_during_call(*args):
                    s.project['context'][0]['image'] = 'changed'
                    return '{"answers":{"b":"D"}}',{}
                model.side_effect = replace_during_call
                with self.assertRaisesRegex(ValueError,'变更'):
                    wf.start_analyze_task(s,InlineTasks())
                self.assertFalse(s.project.get('drafts'))
                self.assertEqual(s.project['questions'][1]['answer'],'')
                add_demo()
                model.side_effect = None
                model.return_value = '{"answers":{"a":"B","b":"C"}}',{}
                result = wf.start_analyze_task(s,InlineTasks())
                self.assertEqual(result['matched_count'],1)
                kept = deepcopy(s.project['questions'])
                self.assertEqual([q['answer'] for q in kept],['A','C'])
                self.assertEqual([q['rubric'] for q in kept],['手写规则','保留规则'])
                add_demo()
                with self.assertRaisesRegex(ValueError,'空题'):
                    wf.start_analyze_task(s,InlineTasks())
                self.assertEqual(model.call_count,3)
                self.assertEqual(s.project['questions'],kept)
                self.assertEqual(len(s.project['drafts']),1)
