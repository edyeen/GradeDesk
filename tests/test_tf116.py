"""Focused T/F requests, strong-model fusion, and real 602 playback."""
from collections import Counter
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import cv2
import numpy as np

from core.project_store import load_project
from core.batching import latest_runs
from core.geometry import decode, encode
from core.glyph_rescue_agent import GlyphCrop,build_crop
from core.layout import review_issue
from core.ownership import separate_choice_ink
from core.revision_agent import review_revisions
from core.tf_reader import (_focused_crop, fuse_tf_readings, grade_tf_group, high_risk,
                            tf_models)


PAPER=(195,270)


def reading(key,letter,count=None,**extras):
    return dict(id=key,letter=letter,bar_side='both_sides' if letter=='T' else 'right_only',
                confidence='high',horizontal_bar_count=count if count is not None else (1 if letter=='T' else 2),
                **extras)


def run_config():
    base=dict(url='https://vision.invalid/v1',model='qwen3.7-flash')
    return {**base,'_tie_breaker':{**base,'model':'qwen3.8-max'},'_tf_reviewer':{**base,'model':'qwen3.7-plus'}}


class FocusedTFTest(unittest.TestCase):
    def setUp(self):
        self.q=dict(id='q',label='1',page=1,type='判断题',confirmed=True,answer='F',
                    write_box=[.34,.40,.49,.45])
        self.scan=np.full((500,500,3),255,np.uint8)
        self.ref=self.scan.copy()
        for y in (189,210,232):
            cv2.line(self.scan,(193,y),(214,y),(0,0,0),3)
        cv2.line(self.scan,(201,204),(201,219),(0,0,0),2)
        self.box=[.38,.406,.433,.442]

    def test_fade_and_green_frame_keep_target_pixels(self):
        before=self.scan.copy()
        raw=decode(build_crop(self.scan,self.q,scale=1.5).image)
        crop=_focused_crop(self.scan,self.q)
        pixels=decode(crop.image)
        x,y,u,v=crop.view
        def at(px,py):
            return (round((py/500-y)/(v-y)*pixels.shape[0]),
                    round((px/500-x)/(u-x)*pixels.shape[1]))
        for row in (189,232):
            r,c=at(200,row)
            self.assertLess(int(raw[r,c].min()),30)
            self.assertGreaterEqual(int(pixels[r,c].min()),165)
        r,c=at(201,210)
        np.testing.assert_array_equal(pixels[r,c],raw[r,c])
        self.assertGreater(np.all(pixels==[0,152,70],axis=2).sum(),40)
        np.testing.assert_array_equal(self.scan,before)

    def test_default_strong_primary_one_call_and_template_anchor(self):
        config=run_config()
        models=tf_models(config)
        self.assertEqual([model and model['model'] for model in models],['qwen3.8-max','qwen3.7-plus',None])
        raw=json.dumps({'items':[reading('q','F',answer_bbox=[30,100,60,250])]})
        with patch('core.engine.call_model',return_value=(raw,{})) as call:
            row,=grade_tf_group(config,[self.q],self.scan,self.ref,
                                {'q':{'ink_state':'ink','ink_bbox':self.box}},{},PAPER,lambda _:None)
        call.assert_called_once()
        self.assertEqual(call.call_args.args[0]['model'],'qwen3.8-max')
        self.assertEqual(len(call.call_args.args[2]),1)
        self.assertFalse(review_issue(row))
        self.assertEqual((row['answer_bbox'],row['coordinate_space']),(self.box,'template'))

    def test_strong_second_repairs_bad_format_only_with_clean_ink(self):
        primary=reading('q','F',count=1)
        second=reading('q','F')
        local={'ink_state':'ink','ink_bbox':self.box}
        crop=GlyphCrop({},[.16,.35,.65,.50])
        def fuse(first,second,**kw):
            return fuse_tf_readings(self.q,local,first,second,self.scan,self.ref,crop,kw.pop('outside',None),
                                    True,PAPER,checked_strong=True,risk=True,**kw)
        row=fuse(primary,second)
        self.assertEqual((row['verdict'],row['tf_decision']),('correct','strong_second'))
        self.assertTrue(review_issue(fuse({**primary,'ambiguous':True},second)))
        self.assertTrue(review_issue(fuse(primary,second,outside=[.28,.41,.31,.44])))
        self.assertTrue(review_issue(fuse(reading('q','T'),second)))
        self.assertTrue(review_issue(fuse(primary,second,primary_strong=True)))
        self.assertFalse(review_issue(fuse(reading('q','T'),second,arbitrated=reading('q','F'))))

    def test_reread_stops_on_network_or_bad_format_and_can_retry(self):
        config=run_config()
        config['tf_primary_model']='qwen3.7-flash'
        self.scan[211:219,205:215]=255
        primary=json.dumps({'items':[reading('q','F',1)]})
        second=json.dumps({'items':[reading('q','F')]})
        for reply,reason in [(('',{'http_status':503,'error':'mock'}),'HTTP 503'),
                             (('{"items":[]}',{}),'格式异常'),((second,{}),None)]:
            with self.subTest(reason=reason), patch('core.engine.call_model',side_effect=[(primary,{}),reply]) as call:
                row,=grade_tf_group(config,[self.q],self.scan,self.ref,
                                    {'q':{'ink_state':'ink','ink_bbox':self.box}},{},PAPER,lambda _:None)
                self.assertEqual([args.args[0]['model'] for args in call.call_args_list],
                                 ['qwen3.7-flash','qwen3.8-max'])
                if reason:
                    self.assertTrue(row['model_request_failed'])
                    self.assertEqual(row['verdict'],'needs_review')
                    self.assertIn(reason,row['reason'])
                else:self.assertFalse(review_issue(row))


