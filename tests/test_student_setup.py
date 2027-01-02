import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from PIL import Image
from core.model_registry import default_hub_config, build_hub_answer_config
from core.stat_sheet import base_image
from server import workflow_ops as wf
from server.session import WorkspaceSession


class StudentSheetTests(unittest.TestCase):
    def test_explicit_blank_overrides_coloured_print_while_legacy_can_detect(self):
        with tempfile.TemporaryDirectory() as directory:
            session = WorkspaceSession(Path(directory)/'data')
            p = Path(directory)/'blank.png'
            printed = Image.new('RGB', (300, 410), 'white')
            for top in (98, 201, 309):
                printed.paste((0, 40, 240), (60, top, 105, top + 12))
            printed.save(p)
            wf.import_setup_files(session, kind='blank', paths=[str(p)], teacher_reference=False)
            self.assertTrue(wf.detects_coloured_answers(session.project['blank']))
            with (
                patch.object(wf, '_answer_config', return_value={'url': '', 'model': 'dummy'}),
                patch.object(wf, 'validate_connection'),
                patch.object(wf, 'detects_coloured_answers', wraps=wf.detects_coloured_answers) as colour,
                patch.object(wf, '_submit_project_task', side_effect=lambda s,t,k,w: w(lambda *args:None,None)),
                patch('core.vision_layout.generate', side_effect=ValueError('offline')) as generate,
            ):
                for kwargs in ({}, {'teacher_answers':False, 'student_answer_source':False},
                               {'teacher_answers':True}, {'teacher_answers':False}):
                    with self.subTest(options=kwargs), self.assertRaisesRegex(ValueError, 'offline'):
                        wf.start_analyze_task(session, None, **kwargs)
                    self.assertEqual('忠实提取教师' in generate.call_args.args[2],
                                     kwargs.get('teacher_answers', False))
                colour.assert_not_called()
                session.project.pop('teacher_answer_source')
                with self.assertRaisesRegex(ValueError,'offline'):
                    wf.start_analyze_task(session, None)
                colour.assert_called_once()
                self.assertIn('忠实提取教师', generate.call_args.args[2])

    def test_stream_analysis_only(self):
        hub = default_hub_config()
        hub['vendors']['dashscope']['key'] = 'test'
        for limit in (60, 600):
            cfg = build_hub_answer_config(hub, {'timeout_seconds': limit})
            self.assertTrue(cfg['stream'])
            self.assertEqual(cfg['thinking_mode'], 'off')
            self.assertEqual(cfg['timeout_seconds'], limit)

    def test_student_duplex(self):
        with tempfile.TemporaryDirectory() as directory:
            session = WorkspaceSession(Path(directory)/'data')
            for index in (1, 2):
                p = Path(directory)/f'{index}.png'
                Image.new('RGB', (300, 410), 'white').save(p)
                wf.import_setup_files(session, kind='blank', paths=[str(p)], student_answer_source=True,
                                      physical=True, append=index==2)
            setup = wf.get_setup_state(session)
            self.assertTrue(setup['student_answer_source'])
            self.assertFalse(setup['teacher_answers'])
            self.assertEqual(len(setup['blank']), 2)
            for page in session.project['blank']:
                self.assertNotIn('paper_reference', page)
                with self.assertRaises(ValueError):
                    base_image(page)
            with (
                patch.object(wf, '_answer_config', return_value={'url': '', 'model': 'dummy'}),
                patch.object(wf, 'validate_connection'),
                patch.object(wf, 'detects_coloured_answers', side_effect=AssertionError),
                patch.object(wf, '_submit_project_task', side_effect=lambda s,t,k,w: w(lambda *args:None,None)),
                patch('core.vision_layout.generate', side_effect=ValueError('offline')) as generate,
            ):
                with self.assertRaisesRegex(ValueError,'offline'):
                    wf.start_analyze_task(session, None)
                self.assertIn('独立解题', generate.call_args.args[2])
            session.project['questions'] = [{'id':'1'}]
            with self.assertRaises(ValueError):
                wf.import_setup_files(session, kind='blank', paths=[str(p)], append=True)

    def test_save_header_keeps_others_pending(self):
        with tempfile.TemporaryDirectory() as directory:
            session = WorkspaceSession(Path(directory)/'data')
            room = dict(id='r', students=[dict(id='a',name='甲'),dict(id='b',name='乙')])
            session.project.update(batches=[dict(id='batch', classroom={'id':'r'})],
                                   submissions=[dict(batch_id='batch'), dict(batch_id='batch')])
            with (
                patch.object(session.class_register,'list',return_value=[room]),
                patch.object(wf,'_checkpoint'),
                patch.object(wf,'get_batches_state'),
                patch.object(session,'state_summary'),
            ):
                wf.save_batch_pairing(session, 'batch', assignments={'0':'a'}, absent_student_ids=[])
                first, second = session.project['submissions']
                self.assertEqual(first['student_name'], '甲')
                self.assertFalse(wf.pairing_locked(second))
                with self.assertRaises(ValueError):
                    wf.save_batch_pairing(session,'batch',assignments={'0':'a','1':'a'},absent_student_ids=[])
