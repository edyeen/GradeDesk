"""合成试题与笔画回归。禁止联网，不读取个人资料。"""
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from core import math_grid, math_judgments, math_reading, math_check, regrade, layout
from core.geometry import encode, decode
from core.auto_review import _check_math


class References(unittest.TestCase):
    def test_steps_exact_unless_rounded(self):
        for answer, rule in [('4人','列式：17÷4=4人。'),('3元','列式6÷3=3元'),('0.5','计算：0.2+0.1=0.5。'),
                             ('约3.2米','解：7÷(1+100%)=7÷2≈3.2米。')]:
            q=dict(type='应用题',answer=answer,rubric=rule)
            self.assertEqual(math_check.flag_discrepancies([q]),1)
            self.assertIn('验算', q['context_note'])
            self.assertEqual((q['answer'],q['rubric']),(answer,rule))
        for answer, rule in [('4人','计算：17÷4≈4人。'), ('4人','计算：17÷4=4人。保留整数。'),
                            ('0.3','计算：0.2+0.1=0.3。'), ('4','反例：17÷4=4。'),
                            ('1米','换算成米：50×2=1米。'), ('30%','有效数字：5÷16=30%。'),
                            ('8','解：2×3=8 - 2。')]:
            self.assertEqual(math_check.flag_discrepancies([dict(type='应用题',answer=answer,rubric=rule)]),0,rule)

    def test_explicit_equation_can_disprove_a_reference_not_replace_it(self):
        for rule,key,flag in [
                ('方程：x-1/4x-(1/4x+5)=1/4x。解得x=18。','18箱',True),
                ('方程：x-1/4x-(1/4x+5)=1/4x。解得x=20。','20箱',False),
                ('列方程：2X+6=20。解得 X = 8。','8',True),
                ('方程：x=8=7。解得x=8。','8',False),
                ('方程：2x+6=20。解得x=8。','9',False),
                ('方程：2x+6=20。解得x=8。','约8',False),
                ('错解。方程：x+3=6。解得x=8。','8',False),
                ('方程：3x=20。解得x=7。保留整数。','7',False),
                ('方程：2x+5y=10。解得x=8。','8',False),
                ('若列方程：2x=10 就错了。故x=8。','8',False)]:
            q=dict(type='应用题',answer=key,rubric=rule)
            self.assertEqual(bool(math_check.flag_discrepancies([q])),flag,rule)
            self.assertEqual(q['answer'],key)

    def test_rule_must_have_definite_choice(self):
        for kind,ans,rule,expected in (
                ('判断题','正确','解题理由，故填×。',1),('判断题','√','答案为“错误”。',1),
                ('判断题','×','不同，故填✗。',0),('单选题','D','总数不变，应选C。',1),
                ('选择题','D','举例：选C得0分。',0),('多选题','B','应选A。',0),
                ('判断题','√','说法错误。',0),('计算题','C','应选A。',0)):
            q=dict(type=kind,answer=ans,rubric=rule)
            self.assertEqual(math_check.flag_discrepancies([q]),expected,rule)
            self.assertEqual(q['answer'],ans)

    def test_fill_missing_answer_cannot_bypass_gate(self):
        from core.answers import fill_missing_answers
        import json
        q=dict(id='i',page=1,needs_context=True,type='计算题',prompt='5×6',answer='',rubric='')
        raw=json.dumps(dict(items=[dict(id='i',answer='29',rubric='只看得数',needs_context=False)]))
        with patch('core.engine.call_model',return_value=(raw,{})):
            result=fill_missing_answers({'_math_work':True},[{'tag':'空白卷第1页'}],[q],lambda *_:None)
        self.assertTrue(result['i']['needs_context'])
        self.assertIn('30',result['i']['context_note'])
        self.assertEqual(q['answer'],'')

    def test_interrupted_work_only_asks_about_partial_credit(self):
        q=dict(layout_source='math_problem',_grading_preset='数学 v1.2')
        r=dict(verdict='incorrect',transcription='40×20%=8(个)\n40-8=32（个）\n3',
               reason='仅算出剩余件数，未得出最终结果。')
        self.assertIn('过程分',math_check.written_issue(q,r))
        self.assertEqual(r['verdict'],'incorrect')
        for change in [dict(transcription='40-8=31\n3'),dict(transcription='40-8=32\n答：32件'),
                       dict(reason='末行计算错误'),dict(teacher_verdict=True),dict(is_blank=True)]:
            self.assertFalse(math_check.written_issue(q,dict(r,**change)))
        for change in [dict(layout_source='manual'),dict(rubric='只看结果'),dict(_grading_preset='数学 v1.1')]:
            self.assertFalse(math_check.written_issue(dict(q,**change),r))
        stopped=dict(r,transcription='5×8\n=40\n40-12=28（个）',reason='算出了减少量，未继续相除，未回答减少百分之几。')
        self.assertIn('过程分',math_check.written_issue(q,stopped))
        self.assertFalse(math_check.written_issue(q,dict(stopped,reason='算错了，未继续计算，未回答题目。')))
        self.assertFalse(math_check.written_issue(q,dict(stopped,transcription='5×8\n=40\n40-12=27（个）')))

    def test_problem_posing_is_distinct_from_solving(self):
        q=dict(type='应用题',layout_source='math_problem',_grading_preset='数学 v1.2',
               prompt='请提出一个百分数问题并解答。')
        row=dict(verdict='correct',transcription='小组：60×50%=30（人）\n答：小组有30人。')
        self.assertIn('先提问',math_check.written_issue(q,row))
        for title in ['小组有多少人','求小组人数','有几人参加','参加的占一半吗？','是否超过四十人','问：还剩几人']:
            self.assertFalse(math_check.written_issue(q,dict(row,transcription=title+'\n'+row['transcription'])))
        for change in [dict(prompt='求小组人数。'),dict(rubric='不用重写问句。'),dict(rubric='允许直接用示例。'),
                       dict(rubric='只看解答'),dict(layout_source='manual'),dict(_grading_preset='数学 v1.1')]:
            self.assertFalse(math_check.written_issue(dict(q,**change),row))

    def test_wrong_final_step_cannot_receive_full_marks(self):
        r=dict(transcription='60÷(1−1/4)\n=60÷3/4\n=85(米)',verdict='correct')
        q=dict(type='应用题',layout_source='math_problem',_grading_preset='数学 v1.2')
        self.assertIn('验算', math_check.written_issue(q,r))
        for rq in [dict(r,verdict='incorrect'),dict(r,teacher_verdict=True),dict(r,revision_state='replaced')]:
            self.assertFalse(math_check.written_issue(q,rq))
        for qq in [dict(q,_grading_preset='数学 v1.1'),dict(q,rubric='近似即可'),dict(q,layout_source='manual')]:
            self.assertFalse(math_check.written_issue(qq,r))
        self.assertFalse(math_check.written_issue(q,dict(r,transcription='60÷3/4\n=80')))
        self.assertIn('问句',math_check.written_issue(dict(q,type='开放题'),
                      dict(r,transcription='=一组有多少人？\n答：二组有四人。',verdict='incorrect')))


