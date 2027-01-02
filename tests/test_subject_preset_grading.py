"""Only the chosen preset goes to the grader, never to rule detection on the card."""
from copy import deepcopy
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from core import engine
from core.choices import choice_key
from core.spelling import spelling_spec
from core.subjects import (BUILTINS, LEGACY_PRESETS, SUBJECT_PRESETS, apply_rules, available_packs,
                           grading_prompt, hint, is_preset, preset, question_hint, reading_hint,
                           title, validate)
from server.session import WorkspaceSession
from server.student_ai_review import _criteria


def project(name):
    return {'subject_pack':next(p.copy() for p in SUBJECT_PRESETS if p['name']==name)}


def item(key='q',**kw):
    return dict(dict(id=key,page=1,label='1',type='材料题',prompt='逐点作答',answer='示例依据',
                     rubric='遵照题意',mark_x=.5,mark_y=.5,confirmed=True),**kw)


class SubjectPresetTests(unittest.TestCase):
    def test_math_upgrade_preserves_custom_11_and_previous_recheck_rules(self):
        old=next(p for p in LEGACY_PRESETS if title(p)=='数学 v1.1')
        custom=dict(old,rule='按老师保存的等价式要求核对')
        prefs=dict(default_subject=title(old),subject_packs=[custom])
        with tempfile.TemporaryDirectory() as folder:
            session=WorkspaceSession(folder)
            path=Path(session.local_preferences.path)
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text(json.dumps(prefs),encoding='utf8')
            self.assertEqual(session._new_with_subject()['subject_pack'],custom)
            self.assertFalse(is_preset(session._new_with_subject(),'数学','1.1'))
            current=session.select_subject('数学 v1.2')
            self.assertEqual(current['current_rule'],project('数学')['subject_pack']['rule'])
            self.assertEqual(session.select_subject(title(custom))['current_rule'],custom['rule'])
        legacy={'subject_pack':old.copy()}
        self.assertEqual(_criteria(item(),{},legacy).count(old['rule']),1)
        self.assertNotIn(old['rule'],_criteria(item(),{},{'subject_pack':custom}))
        self.assertNotIn('数学 v1.2',_criteria(item(),{},legacy))

    def test_math_pack_imported_before_upgrade_remains_available(self):
        pack=project('数学')['subject_pack']
        prefs={'subject_packs':[pack.copy()]}
        packs=available_packs(prefs)
        self.assertEqual(packs['数学 v1.2'],pack)
        self.assertEqual(sum(key=='数学 v1.2' for key in packs),1)
        self.assertTrue(is_preset({'subject_pack':packs['数学 v1.2']},'数学','1.2'))

    def test_independent_snapshot_and_legacy_default(self):
        self.assertEqual(len({title(p) for p in BUILTINS}),len(BUILTINS))
        for pack in BUILTINS:self.assertEqual(validate(pack),pack)
        with tempfile.TemporaryDirectory() as folder:
            session=WorkspaceSession(folder)
            previous=title(LEGACY_PRESETS[1])
            session.select_subject(previous)
            self.assertEqual(session._new_with_subject()['subject_pack'],LEGACY_PRESETS[1])
            for pack in SUBJECT_PRESETS:
                settings=session.select_subject(title(pack))
                self.assertEqual(settings['current_rule'],pack['rule'])
                self.assertEqual(settings['current'],title(pack))
                new=session._new_with_subject()
                self.assertTrue(is_preset(new,pack['name'],pack['version']))
                self.assertIsNot(pack,new['subject_pack'])
                new['subject_pack']['rule']='改动副本'
                self.assertFalse(is_preset(new,pack['name'],pack['version']))
                self.assertEqual(session.get_subject_settings()['current_rule'],pack['rule'])
            session.project['questions']=[item()]
            with self.assertRaises(ValueError):session.select_subject(previous)

    def test_existing_custom_name_and_version_keeps_teacher_content(self):
        old=preset('历史','本地自定义判断','1.2')
        pref={'subject_packs':[{},old,dict(old,rule='遇到重复不替换')]}
        self.assertEqual(available_packs(pref)[title(old)],old)
        self.assertFalse(is_preset({'subject_pack':old},'历史','1.2'))
        with tempfile.TemporaryDirectory() as folder:
            session=WorkspaceSession(folder)
            path=Path(session.local_preferences.path)
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text(json.dumps(dict(pref,default_subject=title(old))),encoding='utf8')
            self.assertEqual(session._new_with_subject()['subject_pack'],old)
            self.assertEqual(available_packs({'subject_packs':False})[title(old)],project('历史')['subject_pack'])

    def test_forged_marker_is_dropped_and_rules_do_not_change_teacher_permissions(self):
        forged=item(_grading_preset='语文 v1.2')
        for old in [{},{'subject_pack':preset('英语','')},{'subject_pack':preset('自定义','附加说明')}]:
            self.assertFalse(question_hint(apply_rules(old,[forged])[0]))
        for pack in SUBJECT_PRESETS:
            work=project(pack['name'])
            original=[item(type='单选题',answer='A',rubric='唯一正确选项'),
                      item('p',rubric='明确写出一个要点给半对'),item('n',rubric='未写全不得给半对')]
            before=deepcopy(original)
            qs=apply_rules(work,original)
            self.assertEqual(original,before)
            self.assertEqual(choice_key(qs[0]),'A')
            self.assertEqual([engine.allows_partial(q) for q in qs],[False,True,False])
            for q,old in zip(qs,original):
                self.assertEqual(q['rubric'],old['rubric'])
                self.assertEqual(question_hint(q),hint(work))
            self.assertEqual(apply_rules(work,qs),qs)

    def test_chinese_pinyin_does_not_inherit_english_spelling(self):
        q=item(type='拼音拼写',answer='hua',prompt='按拼写填写拼音',rubric='拼写正确')
        self.assertTrue(spelling_spec(q))
        cn=apply_rules(project('语文'),[q])
        self.assertIsNone(spelling_spec(cn[0]))
        self.assertIn('声调',reading_hint(cn))
        self.assertNotIn('hua',reading_hint(cn))
        self.assertTrue(spelling_spec(apply_rules({},[q])[0]))
        self.assertEqual(reading_hint([q]),'')

    def test_hint_sent_once_per_group_and_not_as_rubric(self):
        for pack in SUBJECT_PRESETS:
            qs=[item(str(i)) for i in range(10)]
            data=[{'id':q['id'],'rubric':q['rubric']} for q in qs]
            self.assertEqual(grading_prompt('基准',qs,data),'基准\n'+json.dumps(data,ensure_ascii=False))
            selected=apply_rules(project(pack['name']),qs)
            prompt=grading_prompt('基准',selected,data)
            self.assertEqual(prompt.count(pack['rule']),1)
            body=json.loads(prompt.splitlines()[-1])
            self.assertEqual([r['type'] for r in body],['材料题']*10)
            self.assertNotIn('_grading_preset',prompt)
            self.assertEqual([{k:v for k,v in r.items() if k!='type'} for r in body],data)
            self.assertNotIn('type',data[0])

    def test_model_preview_matches_selected_subject_and_masks_private_names(self):
        work=project('历史')
        q=item(prompt='示例姓名')
        text=_criteria(q,{'_privacy_names':re.compile('示例姓名')},work)
        self.assertNotIn('示例姓名',text)
        self.assertIn('时序',text)
        self.assertNotIn('时序',_criteria(q,{}))

    def test_engine_uses_separate_reading_and_scoring_instructions(self):
        work=project('数学')
        qs=apply_rules(work,[item(type='比较大小',prompt='在空格中写出符号',answer='>',rubric='写对得分')])
        requests=[]
        def fake(config,prompt,images):
            requests.append(prompt)
            row=({'id':'q','verdict':'correct','reason':'转录相符'} if not images else
                 {'id':'q','transcription':'>','is_blank':False,'uncertain':False,'note':''})
            return json.dumps({'items':[row]}),{}
        with patch('core.engine.call_model',side_effect=fake):
            result=engine.grade({},qs,[{}])
        self.assertEqual(result[0]['verdict'],'correct')
        self.assertEqual(len(requests),2)
        self.assertIn('尖端方向',requests[0])
        self.assertNotIn('写对得分',requests[0])
        self.assertNotIn('量纲',requests[0])
        self.assertEqual(requests[1].count('量纲'),1)
        self.assertIn('写对得分',requests[1])
