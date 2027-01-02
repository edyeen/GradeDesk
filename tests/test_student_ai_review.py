"""第 4 步重判。合成学生纸面，替换网络传输，真实模型路由与任务、保存、撤销。"""
import copy
import json
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

import numpy as np

from core.geometry import encode, decode
from core.engine import apply_rubric, upload_image
from core.project_store import load_project
from server import student_ai_review as ai, review_print_ops as rp
from server.session import WorkspaceSession
from server.tasks import TaskManager


class StudentReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.s = WorkspaceSession(tmp.name)
        self.tasks = TaskManager()
        self.addCleanup(self.tasks.shutdown)
        hub = self.s.model_profile['hub']
        hub['enabled'] = True
        hub['vendors']['dashscope']['key'] = 'synthetic-primary'
        hub['vendors']['custom'].update(url='https://gateway.invalid/v1', key='synthetic-test', model='sample-vl')
        self.p = self.s.project
        img = np.full((200, 100, 3), 255, dtype=np.uint8)
        self.p.update(revision=1, blank=[dict(encode(img), header_box=[0,0,1,.18])], questions=[
            dict(id='q', label='1', type='涂卡单选', page=1, answer='A', confirmed=True,
                 write_box=[.2,.3,.6,.4], omr_boxes=[[.2,.3,.4,.4],[.4,.3,.6,.4]]),
            dict(id='t', label='2', type='填空', prompt='合成甲写出数字', answer='3', page=1,
                 write_box=[.2,.6,.8,.7], confirmed=True)],
            submissions=[], runs=[], batches=[dict(id='A',name='甲班'),dict(id='B',name='乙班')])
        for i, batch in enumerate(('A', 'B', 'A')):
            img[:30] = 8
            img[60:80,20:60] = 40 if batch == 'A' else 80
            img[120:140,20:80] = 60
            page = encode(img, '合成甲-证件号-001')
            self.p['submissions'].append(dict(name='001', batch_id=batch, student_name='合成甲',
                                              mapping=[1], pages=[page]))
            rows = [dict(id='q', page=1, verdict='correct', transcription='A', reviewed=True, auto_approved=True,
                         mark_box=[.2,.3,.4,.4], read_model='本地 OMR', omr_levels=[1,0]),
                    dict(id='t', page=1, verdict='correct', transcription='3', reviewed=True,
                         mark_box=[.3,.6,.4,.7], manual_mark=True)]
            self.p['runs'].append(dict(submission=i, revision=1, coordinate_space='template',
                                       review_pages={'1':page}, results=rows, original_results=copy.deepcopy(rows)))
        self.run = self.p['runs'][0]
        self.row = self.run['results'][0]
        self.calls = []
        self.answer = dict(verdict='incorrect', transcription='B', is_blank=False, reason='涂了 B')
        self.mock = patch('core.engine._call_model_network', side_effect=self.transport)
        self.network = self.mock.start()
        self.addCleanup(self.mock.stop)
        self.model = next(m for m in ai.models(self.s) if m['vendor']=='custom')

    def transport(self, config, prompt, pages):
        self.calls.append((config['model'], config['url'], prompt, pages))
        return json.dumps(self.answer), dict(usage={'total_tokens':17}, http_status=200)

    def body(self, scope='item', target=0):
        row = self.run['results'][target]
        return dict(run_index=0, question_id=row['id'], review_token=rp._review_token(self.s, self.run, row),
                    model=self.model, scope=scope)

    def send(self, preview):
        return ai.start(self.s, self.tasks, dict(consent=True, preview_id=preview['preview_id']))['id']

    def finish(self, task, expected='done'):
        for _ in self.tasks.iter_events(task):
            pass
        result = self.tasks.get(task)
        self.assertEqual(result['status'], expected, result.get('error'))
        return result['result']

    def suggestion(self, scope='item', target=0):
        p = ai.preview(self.s, self.body(scope, target))
        done = self.finish(self.send(p))
        return dict(proposal_id=done['proposal_id'], id=p['items'][0]['id'])

    def test_数学重判与仅改转录都使用本次规则副本(self):
        from core.subjects import SUBJECT_PRESETS
        self.p['subject_pack'] = next(p for p in SUBJECT_PRESETS if p['name'] == '数学')
        q = self.p['questions'][1]
        q.update(type='应用题', answer='1/2米', rubric='满分4分，列式3分，单位1分。得2分判半对。')
        self.answer.update(verdict='partial', transcription='1/3+1/6=1/2', reason='未写单位，通分后，得1/2。')
        with self.assertRaisesRegex(ValueError, '仅供对照'):
            ai.apply(self.s, self.suggestion(target=1))
        row = self.run['results'][1]
        self.assertEqual(row['transcription'], '3')
        q.update(type='单位选择填空', answer='A', rubric='填入单位符号，区分大小写。')
        rp.update_review_item(self.s, 0, 't', dict(transcription='a', review_token=self.body(target=1)['review_token']))
        self.assertEqual(row['transcription'], 'a')
        self.assertEqual(row['verdict'], 'needs_review')
        self.assertFalse(row.get('auto_approved'))
        self.assertNotIn('_grading_preset', q)

    def test_教师禁止半对时从预览到采纳都不改原判(self):
        q = self.p['questions'][1]
        q.update(type='材料题', prompt='概括两点', answer='甲和乙', rubric='禁止给半对。')
        self.answer.update(verdict='partial', transcription='甲', reason='只答对一点。')
        self.assertEqual(apply_rubric(q, self.answer, self.answer)['verdict'], 'needs_review')
        self.s.checkpoint()
        before = copy.deepcopy(self.p['runs'])
        preview = ai.preview(self.s, self.body(target=1))
        item, = preview['items']
        self.assertFalse(item['locked'])
        self.assertIn(q['rubric'], item['criteria'])
        self.network.assert_not_called()
        done = self.finish(self.send(preview))
        result = done['results'][item['id']]
        self.assertEqual(result['verdict'], 'needs_review')
        self.assertIn('半对', result['reason'])
        proposal = dict(proposal_id=done['proposal_id'], id=item['id'], verdict='partial')
        with self.assertRaisesRegex(ValueError, '仅供对照'):
            ai.apply(self.s, proposal)
        # 客户端没有权力更改待采纳的服务器判定。
        result['verdict'] = 'partial'
        with self.assertRaises(ValueError):
            ai.apply(self.s, proposal)
        self.assertEqual(self.p['runs'], before)
        self.assertEqual(load_project(self.s.path)['runs'][0]['results'][1]['verdict'], 'correct')
        self.assertEqual(len(self.calls), 1)

    def test_半对规则与证据和常规判分一致(self):
        q = dict(self.p['questions'][1], type='材料题', answer='甲和乙')
        base = dict(verdict='partial', transcription='甲', reason='只有第一点。', is_blank=False)
        for rule, changes, expected in (
            ('禁止给半对。', {}, 'needs_review'),
            ('', {}, 'needs_review'),
            ('是否给半对由教师确定。', {}, 'needs_review'),
            ('答对一点给半对。', dict(answer='甲和乙。不得给半对。'), 'needs_review'),
            ('答对一点给半对。', dict(answer='甲和乙。No partial credit.'), 'needs_review'),
            ('答对一点给半对。', {}, 'partial'),
        ):
            question = dict(q, rubric=rule, **changes)
            with self.subTest(question=question):
                self.assertEqual(apply_rubric(question, base, base)['verdict'], expected)
                self.assertEqual(ai._prediction(json.dumps(base), question)['verdict'], expected)
        q.update(type='英语造句', answer='She goes.', rubric='内容正确但语法错误给半对。')
        for meaning, quote, expected in [(True, None, 'needs_review'), (True, 'goes', 'needs_review'),
                                         (False, 'go', 'needs_review'), (True, 'go', 'partial')]:
            vote = dict(base, transcription='She go.', meaning_correct=meaning, grammar_error=quote)
            self.assertEqual(apply_rubric(q, vote, vote)['verdict'], expected)
            self.assertEqual(ai._prediction(json.dumps(vote), q)['verdict'], expected)

    def test_授权半对可采纳撤销并保留教师改判(self):
        q = self.p['questions'][1]
        q.update(type='材料题', prompt='概括两点', answer='甲和乙', rubric='答对一点给半对。')
        self.answer.update(verdict='partial', transcription='甲', reason='只答对一点。')
        preview = ai.preview(self.s, self.body(target=1))
        q['rubric'] = '禁止给半对。'
        with self.assertRaisesRegex(ValueError, '重新预览'):
            self.send(preview)
        self.network.assert_not_called()
        q['rubric'] = '答对一点给半对。'
        stale = self.suggestion(target=1)
        q['rubric'] = '禁止给半对。'
        with self.assertRaisesRegex(ValueError, '重新预览'):
            ai.apply(self.s, stale)
        q['rubric'] = '答对一点给半对。'
        reply = ai.apply(self.s, self.suggestion(target=1))
        row = self.run['results'][1]
        self.assertEqual((row['verdict'], row['score_ratio']), ('partial', .5))
        rp.restore_review_item(self.s, 0, 't', reply['before'])
        self.assertEqual(self.run['results'][1]['verdict'], 'correct')
        proposal = self.suggestion(target=1)
        rp.update_review_item(self.s, 0, 't', dict(verdict='incorrect'))
        manual = copy.deepcopy(self.run['results'][1])
        with self.assertRaises(ValueError):
            ai.apply(self.s, proposal)
        with self.assertRaisesRegex(ValueError, '仅供对照'):
            ai.apply(self.s, self.suggestion(target=1))
        self.assertEqual(self.run['results'][1], manual)
        self.assertTrue(manual['teacher_verdict'])

    def test_手工半对即使与自动规则不同也保留(self):
        self.p['questions'][1].update(type='材料题', answer='甲和乙', rubric='禁止给半对。')
        rp.update_review_item(self.s, 0, 't', dict(verdict='partial'))
        before = copy.deepcopy(self.run['results'][1])
        self.assertEqual((before['verdict'], before['score_ratio']), ('partial', .5))
        self.assertTrue(before['teacher_verdict'])
        with self.assertRaisesRegex(ValueError, '仅供对照'):
            ai.apply(self.s, self.suggestion(target=1))
        self.assertEqual(self.run['results'][1], before)
        self.assertEqual(load_project(self.s.path)['runs'][0]['results'][1], before)

    def test_拼写断词有依据才可半对且遵守教师禁令(self):
        q = dict(self.p['questions'][1], type='英语单词拼写', prompt='写出单词', answer='join')
        raw = json.dumps(dict(self.answer, verdict='partial', transcription='j oin', reason='单词断开。'))
        self.assertEqual(ai._prediction(raw, q)['verdict'], 'partial')
        self.assertEqual(ai._prediction(raw, dict(q, rubric='禁止给半对。'))['verdict'], 'needs_review')
        q.update(type='首字母填空', prompt='We can j____ the club.', rubric='单词断开给半对。')
        self.assertEqual(ai._prediction(raw, q)['verdict'], 'needs_review')
        q['rubric'] = '必须写出首字母，单词断开给半对。'
        self.assertEqual(ai._prediction(raw, q)['verdict'], 'partial')

    def test_math_final_step_contradiction_cannot_be_adopted(self):
        from core.subjects import SUBJECT_PRESETS
        self.p['subject_pack'] = next(p for p in SUBJECT_PRESETS if p['name'] == '数学')
        q = self.p['questions'][1]
        q.update(type='应用题', layout_source='math_problem', prompt='每份3元，4份多少元？', answer='12元')
        before = copy.deepcopy(self.run['results'][1])
        self.answer.update(verdict='correct', transcription='3×4=13元', reason='答案正确')
        preview = ai.preview(self.s, self.body(target=1))
        item = preview['items'][0]
        self.assertFalse(item['locked'])
        done = self.finish(self.send(preview))
        result = done['results'][item['id']]
        self.assertEqual(result['verdict'], 'needs_review')
        self.assertIn('验算', result['reason'])
        with self.assertRaisesRegex(ValueError, '仅供对照'):
            ai.apply(self.s, dict(proposal_id=done['proposal_id'], id=item['id']))
        self.assertEqual(self.run['results'][1], before)
        self.assertNotIn('_grading_preset', q)

    def test_math_review_checks_written_step_without_trusting_model_flags(self):
        question = dict(type='应用题', layout_source='math_problem', _grading_preset='数学 v1.2')
        def predict(text, q=question, **other):
            data = dict(verdict='correct', transcription=text, is_blank=False, reason='正确')
            return ai._prediction(json.dumps(dict(data, **other)), q)
        for flags in ({}, {'teacher_verdict':'correct'}, {'revision_state':'replaced'}):
            row = predict('3×4=13元', **flags)
            self.assertEqual(row['verdict'], 'needs_review')
            self.assertIn('验算', row['reason'])
            self.assertEqual(row['transcription'], '3×4=13元')
        self.assertEqual(predict('3×4=12元')['verdict'], 'correct')
        self.assertEqual(predict('3×4=13元\n答：13元。')['verdict'], 'needs_review')
        two = dict(question, prompt='（1）4份多少钱？（2）找回多少元？', answer='12元和8元')
        self.assertEqual(predict('3×4=12元', two, reason='第一问正确，第二问未作答。')['verdict'],
                         'needs_review')
        self.assertEqual(predict('3×4=12元，20-12=8元', two, reason='两问合并作答。')['verdict'],
                         'correct')
        self.assertEqual(predict('3×4=13元', verdict='incorrect')['verdict'], 'incorrect')
        for preset in (None, '数学 v1.1', '语文 v1.2'):
            self.assertEqual(predict('3×4=13元', dict(question, _grading_preset=preset))['verdict'], 'correct')

    def test_涂卡半对只接受按规则漏选且不绕过禁令(self):
        from core.card_layout import default_card_rubric
        q = dict(self.p['questions'][0], type='涂卡多选', answer='AB')
        q['rubric'] = default_card_rubric(q, q['answer'])

        def predict(question, text):
            raw = json.dumps(dict(self.answer, verdict='partial', transcription=text))
            return ai._prediction(raw, question)['verdict']

        self.assertEqual(predict(q, 'A'), 'partial')
        self.assertEqual(predict(dict(q, rubric=''), 'B'), 'partial')
        self.assertEqual(predict(q, 'AB'), 'needs_review')
        self.assertEqual(predict(dict(q, rubric=q['rubric'] + '此题禁止给半对。'), 'A'), 'needs_review')
        self.assertEqual(predict(dict(q, rubric='禁止给半对。'), 'A'), 'needs_review')
        self.assertEqual(predict(dict(q, rubric='', strict_multi=True), 'A'), 'needs_review')
        self.assertEqual(predict(dict(q, rubric='只答对一项给半对。', strict_multi=True), 'A'), 'needs_review')
        self.assertEqual(predict(dict(q, confirmed=False), 'A'), 'needs_review')
        self.assertEqual(predict(self.p['questions'][0], 'B'), 'needs_review')
        single = dict(q, omr_boxes=[], type='单选题', answer='A', rubric='答对一点给半对。')
        self.assertEqual(predict(single, 'B'), 'needs_review')

    def test_preview_then_send_only_chosen_anonymous_student_blocks_even_if_identical(self):
        self.s.checkpoint()
        before = copy.deepcopy(self.p['runs'])
        p = ai.preview(self.s, self.body('batch_omr'))
        self.assertEqual([x['sheet_no'] for x in p['items']], [1,2])
        self.assertNotIn('synthetic-', json.dumps(p))
        with self.assertRaises(ValueError):
            ai.start(self.s, self.tasks, dict(preview_id=p['preview_id'], consent=1))
        self.network.assert_not_called()
        done = self.finish(self.send(p))
        self.assertEqual(len(done['results']), 2)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.p['runs'], before)
        self.assertEqual(self.p['records'][-1]['task_tokens'], 34)
        for i, (model, url, prompt, pages) in enumerate(self.calls):
            self.assertEqual((model, url), ('sample-vl', 'https://gateway.invalid/v1'))
            self.assertEqual(len(pages), 1)
            self.assertNotIn('合成甲', prompt+str(pages))
            self.assertEqual(upload_image(pages[0]), p['items'][i]['image'])
            self.assertEqual(decode(pages[0]).shape,(20,40,3))
            self.assertTrue(np.all(decode(pages[0]) == 40))
        with self.assertRaises(ValueError):
            self.send(p)

    def test_changed_model_route_after_first_request_does_not_send_second_or_apply_first(self):
        self.s.checkpoint()
        before = copy.deepcopy(self.p['runs'])
        def change(*args):
            self.s.model_profile['hub']['vendors']['custom']['key'] = 'simulated-other'
            return self.transport(*args)
        self.network.side_effect = change
        self.finish(self.send(ai.preview(self.s,self.body('batch_omr'))),'error')
        self.assertEqual(len(self.calls), 1)
        self.assertIsNone(self.s._student_ai)
        self.assertEqual(self.p['runs'], before)

    def test_sheet_adopts_only_one_retains_manual_position_original_reopens_and_undo(self):
        p = ai.preview(self.s, self.body('sheet'))
        self.assertEqual(len(p['items']), 2)
        done = self.finish(self.send(p))
        self.assertNotIn('合成甲', self.calls[1][2])
        self.assertTrue(np.all(decode(self.calls[1][3][0]) == 60))
        apply = dict(proposal_id=done['proposal_id'], id=p['items'][1]['id'])
        res = ai.apply(self.s, apply)
        self.assertEqual(self.row['verdict'], 'correct')
        self.assertEqual(self.run['original_results'][1]['transcription'], '3')
        saved = load_project(self.s.path)['runs'][0]['results'][1]
        self.assertEqual(saved['verdict'], 'incorrect')
        self.assertEqual(saved['mark_box'], [.3,.6,.4,.7])
        with self.assertRaises(ValueError):
            ai.apply(self.s, apply)
        rp.restore_review_item(self.s, 0, 't', res['before'])
        self.assertEqual(self.run['results'][1]['transcription'], '3')
        ai.apply(self.s, dict(proposal_id=done['proposal_id'], id=p['items'][0]['id']))
        self.assertEqual(self.row['transcription'], 'B')
        self.assertEqual(self.p['runs'][2]['results'][0]['transcription'], 'A')

    def test_protected_and_uncertain_rows_allow_comparison_only(self):
        self.row.pop('auto_approved')  # 本地涂卡 reviewed 不等于教师已判
        self.assertFalse(ai.preview(self.s, self.body())['items'][0]['locked'])
        for flag in ('teacher_verdict','teacher_transcription'):
            self.row[flag] = True
            with self.assertRaisesRegex(ValueError, '仅供对照'):
                ai.apply(self.s, self.suggestion())
            del self.row[flag]
        self.answer['transcription'] = 'AB'
        with self.assertRaisesRegex(ValueError, '仅供对照'):
            ai.apply(self.s, self.suggestion())
        self.assertEqual(self.row['verdict'], 'correct')

    def test_physical_projection_crops_once_and_never_falls_back_to_page_or_blank(self):
        frame = dict(matrix=[[1,0,0],[0,1,60]], source_size=[100,200], target_size=[100,200])
        self.run['registrations'] = {'1':dict(print_frame=frame)}
        p = ai.preview(self.s, self.body())
        self.finish(self.send(p))
        self.assertTrue(np.all(decode(self.calls[0][3][0]) == 60))
        del self.run['review_pages']['1']
        with self.assertRaisesRegex(ValueError,'已对齐'):
            ai.preview(self.s, self.body())
        self.assertEqual(self.network.call_count,1)

    def test_budget_wrong_boxes_and_stale_answer_prevent_sending(self):
        self.s.model_profile['fields']['call_limit'] = '1'
        with self.assertRaisesRegex(ValueError,'请求上限'):
            ai.preview(self.s,self.body('sheet'))
        self.row['answer_stale'] = True
        with self.assertRaisesRegex(ValueError,'重批'):
            ai.preview(self.s,self.body())
        del self.row['answer_stale']
        self.p['questions'][0]['write_box'] = [.1,.3,.9,.4]
        with self.assertRaisesRegex(ValueError,'选项位置'):
            ai.preview(self.s,self.body())
        self.network.assert_not_called()

    def test_changed_verdict_or_replaced_run_after_suggestion_is_not_overwritten(self):
        proposal = self.suggestion()
        self.row['verdict'] = 'partial'
        with self.assertRaises(ValueError):
            ai.apply(self.s, proposal)
        self.assertEqual(self.row['verdict'], 'partial')
        self.p['runs'].append(copy.deepcopy(self.run))
        self.row['verdict'] = 'correct'
        with self.assertRaises(ValueError):
            ai.apply(self.s, proposal)

    def test_failed_save_keeps_grade_print_job_and_history(self):
        self.p['print_jobs'] = [dict(batch_id='A', revision=1, side=1, stale=False)]
        proposal = self.suggestion()
        before = copy.deepcopy(self.row)
        jobs = copy.deepcopy(self.p['print_jobs'])
        with patch.object(rp, '_checkpoint', side_effect=OSError('保存冲突')), patch.object(rp,'record_journal') as journal:
            with self.assertRaises(OSError):
                ai.apply(self.s, proposal)
            journal.assert_not_called()
        self.assertEqual(self.row, before)
        self.assertEqual(self.p['print_jobs'], jobs)

    def test_stale_model_image_generation_grade_and_header_block(self):
        for obj, field, value in [
            (self.s.model_profile['hub']['vendors']['custom'],'key','other'),
            (self.run['review_pages'],'1',self.p['blank'][0]),
            (self.row,'transcription','已改'),
            (self.p['questions'][0], 'answer', 'B')]:
            p = ai.preview(self.s, self.body())
            old = obj[field]
            obj[field] = value
            with self.assertRaises(ValueError):
                self.send(p)
            obj[field] = old
        self.p['blank'][0]['header_box'] = [0,0,1,.35]
        with self.assertRaisesRegex(ValueError,'卷头'):
            ai.preview(self.s, self.body())
        self.network.assert_not_called()
        self.p['blank'][0]['header_box'] = None
        proposal = self.suggestion()
        self.s.project_generation += 1
        with self.assertRaises(ValueError):
            ai.apply(self.s, proposal)
        self.assertEqual(self.row['verdict'], 'correct')

    def test_invalid_saved_header_never_bypasses_review_crop(self):
        for header in (False, {}, [0,0,0,.3], [False,0,1,.3], [.2,.1,2,.4], [0,'0',1,.2]):
            with self.subTest(header=header), self.assertRaisesRegex(ValueError,'卷头'):
                self.p['blank'][0]['header_box'] = header
                ai.preview(self.s, self.body())
        self.network.assert_not_called()

    def test_review_page_header_overlap_blocks_crop_and_change_invalidates_preview(self):
        page = self.run['review_pages']['1']
        p = ai.preview(self.s, self.body())
        page['header_box'] = [0,0,1,.35]
        with self.assertRaises(ValueError):
            self.send(p)
        with self.assertRaisesRegex(ValueError,'卷头'):
            ai.preview(self.s, self.body())
        self.network.assert_not_called()

    def test_invalid_response_cancellation_or_concurrent_edit_never_apply(self):
        self.network.side_effect = lambda *args: ('{}', {})
        self.finish(self.send(ai.preview(self.s,self.body())), 'error')
        self.assertIsNone(self.s._student_ai)
        started, release = Event(), Event()
        def slow(*args):
            started.set()
            release.wait(timeout=5)
            raw, rec = self.transport(*args)
            return raw, dict(rec,output=raw,raw_body='取消后不得保留')
        self.network.side_effect = slow
        task = self.send(ai.preview(self.s,self.body('batch_item')))
        self.assertTrue(started.wait(timeout=5))
        self.tasks.cancel(task)
        release.set()
        self.finish(task,'cancelled')
        self.assertNotIn('取消后不得保留',str(self.p['records']))
        self.assertNotIn('涂了 B',str(self.p['records']))
        self.assertIsNone(self.s._student_ai)
        self.assertEqual(self.row['verdict'],'correct')
        def edit(*args):
            self.row['transcription'] = '新值'
            return self.transport(*args)
        self.network.side_effect = edit
        self.finish(self.send(ai.preview(self.s,self.body())), 'error')
        self.assertIsNone(self.s._student_ai)
        self.assertEqual(self.row['transcription'],'新值')

    def test_reject_abnormal_finish_duplicate_fields_and_multi_in_single(self):
        self.network.side_effect = lambda *args: (json.dumps(self.answer),dict(http_status=200,finish_reason='tool_calls'))
        self.finish(self.send(ai.preview(self.s,self.body())), 'error')
        self.assertIsNone(self.s._student_ai)
        q = dict(self.p['questions'][0],type='单项选择题')
        with self.assertRaisesRegex(ValueError,'重复'):
            ai._prediction('{"verdict":"incorrect",'+json.dumps(self.answer)[1:],q)
        raw = json.dumps(dict(self.answer,transcription='AB'))
        self.assertEqual(ai._prediction(raw,q)['verdict'],'needs_review')
        self.assertEqual(ai._prediction(raw,dict(q,type='多项选择题'))['verdict'],'incorrect')
