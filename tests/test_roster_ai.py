"""AI 重读卷头。隔离名单、合成图和模型传输替身，不使用真实服务。"""
from copy import deepcopy
import json
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

import numpy as np

from core.engine import upload_image
from core.geometry import decode, encode
from core.project_store import load_project
from core.project_stats import confirmed_student_id
from server import roster_ai as ai, workflow_ops as wf
from server.session import WorkspaceSession
from server.tasks import TaskManager


class RosterAiTests(unittest.TestCase):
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
        self.choice = next(c for c in ai.vision.models(self.s) if c['vendor']=='custom')
        self.reg = self.s.class_register
        self.cid = self.reg.save_name('模拟甲班')
        self.students = [dict(id=str(i), number=f'00{i}', name='模拟'+name)
                         for i, name in enumerate(('甲','乙','丙','丁','重名','重名'),1)]
        self.reg.replace_students(self.reg.list()[0], self.students)
        self.other = self.reg.save_name('模拟乙班')
        self.reg.replace_students(next(c for c in self.reg.list() if c['id']==self.other), self.students)
        self.p = self.s.project
        img = np.full((200, 100, 3), 250, np.uint8)
        self.p.update(revision=1, blank=[dict(encode(img),header_box=[.1,.05,.9,.15])],
                      questions=[], runs=[], submissions=[], batches=[
                          dict(id='A',name='甲卷',classroom=dict(id=self.cid, name='模拟甲班')),
                          dict(id='B',name='乙卷',classroom=dict(id=self.other,name='模拟乙班'))])
        self.subs = self.p['submissions']
        for i in range(7):
            img[10:30,10:90] = 40+i
            page = encode(img, '合成卷名不外发')
            self.subs.append(dict(id='sheet'+str(i), batch_id='B' if i==2 else 'A', mapping=[2,1],
                                  pages=[encode(255-img), page], name='本机文件名'))
            self.p['runs'].append(dict(submission=i,revision=1,coordinate_space='template',results=[],
                                       review_pages={'1':page}))
        for i, sid in ((0,'1'), (1,'2'), (3,'4')):
            self.subs[i].update(student_id=sid, student_name=self.students[int(sid)-1]['name'],
                                student_match_status='matched', student_binding_locked=False)
        self.subs[3].update(student_match_status='confirmed', student_binding_locked=True)
        self.subs[4].update(student_match_status='skipped', student_binding_locked=True)
        self.subs[5].update(excluded=True)
        self.answers = {40:'2',41:'1',46:'3'}
        self.calls = []
        self.network = patch('core.engine._call_model_network', side_effect=self.transport)
        self.transport_mock = self.network.start()
        self.addCleanup(self.network.stop)

    def transport(self, config, prompt, pages):
        self.calls.append((config,prompt,pages))
        sid = self.answers[int(decode(pages[0]).min())]
        student = self.students[int(sid)-1]
        return json.dumps(dict(raw_name=student['name'],raw_student_no=student['number'],confidence='high')), {
            'output':'敏感响应', 'usage':{'total_tokens':18}, 'http_status':200}

    def preview(self, *indices):
        return ai.preview(self.s,'A',dict(class_id=self.cid,model=self.choice,
            targets=[dict(index=i,sheet_id=self.subs[i]['id']) for i in indices]))

    def send(self, p):
        return ai.start(self.s,self.tasks,'A',dict(consent=True,preview_id=p['preview_id']))['id']

    def finish(self, task, expected='done'):
        for _ in self.tasks.iter_events(task):
            pass
        result = self.tasks.get(task)
        self.assertEqual(result['status'],expected,result.get('error'))
        return result['result']

    def test_scope_protection_and_explicit_single_use_consent(self):
        for indices in ((2,), (0,3), (4,), (5,), (1,1), ()):
            with self.assertRaises(ValueError):
                self.preview(*indices)
        self.subs[3]['student_binding_locked'] = False
        self.subs[4]['student_binding_locked'] = False
        for i in (3,4):
            with self.assertRaises(ValueError):
                self.preview(i)
        with self.assertRaises(ValueError):
            wf.start_auto_pair_task(self.s,self.tasks,'A',online=True)
        p = self.preview(0)
        for bad in (False,1,'true'):
            with self.assertRaises(ValueError):
                ai.start(self.s,self.tasks,'A',dict(preview_id=p['preview_id'],consent=bad))
        self.transport_mock.assert_not_called()
        self.finish(self.send(p))
        with self.assertRaises(ValueError):
            self.send(p)
        self.assertEqual(len(self.calls),1)

    def test_preview_matches_transport_and_no_cache_roster_diagnostic_or_auto_confirmation(self):
        p = self.preview(0,1,6)
        self.transport_mock.assert_not_called()
        before = deepcopy(self.subs)
        proposal = self.finish(self.send(p))
        self.assertEqual(list(proposal),['proposal_id'])
        self.assertEqual(self.subs,before)
        self.assertEqual(len(self.calls),3)
        self.assertFalse(self.p.get('records'))
        for (config,prompt,pages), item in zip(self.calls,p['items']):
            self.assertEqual(config['model'],'sample-vl')
            self.assertEqual(config['url'],'https://gateway.invalid/v1')
            self.assertNotIn('_privacy_names',config)
            self.assertFalse(config['_cache'])
            self.assertNotIn('_cache_write',config)
            self.assertEqual(len(pages),1)
            self.assertEqual(upload_image(pages[0]),item['image'])
            self.assertEqual(decode(pages[0]).shape,(20,80,3))
            self.assertTrue(np.all(decode(pages[0]) == 40+item['index']))
            for private in ('模拟','合成卷名','本机文件名','敏感响应'):
                self.assertNotIn(private, prompt+config['_system_prompt']+str(pages))
        self.assertEqual([i['sheet_no'] for i in p['items']], [1,2,6])
        results = ai.compare(self.s,'A',proposal)
        self.assertIn('002',results['0']['after'])
        self.assertIn('001',p['items'][0]['before'])
        self.assertTrue(results['0']['changed'])
        for indices in ([0], [3], [True], [0,0], []):
            with self.assertRaises(ValueError):
                ai.apply(self.s,'A',dict(proposal,indices=indices))
        self.assertEqual(self.subs,before)
        ai.apply(self.s,'A',dict(proposal,indices=[0,1]))
        self.assertEqual([s.get('student_id') for s in self.subs], ['2','1',None,'4',None,None,None])
        saved = load_project(self.s.path)
        self.assertFalse(saved.get('records'))
        self.assertIsNone(confirmed_student_id(saved['submissions'][0]))
        self.assertEqual(confirmed_student_id(saved['submissions'][3]),'4')
        self.assertEqual(self.subs[4]['student_match_status'],'skipped')
        with self.assertRaises(ValueError):
            ai.apply(self.s,'A',dict(proposal,indices=[0,1]))

    def test_no_fallback_or_erasure_on_unreadable_conflicting_or_failed_response(self):
        before = deepcopy(self.subs)
        for data in ({'raw_name':'','raw_student_no':''},
                     {'raw_name':'模拟乙','raw_student_no':'003','name_confidence':'high'},
                     {'raw_name':['模拟甲'],'raw_student_no':'003'},
                     {'raw_name':'模拟丙','raw_student_no':{'no': '003'}},
                     {'raw_name':'模拟戊','raw_student_no':'003','number_confidence':'high'},
                     {'raw_name':'模拟?','raw_student_no':'003'},
                     {'raw_student_no':'00?3','number_confidence':'high'},
                     {'raw_student_no':'003','confidence':'low'},
                     {'raw_student_no':'003','number_confidence':'low'},
                     {'raw_student_no':'0 03','confidence':'high'},
                     {'raw_name':'模拟重名','raw_student_no':''}):
            self.transport_mock.side_effect = lambda *args:(json.dumps(data),{})
            proposal = self.finish(self.send(self.preview(0)))
            self.assertFalse(ai.compare(self.s,'A',proposal)['0']['changed'])
            with self.assertRaises(ValueError):
                ai.apply(self.s,'A',dict(proposal,indices=[0]))
        self.transport_mock.side_effect = OSError('敏感响应')
        with patch.object(wf,'read_headers',side_effect=AssertionError('不得回退本机识别')):
            job=self.send(self.preview(0))
            self.finish(job,'error')
        self.assertNotIn('敏感响应',str(self.tasks.get(job)))
        self.assertIsNone(self.s._header_proposal)
        self.assertEqual(self.subs,before)
        self.assertFalse(self.p.get('records'))

    def test_wrong_batch_generation_image_model_roster_or_new_lock_invalidates_result(self):
        for obj, key, change in [
            (self.p['batches'][0]['classroom'],'id',self.other),
            (self.subs[0],'id','替换'),
            (self.subs[0],'student_binding_locked',True),
            (self.subs[0],'pages',self.subs[1]['pages']),
            (self.p['runs'][0],'review_pages',self.p['runs'][1]['review_pages']),
            (self.s.model_profile['hub']['vendors']['custom'],'key','changed')]:
            p = self.preview(0)
            old, obj[key] = obj[key], change
            with self.assertRaises(ValueError):
                self.send(p)
            obj[key] = old
        p = self.preview(0)
        self.s.project_generation += 1
        with self.assertRaises(ValueError):
            self.send(p)
        self.transport_mock.assert_not_called()
        proposal = self.finish(self.send(self.preview(6)))
        self.subs[6].update(student_id='1',student_match_status='confirmed',student_binding_locked=True)
        with self.assertRaises(ValueError):
            ai.apply(self.s,'A',dict(proposal,indices=[6]))
        self.assertEqual(self.subs[6]['student_id'],'1')
        proposal = self.finish(self.send(self.preview(0)))
        with self.assertRaises(ValueError):
            ai.compare(self.s,'B',proposal)
        room = next(c for c in self.reg.list() if c['id']==self.cid)
        self.reg.replace_students(room, self.students[:-1])
        with self.assertRaises(ValueError):
            ai.compare(self.s,'A',proposal)

    def test_discard_cancel_or_save_failure_preserves_old_pairings(self):
        before = deepcopy(self.subs)
        p = self.preview(6)
        ai.discard(self.s,'A',dict(id=p['preview_id']))
        with self.assertRaises(ValueError):
            self.send(p)
        started, release = Event(), Event()
        def wait(*args):
            started.set()
            release.wait(timeout=5)
            return self.transport(*args)
        self.transport_mock.side_effect = wait
        task = self.send(self.preview(0,1))
        self.assertTrue(started.wait(timeout=5))
        self.tasks.cancel(task)
        release.set()
        self.finish(task,'cancelled')
        self.assertIsNone(self.s._header_proposal)
        self.transport_mock.side_effect = self.transport
        proposal = self.finish(self.send(self.preview(6)))
        with patch.object(wf,'_checkpoint',side_effect=OSError('冲突')), self.assertRaises(OSError):
            ai.apply(self.s,'A',dict(proposal,indices=[6]))
        self.assertEqual(self.subs,before)

    def test_anonymous_overlarge_or_full_image_never_sends(self):
        self.p['blank'][0]['header_box'] = [0,0,1,1]
        with self.assertRaises(ValueError):
            self.preview(0)
        self.p['blank'][0].pop('header_box')
        with patch.object(ai,'roster_front', return_value=self.subs[0]['pages'][1]), self.assertRaises(ValueError):
            self.preview(0)
        self.p['batches'][0].pop('classroom')
        with self.assertRaises(ValueError):
            self.preview(0)
        self.transport_mock.assert_not_called()

    def test_edge_mask_never_uses_unmasked_aligned_copy(self):
        self.p['settings'].update(privacy_mask_enabled=True, privacy_bands=[10,0,0,0])
        with patch('core.scan_alignment.prepare_submission',side_effect=ValueError('合成小图')):
            preview = self.preview(0)
        self.finish(self.send(preview))
        sent = decode(self.calls[0][2][0])
        self.assertTrue(np.all(sent[:20] == 255))
        self.assertTrue(np.any(sent[20:] == 40))
        self.assertEqual(upload_image(self.calls[0][2][0]), preview['items'][0]['image'])

    def test_duplicate_fields_abnormal_finish_or_trailing_data_cannot_match_header(self):
        for raw, rec in [
            ('{"raw_name":"模拟","raw_name":"重名"}', {}),
            ('{"raw_student_no":"003"}', {'finish_reason':'tool_calls'}),
            ('{"raw_student_no":"003"} ...', {}),
            ('{"raw_student_no":"002","confidence":NaN}', {}),
        ]:
            self.transport_mock.side_effect = lambda *args:(raw,rec)
            self.finish(self.send(self.preview(0)), 'error')
            self.assertIsNone(self.s._header_proposal)
        self.assertFalse(self.p.get('records'))

    def test_clear_fullwidth_and_prefixed_numbers_are_not_dropped(self):
        for number in ['003', 'No. 003','座号：００３','003号',3]:
            data = dict(raw_student_no=number, number_confidence='high', name_confidence='low')
            self.transport_mock.side_effect = lambda *args:(json.dumps(data),{})
            proposal = self.finish(self.send(self.preview(0)))
            self.assertTrue(ai.compare(self.s,'A',proposal)['0']['changed'])

    def test_new_key_during_read_stops_second_request(self):
        def change(*args):
            self.s.model_profile['hub']['vendors']['custom']['key'] = 'simulated-other'
            return self.transport(*args)
        self.transport_mock.side_effect = change
        self.finish(self.send(self.preview(0,1)), 'error')
        self.assertEqual(self.transport_mock.call_count, 1)
        self.assertIsNone(self.s._header_proposal)

    def test_new_lock_during_read_stops_second_request_and_preserves_teacher_choice(self):
        def change(*args):
            self.subs[1].update(student_match_status='confirmed', student_binding_locked=True)
            return self.transport(*args)
        self.transport_mock.side_effect = change
        task = self.send(self.preview(0,1))
        self.finish(task,'error')
        self.assertEqual(self.transport_mock.call_count, 1)
        self.assertEqual(confirmed_student_id(self.subs[1]), '2')
        self.assertIsNone(self.s._header_proposal)

    def test_desktop_routes_use_preview_and_do_not_publish_names_to_tasks(self):
        from server.app import create_app
        from fastapi import HTTPException
        with (patch('server.app.configure_logging'), patch('server.app.WorkspaceSession', return_value=self.s),
              patch('server.app.TaskManager', return_value=self.tasks)):
            app = create_app()
        paths = {r.path:r.endpoint for r in app.routes if hasattr(r,'endpoint') and hasattr(r,'path')}
        def call(action, payload):
            return paths['/api/batches/{batch_id}/ai-headers/'+action]('A',payload)
        preview = call('preview',dict(model=self.choice,class_id=self.cid,targets=[dict(index=6,sheet_id='sheet6')]))
        with self.assertRaises(HTTPException) as blocked:
            call('start',dict(preview_id=preview['preview_id']))
        self.assertEqual(blocked.exception.status_code,400)
        self.transport_mock.assert_not_called()
        job = call('start',dict(preview_id=preview['preview_id'],consent=True))
        proposal = self.finish(job['id'])
        self.assertNotIn('模拟',str(self.tasks.get(job['id'])))
        self.assertEqual(call('compare',proposal)['6']['after'],'003 · 模拟丙')
        applied = call('apply',dict(proposal,indices=[6]))
        sub = applied['batches']['batches'][0]['submissions'][-1]
        self.assertEqual(sub['student_id'],'3')
        self.assertFalse(sub['student_binding_locked'])
        self.assertTrue(call('discard',dict(id=proposal['proposal_id']))['ok'])
