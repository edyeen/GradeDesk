import json
import unittest
from unittest.mock import patch

from core.single_question import recognize_question, recognize_questions


class SingleQuestionTests(unittest.TestCase):
    def test_recognize_cleans_placeholders_and_invalid_id(self):
        question = {
            'id': 'Q31', 'label': '第31题', 'group': '', 'type': '填空',
            'prompt': '', 'answer': '', 'rubric': '', 'needs_context': False,
            'write_box': [0.2, 0.5, 0.5, 0.56],
        }
        payload = {'items': [{
            'id': 'Q31', 'new_id': 'P1-Q4-下格', 'label': '4.下格', 'group': '二年级第一学期练习15',
            'type': '十字数阵填数', 'prompt': '把3、4、6、7填入空格，使横行竖列和为16',
            'answer': '4', 'rubric': '该格填4得1分，其他不得分。', 'needs_context': False,
        }]}
        with patch('core.engine.call_model', return_value=(json.dumps(payload), {})):
            patch_result = recognize_question({}, question, [], lambda r: None)
        self.assertEqual(patch_result['id'], 'P1-Q4-下格')
        self.assertEqual(patch_result['label'], '4.下格')
        self.assertEqual(patch_result['answer'], '4')
        self.assertEqual(patch_result['rubric'], '该格填4得1分，其他不得分。')
        self.assertEqual(question['id'], 'Q31')

    def test_placeholder_answer_and_bad_id_are_rejected(self):
        question = {'id': 'Q31', 'label': '第31题', 'answer': '', 'rubric': ''}
        payload = {'items': [{
            'id': 'Q31', 'new_id': '非法/ID?', 'label': '4.下格', 'answer': '可填写多种合理答案',
            'rubric': '例如：拼写完全正确得满分，大小写不敏感', 'needs_context': False,
        }]}
        with patch('core.engine.call_model', return_value=(json.dumps(payload), {})):
            patch_result = recognize_question({}, question, [], lambda r: None)
        self.assertEqual(patch_result['id'], 'Q31')
        self.assertEqual(patch_result['answer'], '')
        self.assertEqual(patch_result['rubric'], '')

    def test_missing_context_clears_answer(self):
        question = {'id': 'Q31', 'label': '第31题', 'answer': '', 'rubric': ''}
        payload = {'items': [{
            'id': 'Q31', 'label': '4.下格', 'answer': '4', 'rubric': '得分',
            'needs_context': True, 'context_note': '缺少听力材料',
        }]}
        with patch('core.engine.call_model', return_value=(json.dumps(payload), {})):
            patch_result = recognize_question({}, question, [], lambda r: None)
        self.assertTrue(patch_result['needs_context'])
        self.assertEqual(patch_result['answer'], '')
        self.assertEqual(patch_result['rubric'], '')
        self.assertEqual(patch_result['context_note'], '缺少听力材料')

    def test_multiple_items_rejected_for_single(self):
        question = {'id': 'Q31'}
        with patch('core.engine.call_model', return_value=('{"items":[{},{}]}', {})):
            with self.assertRaises(ValueError):
                recognize_question({}, question, [], lambda r: None)

    def test_recognize_questions_keeps_one_to_one_mapping(self):
        questions = [{'id': 'Q31', 'page': 1, 'write_box': [0.2, 0.4, 0.5, 0.45]},
                     {'id': 'Q32', 'page': 1, 'write_box': [0.2, 0.5, 0.5, 0.55]}]
        payload = {'items': [
            {'id': 'Q32', 'new_id': 'P1-Q4-右格', 'label': '4.右格', 'answer': '7',
             'rubric': '该格填7得1分', 'needs_context': False},
            {'id': 'Q31', 'new_id': 'P1-Q4-下格', 'label': '4.下格', 'answer': '4',
             'rubric': '该格填4得1分', 'needs_context': False},
        ]}
        with patch('core.engine.call_model', return_value=(json.dumps(payload), {})):
            results = recognize_questions({}, questions, [], lambda r: None)
        self.assertEqual([r['question_id'] for r in results], ['Q31', 'Q32'])
        self.assertEqual(results[0]['patch']['id'], 'P1-Q4-下格')
        self.assertEqual(results[0]['patch']['answer'], '4')
        self.assertEqual(results[1]['patch']['id'], 'P1-Q4-右格')
        self.assertEqual(results[1]['patch']['answer'], '7')

    def test_recognize_questions_rejects_unknown_or_missing_id(self):
        questions = [{'id': 'Q31'}, {'id': 'Q32'}]
        for items in ([{'id': 'Q31'}, {'id': 'Q99'}], [{'id': 'Q31'}]):
            with patch('core.engine.call_model', return_value=(json.dumps({'items': items}), {})):
                with self.assertRaises(ValueError):
                    recognize_questions({}, questions, [], lambda r: None)


class SingleQuestionRegradeTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        from server.session import WorkspaceSession

        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.s = WorkspaceSession(data_dir=folder)
        p = self.s.project
        p.update(
            revision=1, blank=[{'name': '第1页'}, {'name': '第2页'}], context=[{'name': '资料'}],
            questions=[
                dict(id='Q1', page=1, answer='A', rubric='A得1分', write_box=[.1, .1, .3, .3], confirmed=True),
                dict(id='Q2', page=2, answer='', rubric='', needs_context=True,
                     write_box=[.4, .1, .6, .3], confirmed=False),
            ],
            submissions=[dict(id='s0', batch_id='a', mapping=[1, 2])],
            runs=[dict(revision=1, submission=0, results=[
                dict(id='Q1', page=1, verdict='correct', reviewed=True, teacher_verdict=True,
                     mark_box=[.12, .12, .16, .16], ink_bbox=[.1, .1, .3, .3]),
                dict(id='Q2', page=2, verdict='needs_review', reviewed=False, mark_box=[.45, .12, .49, .16]),
            ])],
        )
        checkpoint = patch('server.workflow_ops._checkpoint')
        checkpoint.start()
        self.addCleanup(checkpoint.stop)

    def test_recognize_one_question_keeps_other_teacher_verdict(self):
        from core.batching import latest_runs
        from server.workflow_ops import apply_recognized_questions

        apply_recognized_questions(self.s, [{
            'question_id': 'Q2',
            'patch': {'answer': 'B', 'rubric': 'B得1分', 'needs_context': False},
        }])
        self.assertEqual(self.s.project['revision'], 1)
        rows = {r['id']: r for r in latest_runs(self.s.project, 'a')[0]['results']}
        self.assertTrue(rows['Q1']['teacher_verdict'])
        self.assertTrue(rows['Q1']['reviewed'])
        self.assertFalse(rows['Q1'].get('answer_stale'))
        self.assertTrue(rows['Q2'].get('answer_stale'))

    def test_supplement_one_question_keeps_other_teacher_verdict(self):
        from core.batching import latest_runs
        from server import workflow_ops as wf

        class FakeTasks:
            def submit(self, kind, work, on_start=None, on_finish=None):
                on_start('t1')
                try:
                    return work(lambda *a: None, type('C', (), {'is_set': lambda self: False})())
                finally:
                    on_finish('t1')

        with patch('server.workflow_ops.validate_connection'), \
             patch('core.answers.fill_missing_answers', return_value={
                 'Q2': {'answer': 'B', 'rubric': 'B得1分', 'needs_context': False}}):
            wf.start_supplement_task(self.s, FakeTasks(), question_ids=['Q2'])
        self.assertEqual(self.s.project['revision'], 1)
        rows = {r['id']: r for r in latest_runs(self.s.project, 'a')[0]['results']}
        self.assertTrue(rows['Q1']['teacher_verdict'])
        self.assertTrue(rows['Q1']['reviewed'])
        self.assertFalse(rows['Q1'].get('answer_stale'))
        self.assertTrue(rows['Q2'].get('answer_stale'))

    def test_recognize_keeps_cross_page_context(self):
        from server import workflow_ops as wf

        class FakeTasks:
            def submit(self, kind, work, on_start=None, on_finish=None):
                on_start('t1')
                try:
                    return work(lambda *a: None, type('C', (), {'is_set': lambda self: False})())
                finally:
                    on_finish('t1')

        seen = []
        with patch('server.workflow_ops.validate_connection'), \
             patch('core.single_question.recognize_questions',
                   side_effect=lambda config, targets, pages, record, instructions: seen.append(pages) or []):
            wf.start_recognize_question_task(self.s, FakeTasks(), question_ids=['Q2'])
        tags = [p.get('tag') for p in seen[0]]
        self.assertIn('空白卷第1页', tags)
        self.assertIn('空白卷第2页', tags)
        self.assertIn('补充资料1（不是题目）', tags)


if __name__ == '__main__':
    unittest.main()