class Slots(unittest.TestCase):
    def page(self):
        # 首行含算式括号和分数线，第二题括号换行，第三题开头的小数会被误作新题号。
        fields=[dict(kind='question',section='五、判断题',field_id='f'+str(i),label=str(i),
                     number_bbox=[60,y,70,y+12],lines=[],slot_kinds=[]) for i,y in enumerate([110,145,200],1)]
        fields[0].update(lines=[[130,110,152,120]],slot_kinds=['vector_line'])
        fields.append(dict(fields[-1],field_id='f4',label='2',number_bbox=[102,200,110,212]))
        words=[(100,110,120,122,'（'),(128,110,136,122,'5'),(140,110,150,122,'）')]
        for y in (110,169,200):
            words += [(210,y,226,y+12,'。（'),(248,y,260,y+12,'）')]
        return fields,SimpleNamespace(rect=SimpleNamespace(width=600,height=820),rotation=0,
                                      get_text=lambda *_:words)

    def test_tf_bindings_only_in_math_copy(self):
        f,page=self.page()
        math_judgments.measure(page,f)
        original=deepcopy(f)
        source=[dict(native_fields=f)]
        mapped=math_grid.native_pages(source)[0]['native_fields']
        self.assertEqual(len(mapped),3)
        self.assertEqual(mapped[0]['lines'],[[226,110,248,122]])
        self.assertEqual(mapped[1]['lines'],[[226,169,248,181]])
        self.assertEqual(f,original)
        self.assertEqual(f[0]['slot_kinds'],['vector_line'])
        qs=[dict(id=i,page=1,type='判断题',label='五、'+str(i)) for i in (1,2,3)]
        math_judgments.bind(qs,source)
        self.assertEqual([(q['field_id'],q['field_slot']) for q in qs],[('f1',1),('f2',1),('f3',1)])
        for changes in [{'confirmed':True},{'layout_source':'manual'},{'type':'选择题'},{'field_id':'f3'}]:
            q=dict(qs[0]);q.pop('field_slot');q.pop('field_id');q.update(changes)
            math_judgments.bind([q],source)
            self.assertNotIn('field_slot',q)

    def test_do_not_force_ambiguous_or_rotated_layout(self):
        f,page=self.page()
        page.get_text().append((231,110,246,122,'2'))
        math_judgments.measure(page,f)
        self.assertFalse(any('math_tf_slot' in x for x in f))
        f,page=self.page()
        page.rotation=90
        math_judgments.measure(page,f)
        self.assertFalse(any('math_tf_slot' in x for x in f))