@unittest.skipUnless(os.environ.get('GRADEDESK_602_SAMPLE') and os.environ.get('GRADEDESK_602_115_ARCHIVE'),
                     '需要重处理后的 602 班审查包与对齐扫描')
class Real602v116Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        d=load_project(Path(os.environ['GRADEDESK_602_SAMPLE']))
        cls.templates=d['blank']
        cls.questions=d['questions']
        cls.by_id={q['id']:q for q in cls.questions}
        cls.peers=[q for q in cls.questions if q['page']==2]
        cls.ref=decode(d['blank'][1])
        batch=[b for b in d['batches'] if b['name']=='602'][-1]
        cls.runs={f'S{n:03d}':latest_runs(d,batch['id'])[i] for n,i in enumerate(
            (i for i,s in enumerate(d['submissions']) if s.get('batch_id')==batch['id']),1)}
        with ZipFile(os.environ['GRADEDESK_602_115_ARCHIVE']) as archive:
            index=json.loads(archive.read('待复核索引.json'))
            cls.cases={case['case_id']:json.loads(archive.read(case['case'])) for case in index['cases']}

    def test_real_79_case_offline_replay_with_saved_reads(self):
        outcome={}
        scanned={}
        for key,case in self.cases.items():
            row=case['final']
            if not row.get('tf_status'):
                outcome[key]=row
                continue
            q=self.by_id[row['id']]
            alias=case['paper_alias']
            if alias not in scanned:
                scanned[alias]=decode(self.runs[alias]['review_pages']['2'])
            scan=scanned[alias]
            view=GlyphCrop({},row['read_box'])
            first=row.get('tf_reading') or {}
            second=row.get('tf_second') or {}
            outcome[key]=fuse_tf_readings(q,row,first,second,scan,self.ref,view,row.get('other_choice_box'),
                             bool(row.get('tf_recheck')),PAPER,checked_strong=True,
                             risk=high_risk(scan,self.ref,q,row))
        remaining=sum(review_issue(r) for r in outcome.values())
        moved=Counter(r.get('tf_decision') for r in outcome.values() if not review_issue(r))
        print(f'602 pipeline 116 replay: 79 -> {remaining}; decisions {dict(moved)}')
        self.assertEqual(len(outcome),79)
        self.assertGreaterEqual(moved['strong_second'],34)
        for key in ('S014_P2_P2-Q4-3','S014_P2_P2-Q4-5','S002_P1_P1-Q1-4','S022_P2_P2-Q3-10'):
            self.assertTrue(review_issue(outcome[key]),key)
        for key,case in self.cases.items():
            if not case['final'].get('tf_status'):
                self.assertEqual(outcome[key],case['final'])

    def test_saved_outside_rewrites_reach_expert_and_focused_verifier(self):
        for key,letter in (('S016_P2_P2-Q4-3','F'),('S033_P2_P2-Q4-5','T')):
            case=self.cases[key];run=self.runs[case['paper_alias']]
            q=self.by_id[case['question_id']]
            pg=run['review_pages']['2'];reg=run['registrations']['2']
            scan=decode(pg)
            own={r['id']:r for r in run['results'] if r['page']==2}
            red=separate_choice_ink(q,self.peers,scan,self.ref,own)
            self.assertIsNotNone(red,key)
            config=run_config()
            with patch('core.engine.call_model') as remote:
                row,=grade_tf_group(config,[q],scan,self.ref,own,{q['id']:red},PAPER,lambda _:None)
                remote.assert_not_called()
            expert=dict(inside_status='crossed_out',inside_letter='',outside_status='clean',
                        outside_letter=letter,final_source='outside',final_choice=letter,confidence='high',
                        final_bbox=None,reason='离线确认划掉旧答')
            focus=json.dumps({'items':[reading(q['id'],letter,answer_bbox=None)]})
            with patch('core.engine.call_model',side_effect=[(json.dumps(expert),{}),(focus,{})]) as remote:
                out,_=review_revisions(config,config['_tie_breaker'],{**run,'results':[row]},
                    self.peers,self.templates,PAPER,lambda _:None,lambda _:None,prepared={2:(pg,reg)},
                    evidence_cache={2:own})
            result,=out['results']
            self.assertFalse(review_issue(result),key)
            self.assertEqual((result['final_answer_bbox'],result['transcription']),(red,letter))
            self.assertEqual(remote.call_count,2)
            focus_image=decode(remote.call_args.args[2][0])
            self.assertTrue(np.any(np.all(focus_image==[0,152,70],axis=2)))
            self.assertNotEqual(remote.call_args_list[0].args[0]['model'],remote.call_args_list[1].args[0]['model'])
            if key.startswith('S016_'):
                mixed={**expert,'inside_status':'clean','inside_letter':letter,'final_source':'inside'}
                with patch('core.engine.call_model',side_effect=[
                    (json.dumps(mixed),{}),(json.dumps(expert),{}),(focus,{})
                ]) as remote:
                    verified,_=review_revisions(config,config['_tie_breaker'],{**run,'results':[row]},
                        self.peers,self.templates,PAPER,lambda _:None,lambda _:None,prepared={2:(pg,reg)},
                        evidence_cache={2:own})
                retained,=verified['results']
                self.assertFalse(review_issue(retained))
                self.assertEqual(retained['final_answer_bbox'],red)
                self.assertEqual(remote.call_count,3)

