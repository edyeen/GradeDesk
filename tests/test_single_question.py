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


if __name__ == '__main__':
    unittest.main()
