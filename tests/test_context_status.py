"""匿名离线回归：识题资料状态缺损只能由教师逐题解除。"""
import copy
import json
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from core import engine
from core.answers import fill_missing_answers, generate_answers
from server import workflow_ops as wf


def question(page=1, label='1', **changes):
    row = dict(id='Q'+label, page=page, label=label, type='填空题', prompt='2 + 3',
               answer='5', rubric='结果正确', needs_context=False)
    row.update(changes)
    return row


def validate(*rows):
    return engine.validate_questions({'questions': list(rows)}, 10)['questions']


def session_for(*rows):
    return SimpleNamespace(project=dict(questions=list(rows), blank=[{}]), _lock=threading.RLock(),
                           checkpoint=Mock(), state_summary=Mock(return_value={}))


class ContextStatusTests(unittest.TestCase):
    def test_step_one_through_disk_save_and_step_two(self):
        from tempfile import TemporaryDirectory
        import numpy as np
        from core.geometry import encode
        from core.project_store import load_project
        from server.session import WorkspaceSession

        with TemporaryDirectory() as root:
            session = WorkspaceSession(root)
            page = encode(np.full((240, 180, 3), 255, np.uint8))
            session.project['blank'] = [dict(page) for _ in range(10)]
            replies = []
            for n in range(1, 11):
                q = question(n, bbox=[.2, .2, .6, .3])
                if n == 9:
                    del q['needs_context']
                replies.append((json.dumps({'questions': [q]}), {}))
            tasks = Mock()
            tasks.submit.side_effect = lambda kind, work, **kw: work(Mock(), threading.Event())
            with patch.object(wf, '_answer_config', return_value={'model': 'mock'}), \
                    patch.object(wf, 'validate_connection'), patch('core.engine.call_model', side_effect=replies), \
                    patch('core.vision_layout.primary_layout', side_effect=lambda qs, *args: (qs, [], '')):
                result = wf.start_analyze_task(session, tasks, teacher_answers=True)
            self.assertEqual(result['question_count'], 10)
            status = wf.bulk_confirm_questions(session)
            self.assertEqual(status['confirmed'], 9)
            self.assertEqual(status['skipped'], 1)
            saved = load_project(session.path)['questions']
            self.assertEqual([q['page'] for q in saved if not q['confirmed']], [9])
            self.assertIn('第9页', saved[8]['context_note'])
            self.assertTrue(saved[8]['context_status_error'])
            wf.update_question(session, 'P9:Q1', dict(confirm=True, needs_context=False))
            persisted = load_project(session.path)['questions']
            self.assertTrue(all(q['confirmed'] for q in persisted))
            self.assertNotIn('context_status_error', persisted[8])

    def test_ten_pages_keep_neighbours_and_last_page(self):
        pages = [dict(tag=f'空白卷第{i}页') for i in range(1, 11)]
        replies = []
        for i in range(1, 11):
            rows = [question(i)]
            if i == 9:
                bad = question(i, '2', confirmed=True, context_note='请核对插图')
                del bad['needs_context']
                rows.extend([bad, question(i, '3', needs_context='false'), question(i, '4')])
            replies.append((json.dumps({'questions': rows, 'notes': '图形题' if i == 9 else ''}), {}))
        records = []
        with patch('core.engine.call_model', side_effect=replies):
            data = generate_answers({}, '', pages, 10, records.append)
        self.assertEqual(len(records), 10)
        qs = data['questions']
        self.assertEqual(len(qs), 13)
        self.assertEqual(qs[-1]['id'], 'P10:Q1')
        self.assertEqual([q['id'] for q in qs if q['needs_context']], ['P9:Q2', 'P9:Q3'])
        self.assertTrue(all(not q['confirmed'] for q in qs))
        self.assertIn('图形题', data['notes'])
        for q, reason in zip(qs[9:11], ('缺失', '类型异常')):
            note = engine.answer_reason(q)
            self.assertEqual(note.count('第9页'), 1)
            self.assertIn(q['label'], note)
            self.assertIn(reason, note)
            self.assertIn('保存并确认此题', note)
            self.assertEqual((q['answer'], q['rubric']), ('5', '结果正确'))
        self.assertIn('请核对插图', qs[9]['context_note'])

    def test_no_truthiness_or_masking_by_text_coercion(self):
        for value in (None, 0, 1, 'true', 'false', '', [], {}):
            with self.subTest(value=value):
                q, = validate(question(id='Q1', needs_context=value, label='', rubric=None, context_note=[]))
                self.assertIs(q['needs_context'], True)
                self.assertIn('类型异常', engine.answer_reason(q))
                self.assertIn('Q1', engine.answer_reason(q))
                self.assertFalse(q['confirmed'])

    def test_structural_errors_still_fail(self):
        bad = question(needs_context=None)
        for rows, reason in [([], '没有识别'), ([bad, None], '题目格式'), ([bad, question()], '重复'),
                             ([dict(bad, id='')], '题号'), ([dict(bad, page=True)], '页码'),
                             ([dict(bad, page=11)], '页码')]:
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                validate(*copy.deepcopy(rows))
        for data, reason in [({'questions': {}}, '列表'), ({'questions': [question(2)]}, '其他页')]:
            with patch('core.engine.call_model', return_value=(json.dumps(data), {})), \
                    self.assertRaisesRegex(ValueError, reason):
                generate_answers({}, '', [{}], 1, lambda _: None)

    @patch.object(wf, 'get_questions_state', return_value={})
    def test_batch_override_save_and_individual_resolution(self, _state):
        rows = validate(question(), question(label='2', needs_context=True, context_note='缺图'),
                        question(label='3', needs_context=None))
        session = session_for(*json.loads(json.dumps(rows)))
        good, normal, bad = session.project['questions']
        result = wf.bulk_confirm_questions(session)
        self.assertEqual((result['confirmed'], result['skipped']), (1, 2))
        self.assertTrue(good['confirmed'])
        self.assertEqual(engine.answer_reason(normal), '缺图')
        result = wf.bulk_confirm_questions(session, override_ids=['Q2','Q3'])
        self.assertEqual((result['confirmed'], result['skipped']), (1, 1))
        self.assertEqual(normal['teacher_override_note'], '缺图')
        self.assertTrue(normal['confirmed'])
        before = copy.deepcopy(bad)
        for payload in [dict(confirm=True), dict(confirm=True, needs_context=False, answer=''),
                        dict(confirm=True, needs_context=False, rubric=' '), dict(confirm=True, needs_context=0),
                        dict(confirm=True, needs_context=False, rubric='待确认'),
                        dict(confirm=True, needs_context=False, answer=None),
                        dict(confirm=True, needs_context=None), dict(confirm=False, needs_context=False)]:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                wf.update_question(session, 'Q3', payload)
            self.assertEqual(bad, before)
        wf.update_question(session, 'Q3', dict(confirm=False, answer='五', needs_context=True))
        self.assertEqual(wf.bulk_confirm_questions(session, override_ids=['Q3'])['skipped'], 1)
        wf.update_question(session, 'Q3', dict(confirm=True, needs_context=False))
        self.assertTrue(bad['confirmed'])
        self.assertFalse(bad['needs_context'])
        self.assertEqual(bad['teacher_override_note'], before['context_note'])
        self.assertEqual(engine.answer_reason(bad), '已确认')
        self.assertEqual(bad['answer'], '五')
        self.assertTrue(good['confirmed'] and normal['confirmed'])

    def test_model_supplement_cannot_clear_hold(self):
        q, = validate(question(needs_context=0))
        reply = dict(items=[dict(id='Q1', needs_context=False, answer='五', rubric='数值', evidence_pages=[])])
        with patch('core.engine.call_model', return_value=(json.dumps(reply), {})):
            changes = fill_missing_answers({}, [{}], [q], lambda _: None)
        q.update(changes['Q1'])
        self.assertEqual(q['answer'], '五')
        self.assertTrue(q['needs_context'])
        self.assertIn('类型异常', engine.answer_reason(q))
        self.assertFalse(q['confirmed'])
        reply = dict(items=[dict(id='Q1', needs_context=True, context_note='缺插图')])
        with patch('core.engine.call_model', return_value=(json.dumps(reply), {})):
            q.update(fill_missing_answers({}, [{}], [q], lambda _: None)['Q1'])
        self.assertIn('缺插图', engine.answer_reason(q))
        self.assertIn('类型异常', engine.answer_reason(q))

    def test_legacy_bulk_and_override_leave_bad_question_pending(self):
        from app import App
        good, normal, bad = validate(question(), question(label='2', needs_context=True),
                                     question(label='3', needs_context='true'))
        app = Mock(project={'questions': [good, normal, bad]})
        app.locked.return_value = False
        app.qtree.selection.return_value = ['Q2', 'Q3']
        with patch('app.messagebox.askyesno', return_value=True):
            App.bulk_answers(app)
            self.assertTrue(good['confirmed'])
            self.assertFalse(normal['confirmed'])
            App.override_answers(app)
        self.assertTrue(normal['confirmed'])
        self.assertFalse(bad['confirmed'])
        self.assertTrue(bad['needs_context'])
        app.invalidate.reset_mock()
        app.qtree.selection.return_value = ['Q3']
        with patch('app.messagebox.showinfo'):
            App.override_answers(app)
        app.invalidate.assert_not_called()

    def test_card_reuse_and_local_key_do_not_waive_individual_check(self):
        import numpy as np
        from core.card_layout import check_key, merge_answers, parse_pasted_answers
        for partial in (True, False):
            with self.subTest(partial=partial):
                template = [question(layout_source='card_print', omr_boxes=[[.1,.1,.2,.2],[.2,.1,.3,.2]])]
                if partial:
                    template.append(question(label='2', answer='B', confirmed=True))
                incoming = validate(question(needs_context=0, answer='A'))
                merged = merge_answers(template, incoming)
                if partial:
                    self.assertTrue(merged[1]['confirmed'])
                q = merged[0]
                with patch('core.omr.read', return_value=('A', [], None)):
                    check_key(np.zeros((40,40), np.uint8), [q])
                self.assertTrue(q['needs_context'])
                self.assertEqual(parse_pasted_answers('1. B', [q]), 1)
                self.assertEqual(q['answer'], 'B')
                self.assertFalse(q['confirmed'])
                self.assertTrue(q['needs_context'])
                self.assertIn('类型异常', engine.answer_reason(q))

    def test_demo_answers_remain_pending(self):
        from core.demo_answers import read_demo
        rows = validate(question(needs_context=None), question(label='2', answer='', needs_context=None),
                        question(label='3', answer=''))
        with patch('core.demo_answers.decode'), patch('core.demo_answers.check_key'), \
                patch('core.engine.call_model', return_value=('{"answers":{"Q1":"五","Q2":"五","Q3":"五"}}', {})):
            result = read_demo(dict(model='mock'), rows, [{'image':'mock'}], Mock(), Mock(), threading.Event())
        self.assertEqual(result['questions'][:2], rows[:2])
        for item in result['questions'][:2]:
            self.assertTrue(item['needs_context'])
            self.assertIn('类型异常', engine.answer_reason(item))
            self.assertFalse(item['confirmed'])
        self.assertEqual(result['questions'][2]['answer'],'五')
