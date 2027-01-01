"""完整试题与个人练习的隔离回归。只在临时目录内生成虚构数据。"""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import fitz
import numpy as np

from core import learning_assist as ai, learning_source as source
from core.geometry import encode
from core.learning import assignment_snapshot
from core.project_store import new_project, load_project
from server import learning_ops as ops, review_print_ops as reports
from server.session import WorkspaceSession


def exercise():
    page = encode(np.full((160, 110, 3), 250, dtype=np.uint8))
    q = dict(id='hidden-id', page=1, label='1', group='一', type='单选', prompt='第1题（A/B）',
             confirmed=True, needs_context=False, answer='A', rubric='只接受正确选项',
             write_box=[.2, .2, .6, .3], bbox=[.2, .2, .6, .3])
    item = dict(id=q['id'], verdict='incorrect', page=1, transcription='B', reviewed=True,
                manual_mark=True, teacher_verdict=True, mark_box=[.21,.21,.27,.25])
    return dict(new_project(), project_id='p1', revision=4, card_mode=True, subject_pack={'name':'数学'},
                questions=[q], blank=[page],
                submissions=[dict(batch_id='batch', student_id='student', mapping=[1], pages=[page])],
                runs=[dict(submission=0, revision=4, results=[item], review_pages={'1':page})])


def model_result(values):
    return json.dumps(values, ensure_ascii=False), dict(http_status=200, finish_reason='stop')


class SourceTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.path = Path(work.name)
        self.session = WorkspaceSession(self.path)
        self.db = self.session.class_register
        self.cid = self.db.save_name('合成班')
        self.db.replace_students(self.db.list()[0], [dict(id='student', name='模拟学生', number='01'),
                                                    dict(id='other', name='另一个人', number='02')])
        self.room = self.db.list()[0]
        self.p = self.session.project = exercise()
        self.batch = dict(id='batch', name='模拟', classroom=self.room)
        self.p.update(batches=[self.batch])
        self.paper = self.path/'source.pdf'
        with fitz.open() as doc:
            doc.new_page().insert_text((50, 90), '1. Which is larger? A. 3/4   B. 2/5')
            doc.save(self.paper)

    def prepare(self):
        start = ops.prepare_source(self.session, 'batch')
        self.assertEqual(start['source'], 'none')
        uploaded = ops.prepare_source(self.session, 'batch', [str(self.paper)], start['token'])
        self.assertFalse(uploaded['confirmed'])
        self.assertEqual(1, uploaded['pages'])
        self.assertTrue(ops.source_page(self.session, uploaded['token'], 1)['image'].startswith('data:image/jpeg;'))
        uploaded['rows'][0].update(prompt='较大的分数是？ A. 3/4  B. 2/5', domain='数与运算', skill='分数大小比较', page=1)
        return uploaded

    def confirm(self):
        draft = self.prepare()
        return ops.confirm_source(self.session, draft['token'], draft['rows'], True)

    def archive(self, token=None):
        return reports.archive_batch_to_learning(self.session, batch_id='batch', source_token=token)

    def test_all_archive_paths_require_full_source_even_with_answers(self):
        for context in ([], [dict(self.p['blank'][0], teacher_demo=True, answer_key=True)],
                        [dict(self.p['blank'][0], answer_key=True)]):
            self.p['context'] = context
            with self.assertRaisesRegex(ValueError, '完整试题'):
                assignment_snapshot(self.p, self.batch, self.room, 'test', '2026-01-01')
            with self.assertRaisesRegex(ValueError, '完整试题'):
                self.archive()
            self.assertEqual(ops.prepare_source(self.session, 'batch')['source'], 'none')
        self.p['card_mode'] = False
        self.p['blank'][0]['student_card_template'] = True
        with self.assertRaisesRegex(ValueError, '完整试题'):
            self.archive()
        self.assertFalse(self.db.learning_records(self.cid))

    def test_partial_mapping_bad_page_placeholder_and_unconfirmed_rejected(self):
        draft = self.prepare()
        for edits in ([], draft['rows']*2, *[[dict(draft['rows'][0], **change)] for change in
                      (dict(id='unexpected'), dict(group='二'), dict(prompt='第1题（A/B）'),
                       dict(prompt='A'), dict(page=True), dict(page=2), dict(skill=''))]):
            with self.assertRaises(ValueError):
                ops.confirm_source(self.session, draft['token'], edits, True)
        with self.assertRaises(ValueError):
            ops.confirm_source(self.session, draft['token'], draft['rows'], False)
        with self.assertRaises(ValueError):
            self.archive(draft['token'])
        self.assertNotIn('learning_source', self.p)

    def test_failed_save_rolls_back_does_not_damage_teacher_work(self):
        draft = self.prepare()
        before = deepcopy(self.p)
        with patch.object(self.session, 'checkpoint', side_effect=OSError('disk')):
            with self.assertRaises(OSError):
                ops.confirm_source(self.session, draft['token'], draft['rows'], True)
        self.assertEqual(before, self.p)
        self.assertFalse(self.db.learning_records(self.cid))

    def test_reuse_existing_paper_prevents_student_images_being_sent(self):
        self.p['context'] = [dict(self.p['blank'][0], card_paper='student', answer_key=True)]
        view = ops.prepare_source(self.session, 'batch')
        self.assertEqual(view['source'], 'student')
        with patch('core.engine.call_model') as model:
            with self.assertRaises(ValueError):
                ops.suggest_source(self.session, view['token'], True)
            model.assert_not_called()
        self.p['context'][0]['card_paper'] = 'blank'
        with self.assertRaises(ValueError):
            ops.source_page(self.session, view['token'], 1)
        view = ops.prepare_source(self.session, 'batch')
        self.assertEqual(view['source'], 'paper')
        view['rows'][0].update(page=1, prompt='比较 1/2 和 1/3 的大小。')
        saved = ops.confirm_source(self.session, view['token'], view['rows'], True)
        self.assertEqual(self.archive(saved['token'])['saved_rows'], 1)
        self.assertEqual(self.db.atom_records(self.cid), [])
        self.p['context'].clear()
        with self.assertRaisesRegex(ValueError, '变化'):
            self.archive()

    def test_known_student_pdf_stays_local_across_classic_and_desktop(self):
        pages, _ = source.import_pages([str(self.paper)])
        self.p['context'] = [dict(pages[0], card_paper='student')]
        start = ops.prepare_source(self.session, 'batch')
        view = ops.prepare_source(self.session, 'batch', [str(self.paper)], start['token'])
        self.assertEqual(view['source'], 'student')
        view['rows'][0].update(page=1, prompt='较大的分数是？ A. 3/4 B. 2/5')
        # 与经典窗口共用的确认流程保留补传原卷，绝不改变原始页。
        self.p['learning_source'] = source.make_link(self.p, 'import', pages, view['rows'])
        self.assertNotIn('learning_local_only', pages[0])
        self.p['context'].clear()
        self.session.checkpoint()
        self.session.project = self.p = load_project(self.session.path)
        current = ops.prepare_source(self.session, 'batch')
        self.assertTrue(current['confirmed'])
        self.assertEqual(current['source'], 'student')
        with patch('core.engine.call_model') as model, patch('server.learning_ops._answer_config') as config:
            with self.assertRaisesRegex(ValueError, '本机'):
                ops.suggest_source(self.session, current['token'], True)
            model.assert_not_called()
            config.assert_not_called()
        self.assertEqual(self.archive(current['token'])['saved_rows'], 1)
        self.assertIn('3/4', self.db.learning_records(self.cid)[0]['prompt'])

    def test_private_page_in_mixed_upload_keeps_whole_request_local(self):
        pages, _ = source.import_pages([str(self.paper)])
        clean = self.p['blank'][0]
        self.p['context'] = [dict(pages[0], card_paper='student')]
        copies = source.mark_local_pages(self.p, [clean, pages[0]])
        self.assertEqual([bool(p.get('learning_local_only')) for p in copies], [False, True])
        self.assertFalse(source.allows_paper_ai(self.p, 'import', copies))
        self.assertTrue(source.allows_paper_ai(self.p, 'import', copies[:1]))
        with self.assertRaisesRegex(ValueError, '变化'):
            source.paper_for_ai(self.p, 'import', copies[:1], 'old')

    def test_recheck_known_paper_at_send_time_and_accept_new_clean_paper(self):
        view = self.prepare()
        pages, _ = source.import_pages([str(self.paper)])
        from core.reference_pair import STUDENT_REFERENCE
        with patch('core.learning_assist.annotate') as model, patch('server.learning_ops._answer_config') as config:
            for origin in (dict(card_paper='student'), dict(answer_mode='student'),
                           dict(reference_kind=STUDENT_REFERENCE), dict(student_card_template=True)):
                self.p['context'] = [dict(pages[0], **origin)]
                with self.assertRaisesRegex(ValueError, '本机'):
                    ops.suggest_source(self.session, view['token'], True)
            model.assert_not_called()
            config.assert_not_called()
            self.p['context'] = [dict(self.p['blank'][0], card_paper='student')]
            model.return_value = view['rows']
            ops.suggest_source(self.session, view['token'], True)
            sent, = model.call_args.args[3]
            self.assertEqual(set(sent), {'image'})
            self.assertEqual(sent['image'], pages[0]['image'])

    def test_archive_roundtrip_and_old_session_expiry(self):
        before = deepcopy(self.p)
        result = self.confirm()
        self.assertTrue(result['confirmed'])
        for k in ('revision', 'questions', 'context'):
            self.assertEqual(self.p[k], before[k])
        self.assertEqual(self.p['runs'][0]['results'], before['runs'][0]['results'])
        self.assertEqual(self.archive(result['token'])['saved_rows'], 1)
        self.assertEqual(self.archive(result['token'])['saved_rows'], 1)
        self.assertEqual(len(self.db.learning_records(self.cid)), 1)
        self.assertEqual(len(self.db.atom_records(self.cid)), 1)
        self.assertIn('3/4', self.db.learning_records(self.cid)[0]['prompt'])
        room = reports.get_class_learning(self.session, self.cid, 'student')
        self.assertEqual(room['outdated_batches'], 0)
        self.assertEqual(room['profile']['targets'][0]['status'], '待观察')
        self.assertEqual(room['profile']['covered'], 1)
        self.assertEqual(len(room['profile']['targets'][0]['examples']), 1)
        self.assertFalse(reports.get_class_learning(self.session,self.cid,'other')['profile']['targets'])
        reloaded = load_project(self.session.path)
        self.assertEqual(source.confirmed_rows(reloaded), result['rows'])
        self.assertEqual(reloaded['questions'][0]['answer'], 'A')
        refreshed = ops.prepare_source(self.session, 'batch')
        self.assertTrue(refreshed['confirmed'])
        self.assertEqual(refreshed['vocabulary'], [dict(domain='数与运算', skill='分数大小比较')])
        with self.assertRaisesRegex(ValueError, '变化'):
            self.archive(result['token'])
        self.p['questions'][0]['label'] = '2'
        with self.assertRaisesRegex(ValueError, '变化'):
            self.archive()
        self.assertFalse(ops.prepare_source(self.session,'batch')['confirmed'])

    def test_changed_result_blocks_stale_correction_and_recovers_after_archive(self):
        self.archive(self.confirm()['token'])
        summary = reports.get_class_learning(self.session, self.cid, 'student')
        key = summary['wrong_items'][0]['correction_key']
        self.p['runs'][0]['results'][0].update(verdict='correct', transcription='A')
        self.assertEqual(reports.get_class_learning(self.session,self.cid,'student')['outdated_batches'], 1)
        with self.assertRaisesRegex(ValueError, '重新归档'):
            reports.export_corrections(self.session, class_id=self.cid, student_id='student',
                paper='A4', path=str(self.path/'practice.pdf'), keys=[key])
        self.archive()
        current = reports.get_class_learning(self.session, self.cid, 'student')
        self.assertEqual((current['outdated_batches'], current['wrong_count']), (0, 0))

    def test_ordinary_practice_keeps_quick_archive(self):
        self.p['card_mode'] = False
        self.assertEqual(self.archive()['saved_rows'], 1)
        self.assertFalse(self.db.atom_records(self.cid))
        self.assertEqual(ops.prepare_source(self.session, 'batch')['source'], 'exercise')

    def test_model_projection_only_sends_question_identity_and_original(self):
        draft = self.prepare()
        suggested = dict(ref='T1', label='1', group='一', page=1, prompt='选择较大的数 A. 3/4 B. 2/5',
                         domain='数与运算', skill='分数大小比较')
        config = dict(model='mock', url='https://example.invalid')
        with patch('server.learning_ops._answer_config', return_value=config), \
                patch('core.engine.call_model', return_value=model_result([suggested])) as model:
            with self.assertRaises(ValueError):
                ops.suggest_source(self.session, draft['token'], False)
            self.assertFalse(model.called)
            view = ops.suggest_source(self.session, draft['token'], True)
            _, prompt, pages = model.call_args.args
        self.assertEqual(view['rows'][0]['prompt'], suggested['prompt'])
        self.assertNotIn('learning_source', self.p)
        self.assertEqual(1, len(pages))
        self.assertEqual(set(pages[0])-{'image','image_mime','name','tag'}, set())
        for secret in ('hidden-id', '模拟学生', '另一个人', '合成班', 'transcription', 'answer', '只接受正确选项'):
            self.assertNotIn(secret, prompt)

    def test_text_pdf_does_not_guess_across_groups_or_duplicate_labels(self):
        rows = [dict(group=g, label='1', prompt='') for g in ('一','二')]
        source.suggest_pdf_rows(rows,['一、选择\n1. first question\n二、选择\n1. second question\n1. another'])
        self.assertEqual(rows[0]['prompt'], 'first question')
        self.assertFalse(rows[1]['prompt'])

    def test_invalid_model_shape_and_no_matching_ids_do_not_silently_fill(self):
        cfg = dict(url='https://example.invalid', model='fixture')
        rows = [dict(id='private', label='1', group='一', kind='选择', prompt='What is 1+1?')]
        entry = dict(ref='T1',label='1',group='一',domain='数与运算',skill='加法')
        for result in ([dict(entry, group='二')], [entry, entry], [dict(entry, uncertain=True)], {}):
            with patch('core.engine.call_model', return_value=model_result(result)), self.assertRaises(ValueError):
                ai.annotate(cfg, '数学', 'exercise', [], rows)
        self.assertNotIn('domain', rows[0])

    def test_two_assignments_practice_retest_and_stability(self):
        self.archive(self.confirm()['token'])
        def profile():
            return reports.get_class_learning(self.session, self.cid, 'student')['profile']
        first = profile()['targets'][0]
        self.assertTrue(first['local'])
        # 另一份作业同样错在此处。原卷和答案链接独立保留在旧作业。
        self.session.new_assignment(discard_unsaved=True)
        self.p = self.session.project = exercise()
        self.p.update(project_id='p2', batches=[self.batch])
        self.archive(self.confirm()['token'])
        target, = profile()['targets']
        self.assertEqual(target['status'], '优先巩固')
        self.assertEqual((target['key'], target['wrong']), (first['key'], 2))
        select = dict(class_id=self.cid, student_id='student', key=target['key'])
        with patch('core.engine.call_model') as model:
            draft = ops.generate_practice(self.session, **select, count=3, level='', consent=False, local=True)
            model.assert_not_called()
        self.assertFalse(any(draft['issues']))
        save = dict(**select, token=draft['token'], items=draft['items'], paper='16K', confirmed=True)
        for kind in ('student', 'teacher'):
            path = self.path / (kind+'.pdf')
            result = ops.export_practice(self.session, kind=kind, path=str(path), **save)
            with fitz.open(path) as doc:
                self.assertEqual(len(doc), result['pages'])
                text = ''.join(page.get_text() for page in doc)
                self.assertNotIn('模拟学生',text)
        task = self.path/'retest.gradedesk.json'
        ops.export_practice(self.session, kind='project', path=str(task), **save)
        with self.assertRaises(ValueError):
            ops.export_practice(self.session, kind='project', path=str(task), **save)
        self.assertEqual('p2', self.session.project['project_id'])
        for i in range(2):
            retest = load_project(task)
            self.assertTrue(all(not q['confirmed'] for q in retest['questions']))
            answers = []
            for q in retest['questions']:
                q['confirmed'] = True
                answers.append(dict(id=q['id'], verdict='correct', reviewed=True, page=q['page'],
                                    transcription=q['answer'], manual_mark=True, mark_box=q['write_box']))
            retest.update(project_id='r'+str(i), batches=[self.batch],
                          submissions=[dict(batch_id='batch', student_id='student', pages=retest['blank'],
                                            mapping=list(range(1, len(retest['blank'])+1)))],
                          runs=[dict(submission=0, revision=retest['revision'], results=answers)])
            self.session.project = retest
            self.assertEqual(3, self.archive()['saved_rows'])
            self.assertEqual(profile()['targets'][0]['status'], ('优先巩固','近期稳定')[i])
        self.assertEqual(profile()['covered'], 8)
        self.assertEqual(len(profile()['targets']), 1)

    def test_generated_practice_is_limited_to_the_confirmed_topic(self):
        self.archive(self.confirm()['token'])
        target, = reports.get_class_learning(self.session,self.cid,'student')['profile']['targets']
        select = dict(class_id=self.cid, student_id='student', key=target['key'])
        item = dict(type='填空', prompt='比较 2/7 与 3/7 的大小。', answer='2/7 < 3/7', explanation='分母相同，比较分子。')
        config = dict(model='mock', url='https://example.invalid')
        with patch('server.learning_ops._answer_config', return_value=config), \
                patch('core.engine.call_model', return_value=model_result([item])) as call:
            with self.assertRaises(ValueError):
                ops.generate_practice(self.session, **select, level='', count=1, consent=False)
            with self.assertRaises(ValueError):
                ops.generate_practice(self.session, **dict(select,student_id='other'), level='', count=1, consent=True)
            self.assertFalse(call.called)
            draft = ops.generate_practice(self.session, **select, level='小学高年级', count=1, consent=True)
            _, prompt, pages = call.call_args.args
        self.assertIn('分数大小比较',prompt)
        self.assertFalse(pages)
        for text in ('3/4','2/5','hidden-id','模拟学生','合成班','transcription','verdict','student'):
            self.assertNotIn(text, prompt)
        save = dict(**select, token=draft['token'], paper='A4', path=str(self.path/'x.pdf'), confirmed=True, kind='teacher')
        for change in (dict(token='stale'),dict(confirmed=False),dict(student_id='other')):
            with self.assertRaises(ValueError):
                ops.export_practice(self.session, **dict(save, **change), items=[item])
        with self.assertRaises(ValueError):
            ops.export_practice(self.session, **save, items=[dict(item,answer='2/7 > 3/7')])
        self.assertFalse((self.path/'x.pdf').exists())
        ops.export_practice(self.session, **save, items=[item])
        self.assertTrue((self.path/'x.pdf').exists())

    def test_malformed_practice_and_embedded_answers_are_not_accepted(self):
        config = dict(model='mock', url='https://example.invalid')
        sample = dict(type='计算题', prompt='8 加 9 是几？', answer='17', explanation='凑十。')
        for values in ([sample, sample], [dict(sample, prompt='题目，答案：17')], [dict(sample, answer='')], []):
            with patch('core.engine.call_model',return_value=model_result(values)), self.assertRaises(ValueError):
                ai.create_practice(config, '数学','数与运算','加法', max(1,len(values)))

    def test_model_result_does_not_cross_an_open_or_replacement(self):
        old = self.prepare()
        def late(*_):
            self.session.project_generation += 1
            return old['rows']
        with patch('server.learning_ops._answer_config', return_value={}), patch('core.learning_assist.annotate', late):
            with self.assertRaises(ValueError):
                ops.suggest_source(self.session, old['token'], True)
        self.assertNotIn('learning_source', self.p)

    def test_placeholders_are_not_valid_prompts(self):
        for prompt in ('题号待核对（A/B）', '第 1 题（单项选择题）', '答题卡占位', '第3题（填空题）',
                       '答题卡第2题', 'A/B/C/D', '第1题（A/B）'):
            self.assertFalse(source.meaningful_prompt(prompt), prompt)
        self.assertTrue(source.meaningful_prompt('6+2=?'))

    def test_teacher_redactions_are_applied_before_optional_request(self):
        self.p['card_mode'] = False
        self.p['questions'][0]['prompt'] = '虚构学号 87645678。计算 2+2。'
        draft = ops.prepare_source(self.session,'batch')
        config = dict(model='mock', url='https://example.invalid')
        result = dict(ref='T1', label='1', group='一', domain='数与运算', skill='整数加法')
        with patch('server.learning_ops._answer_config', return_value=config), \
                patch('core.engine.call_model', return_value=model_result([result])) as model:
            with self.assertRaises(ValueError):
                ops.suggest_source(self.session, draft['token'], True)
            self.assertFalse(model.called)
            current = [dict(id='hidden-id',prompt='计算 2+2。')]
            view = ops.suggest_source(self.session, draft['token'], True, current)
            _, prompt, images = model.call_args.args
        self.assertEqual(images, [])
        self.assertIn('计算 2+2', prompt)
        self.assertNotIn('87645678', prompt)
        self.assertNotIn('hidden-id', prompt)
        self.assertEqual(view['rows'][0]['prompt'], '计算 2+2。')

    def test_explicit_clear_does_not_reintroduce_legacy_tags(self):
        self.p['card_mode'] = False
        q = self.p['questions'][0]
        q.update(prompt='Choose the correct tense. She ___ every day. A. walks B. walk',
                 curriculum_tags={'skill_domain':'语法','sub_skill':'一般现在时'},
                 learning_target={'subject':'英语', 'domain':'语法', 'skill':'一般现在时'})
        self.archive()
        self.assertTrue(self.db.atom_records(self.cid))
        view = ops.prepare_source(self.session,'batch')
        view['rows'][0].update(domain='',skill='')
        saved = ops.confirm_source(self.session,view['token'],view['rows'],True)
        self.archive(saved['token'])
        self.assertFalse(self.db.atom_records(self.cid))
        self.assertTrue(q['curriculum_tags'])
        self.assertEqual(reports.get_class_learning(self.session,self.cid,'student')['profile']['unmapped'],1)

    def test_v1_english_skill_change_without_atom_key_invalidates_practice(self):
        self.p.update(card_mode=False, subject_pack={'name':'英语'})
        q = self.p['questions'][0]
        q.update(prompt='Choose the correct tense. She ___ every day. A. walks B. walk',
                 curriculum_tags={'skill_domain':'语法结构','sub_skill':'一般现在时'})
        self.archive()
        self.assertEqual(self.db.atom_records(self.cid)[0]['atom_key'], '')
        def report():
            return reports.get_class_learning(self.session, self.cid, 'student')
        self.assertEqual(report()['outdated_batches'], 0)
        key = report()['profile']['targets'][0]['key']
        q['curriculum_tags']['sub_skill'] = '一般过去时'
        self.assertEqual(report()['outdated_batches'], 1)
        with patch('server.learning_ops._answer_config') as config, self.assertRaisesRegex(ValueError, '重新归档'):
            ops.generate_practice(self.session, class_id=self.cid, student_id='student', key=key,
                                  count=1, level='', consent=True)
        config.assert_not_called()
        self.archive()
        self.assertEqual(report()['outdated_batches'], 0)
        self.assertEqual(report()['profile']['targets'][0]['skill'], '一般过去时')
        q['curriculum_tags']['skill_domain'] = '语篇理解'
        self.assertEqual(report()['outdated_batches'], 1)

    def test_multiple_batches_can_rearchive_tags_one_at_a_time(self):
        self.p['batches'].append(dict(self.batch,id='b2'))
        self.p['submissions'].append(dict(self.p['submissions'][0],batch_id='b2',student_id='other'))
        self.p['runs'].append(dict(self.p['runs'][0],submission=1))
        self.archive(self.confirm()['token'])
        reports.archive_batch_to_learning(self.session,batch_id='b2')
        old = reports.get_class_learning(self.session,self.cid,'student')['profile']['targets'][0]
        view = ops.prepare_source(self.session,'batch')
        view['rows'][0].update(skill='异分母分数比较')
        saved = ops.confirm_source(self.session,view['token'],view['rows'],True)
        def stale():
            return reports.get_class_learning(self.session,self.cid)['outdated_batches']
        self.assertEqual(stale(),2)
        with self.assertRaisesRegex(ValueError,'重新归档'):
            ops.generate_practice(self.session,class_id=self.cid,student_id='student',key=old['key'],
                                  local=True,consent=False,count=1,level='')
        self.archive(saved['token'])
        self.assertEqual(stale(),1)
        reports.archive_batch_to_learning(self.session,batch_id='b2')
        self.assertEqual(stale(),0)
        self.assertEqual(len(self.db.learning_records(self.cid)),2)
        self.assertEqual({a['sub_skill'] for a in self.db.atom_records(self.cid)}, {'异分母分数比较'})

    def test_switching_projects_invalidates_practice_draft(self):
        self.archive(self.confirm()['token'])
        target = reports.get_class_learning(self.session,self.cid,'student')['profile']['targets'][0]
        select = dict(class_id=self.cid, student_id='student', key=target['key'])
        draft = ops.generate_practice(self.session, **select, count=3, level='', consent=False, local=True)
        self.session.new_assignment(discard_unsaved=True)
        with self.assertRaisesRegex(ValueError,'草稿'):
            ops.export_practice(self.session, **select, token=draft['token'], items=draft['items'],
                                paper='16K', confirmed=True, kind='teacher', path=str(self.path/'old.pdf'))