class ReadAudit(unittest.TestCase):
    def setUp(self):
        a=np.full((980,800,3),255,np.uint8)
        a[109:133,100:650]=0
        a[145:189,115:318]=0
        a[225:255,140:270]=0
        self.prepared={1:(encode(a,'测试'),{})}
        self.row=dict(id='q',verdict='correct',reviewed=True,uncertain=False,
                      transcription='6×9\n=54(只)',auto_approved=True,score_ratio=1)
        self.q=dict(id='q',page=1,_grading_preset='数学 v1.2',layout_source='math_problem',
                    answer='54只',write_box=[.08,.10,.92,.30],prompt='仅供本机')
        self.cfg=dict(_grading_mode='precise',_math_audit=True,model='read',_disable_auto_review=True)

    def do(self,raw='{"readings":["51"]}',cfg=None,q=None,r=None,metadata=None,n=1):
        rows,qs=[],[]
        for i in range(n):
            rows.append(dict(r or self.row,id=str(i)))
            qs.append(dict(q or self.q,id=str(i)))
        run=dict(results=rows,original_results=deepcopy(rows),auto_review_summary=dict(remaining=0))
        with patch('core.engine.call_model',return_value=(raw,metadata or {})) as fn:
            _check_math(cfg or self.cfg,run,qs,self.prepared,lambda *_:None,lambda *_:None,[210,297])
        return run,fn

    def test_verified_last_step_revisits_only_the_automatic_circle(self):
        page=np.full((1000,1000,3),255,np.uint8)
        page[120:150,115:685]=0
        page[180:205,210:425]=0
        page[245:275,210:330]=0
        paper=[210,297]
        q=dict(self.q,answer='54只',number_bbox=[.09,.115,.11,.15])
        raw=dict(self.row,verdict='incorrect',transcription='6×9\n=51(只)',score_ratio=0,reviewed=False,
                 reason='列式正确，但末步6×9计算错误。',answer_bbox=[.21,.18,.425,.275],
                 mark_box=[.17,.16,.48,.29],page=1)
        for updates in ({},dict(teacher_position=True),dict(manual_mark=True),
                        dict(teacher_verdict=True),dict(revision_state='replaced')):
            row=dict(raw,**updates)
            before=deepcopy(row)
            run=dict(results=[row],original_results=[before],review_pages={'1':encode(page,'纸面')})
            with patch('core.engine.call_model',return_value=('{"readings":["51"]}',{})):
                _check_math(self.cfg,run,[q],self.prepared,lambda *_:None,lambda *_:None,paper)
            self.assertEqual(run['original_results'],[dict(raw,**updates)])
            self.assertEqual(row['verdict'],'incorrect')
            self.assertFalse(row['reviewed'])
            self.assertEqual(row['transcription'],before['transcription'])
            if updates:
                self.assertEqual(row['mark_box'],before['mark_box'])
            else:
                self.assertTrue(row['math_read_verified'])
                self.assertGreater(row['mark_box'][1],.21)
                self.assertLess(row['mark_box'][1],.245)
                self.assertGreater(row['mark_box'][3],.275)

    def test_explicit_only_per_face_and_isolated(self):
        run,fn=self.do(raw='{"readings":['+','.join(['"54"']*8)+']}',n=9)
        self.assertEqual(fn.call_count,1)
        config,prompt,images=fn.call_args.args
        self.assertEqual(len(images),8)
        self.assertNotIn('54只',prompt)
        self.assertNotIn('仅供本机',prompt)
        self.assertTrue(all(decode(m).shape[0]<200 for m in images))
        self.assertEqual(sum(bool(r.get('math_read_verified')) for r in run['results']),8)
        for cfg in [dict(self.cfg,_grading_mode='fast'),dict(self.cfg,_math_audit=False),
                    {'_grading_mode':'precise','_disable_auto_review':True},dict(self.cfg,_ocr=True)]:
            self.assertFalse(self.do(cfg=cfg)[1].called)
        for q in [dict(self.q,_grading_preset='数学 v1.1'),dict(self.q,layout_source='manual'),dict(self.q,omr_boxes=[1])]:
            self.assertFalse(self.do(q=q)[1].called)
        for flag in ('teacher_verdict','teacher_transcription','is_blank','model_request_failed','revision_state','crop_suspect'):
            self.assertFalse(self.do(r=dict(self.row,**{flag:True}))[1].called)
        with patch('core.privacy.mask_aligned',return_value=np.full((980,800,3),255,np.uint8)) as mask:
            self.assertFalse(self.do(cfg=dict(self.cfg,_privacy_bands=[.1,0,0,0]))[1].called)
            mask.assert_called_once()

    def test_untrusted_and_incomplete_responses_hold(self):
        for raw,meta in [('{"readings":["54"],"readings":["54"]}',{}),('{"readings":["54"]}{}',{}),
                         ('{"readings":[]}',{}),('{"readings":["54"]}',{'finish_reason':'length'}),
                         ('{"readings":["54"]}',{'http_status':503})]:
            r=self.do(raw,metadata=meta)[0]['results'][0]
            self.assertTrue(r.get('model_request_failed'),raw)
            self.assertFalse(r['reviewed'])
        r=self.do('{"readings":[""]}')[0]['results'][0]
        self.assertIn('不清楚',r['math_read_conflict'])
        self.assertFalse(r['reviewed'])

    def test_conflict_survives_retry_switch_and_manual_override(self):
        run,_=self.do()
        r=run['results'][0]
        self.assertFalse(r['reviewed'])
        self.assertEqual(r['transcription'],self.row['transcription'])
        self.assertNotIn('auto_approved',r)
        self.assertNotIn('score_ratio',r)
        self.assertIn('51',r['math_read_conflict'])
        self.assertIn('数学作答',layout.output_issue(dict(r,incomplete_review_hold=True)))
        self.assertIn('参考答案',layout.output_issue(dict(r,answer_stale=True)))
        self.assertEqual(run['auto_review_summary']['remaining'],1)
        run['original_results'][0]['initial_signature']='sig'
        self.assertIsNone(regrade.resume_review_input(run,{'0'},self.cfg,('sig','review')))
        for targets in [None,{'0'}]:
            fresh=dict(results=[dict(self.row,id='0')],auto_review_summary={})
            result=regrade.merge_results(run,deepcopy(fresh),targets,[dict(self.q,id='0')],[210,297],preserve_teacher=True)
            self.assertTrue(layout.review_issue(result['results'][0]))
            self.assertIn('51',layout.row_incomplete_review_reason(result,result['results'][0]))
        fresh['results'][0].update(math_read_verified=True)
        result=regrade.merge_results(run,fresh,None,[self.q],[210,297],preserve_teacher=True)
        self.assertTrue(result['results'][0]['reviewed'])
        manual=dict(r,teacher_verdict=True,uncertain=False,reviewed=True,verdict='incorrect')
        self.assertFalse(layout.review_issue(manual))
        self.assertIsNone(layout.row_incomplete_review_reason(run,manual))

    def test_compare_single_line_and_multiline(self):
        for text in ('12×5=60(个)','12×5\n=60（个）','12×5＝60 个。'):
            row=dict(transcription=text,last_line='=72')
            math_reading.compare_detail(row)
            self.assertTrue(row.get('math_read_conflict'),text)
            self.assertEqual(row['transcription'],text)
            row=dict(transcription=text,last_line='12×5=60')
            math_reading.compare_detail(row)
            self.assertNotIn('math_read_conflict',row)

    def test_answer_change_or_whitespace_never_overrides_conflict(self):
        old=dict(self.row,id='0',math_read_conflict='读数冲突',reviewed=False)
        for change,update in [(dict(answer_stale=True,region_stale=True),{}),
                              ({},dict(teacher_transcription=True,transcription='54 \n')),
                              ({},dict(teacher_transcription=True,math_read_verified=True))]:
            r=dict(self.row,id='0',**update)
            math_reading.preserve_conflicts([dict(old,**change)],[r])
            self.assertFalse(r['reviewed'])
            self.assertEqual(r['math_read_conflict'],'读数冲突')
        for change,update in [(dict(region_stale=True),{}),({},dict(teacher_verdict=True))]:
            r=dict(self.row,id='0',**update)
            math_reading.preserve_conflicts([dict(old,**change)],[r])
            self.assertNotIn('math_read_conflict',r)

    def test_kept_manual_verdict_costs_no_extra_audit(self):
        old=dict(results=[dict(self.row,id='0',teacher_verdict=True,verdict_region_version=1)])
        kept=regrade.math_audit_exclusions(old,[dict(self.q,id='0',region_version=1)])
        self.assertEqual(kept,{'0'})
        self.assertFalse(self.do(cfg=dict(self.cfg,_math_audit_skip=kept))[1].called)
        self.assertFalse(regrade.math_audit_exclusions(old,[dict(self.q,id='0',region_version=2)]))

    def test_end_after_chain_and_short_tail(self):
        self.assertEqual(math_reading._result('45-40=5\n5÷40=0.125=12.5%'),'12.5%')
        self.assertEqual(math_reading._result('=12.5%\n答：比去年高12.5%。'),'12.5%')
        self.assertEqual(math_reading._result('答: 增加 9.2 ％.'),'9.2%')
        self.assertIsNone(math_reading._result('答：比去年高12.5%，占原来的112.5%。'))
        self.assertIsNone(math_reading._result('答：第3周降价20%。'))
        self.assertIsNone(math_reading._result('答：至少降价20%。'))
        self.assertIsNone(math_reading._result('答：甲200元。'))
        self.assertEqual(math_reading._result('24÷7\n≈3.4（米）\n答：每段长3.4米。'),'3.4')
        self.assertEqual(math_reading._result('24÷7≈3.4(米) 答：每段长3.4米。'),'3.4')
        self.assertEqual(math_reading._result('24÷7≈3.4(米)'),'3.4')
        self.assertIsNone(math_reading._result('24÷7≈3.4(米)\n答：每段长3.5米。'))
        self.assertIsNone(math_reading._result('=3.4\n答：上月3.4米，本月4.5米。'))
        self.assertIsNone(math_reading._result('=3.4\n答：第3段长3.4米。'))
        a=np.zeros((1000,900,3),np.uint8)
        q=dict(self.q,write_box=[.51,.45,.96,.61],read_region=[.51,.45,.96,.62])
        r=dict(self.row,transcription='10÷20=0.5=50%')
        crop=math_reading._tail(a,q['write_box'],q,r,'50%')
        self.assertLess(crop.shape[0],190)
        self.assertIsNone(math_reading._tail(a,q['write_box'],q,r,'50'))
