import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from core.answers import confirm_rubric, effective_rubric
from core.dual_review import _merge, _spelling_pair, reconcile_tie
from core.engine import call_model
from core.geometry import encode
from core.grading_modes import FLASH_URL, connections
from core.layout import review_issue
from core.pipeline import arbitration_target
from core.print_geometry import physical_page
from core.project_store import load_project, new_project, write_project
from core.revision_agent import _page_inputs, build_crop, fuse
from core.dual_review import shared_reviewer


BOX=[.30,.35,.47,.40]
SPLIT='读到的笔迹片段多于本题要求，请确认是否含旧答案残片或另一处作答'


def question(answer):
    return dict(id='q',label='1',page=1,type='单词拼写',prompt='Fill in',
                answer=answer,rubric='按词拼写',confirmed=True,write_box=BOX)


def row(read,verdict,**fields):
    return dict(id='q',page=1,transcription=read,literal_chars=list(read),verdict=verdict,
                uncertain=False,answer_bbox=BOX,mark_box=BOX,is_blank=False)|fields


class Pipeline121Tests(unittest.TestCase):
    def test_relay_does_not_resend_ambiguous_failures(self):
        for trouble in (OSError('socket closed'),
                        ('<html>Gateway</html>',dict(http_status=502,content_type='text/html')),
                        ('<!doctype html><title>Gateway</title>',dict(http_status=200)),
                        ('',dict(http_status=200))):
            with self.subTest(kind=trouble):
                g,r,_=connections(dict(timeout_seconds=60,max_calls=10,token_stop=1000),
                                  'official-a,official-b','https://relay.invalid/v1','relay','precise')
                c=shared_reviewer(g,r);seen=[]
                def send(config,prompt,pages):
                    seen.append((config['url'],config['key']))
                    if config['url']!=FLASH_URL:
                        if isinstance(trouble,Exception):raise trouble
                        return trouble
                    return '{}',dict(http_status=200)
                with patch('core.engine._call_model_network',side_effect=send):
                    if isinstance(trouble,Exception):
                        with self.assertRaises(OSError):call_model(c,'one',[])
                    else:
                        self.assertNotIn('fallback_model',call_model(c,'one',[])[1])
                self.assertEqual([x[1] for x in seen],['relay'])

    def test_wider_arbiter_crop_draws_a_thin_green_target_without_touching_source(self):
        original=np.full((101,201,3),255,np.uint8)
        work,target=arbitration_target(original,[.10,.10,.50,.50],[.20,.20,.40,.30])
        np.testing.assert_allclose(target,[.25,.25,.75,.5])
        red,green,blue=work[25,50]
        self.assertGreater(green,max(red,blue))
        self.assertTupleEqual(tuple(work[37,100]),(255,255,255))
        self.assertTrue((original==255).all())

    def test_strong_partial_and_split_misspelling_and_literal_disagreement(self):
        exact=question('seesaw')
        older=row('see sav','needs_review',reason=SPLIT)
        half=row('see saw','partial',score_ratio=.5)
        self.assertIs(_spelling_pair(older,half,exact,'qwen-plus','qwen-flash'),half)
        older=row('weelchair s','needs_review',reason=SPLIT)
        second=row('weelchairs','incorrect')
        self.assertIs(_spelling_pair(older,second,question('wheelchairs'),'qwen-plus'),second)
        cleared=row('wheelchair','incorrect',revision_state='replaced',revision='replaced',
                    final_answer_bbox=BOX,note='左侧旧作答已划去')
        self.assertIs(_spelling_pair(row('ove wheelchair','needs_review',reason=SPLIT),cleared,
                                     question('wheelchairs'),'qwen-plus'),cleared)
        earlier=row('asier','needs_review',literal_chars=list('easier'),
                    reason='整词读成「asier」，逐字母读成「easier」，请核对原字迹')
        corrected=row('easier','correct')
        self.assertIs(_spelling_pair(earlier,corrected,question('easier'),'qwen-max'),corrected)
        self.assertEqual(reconcile_tie(earlier,earlier,None,corrected,question('easier'),arbiter_model='qwen-max')[1],
                         'resolved')

    def test_near_uncertain_and_two_words_still_require_review(self):
        first=row('levex','incorrect')
        second=row('levex','needs_review',uncertain=True)
        self.assertTrue(review_issue(_merge(first,second,question('lever'),review_model='qwen-plus')[0]))
        first=row('ramp nature','needs_review',reason=SPLIT)
        second=row('ramp','incorrect')
        self.assertTrue(review_issue(_merge(first,second,question('basic'),review_model='qwen-plus')[0]))
        self.assertIsNone(_spelling_pair(first,second|{'note':'两个未划掉的答案'},question('basic'),'qwen-plus'))

    def test_confirmed_rubric_removes_suffix_and_explains_handwritten_range(self):
        for suffix in ('，待确认',', 待确认','待确认','，待教师确认。'):
            q=dict(type='单词拼写',rubric='按词拼写'+suffix)
            self.assertIn('待',effective_rubric(q))
            confirm_rubric(q)
            self.assertEqual(q['rubric'],'按词拼写')
        q=dict(type='开放问答',rubric='教师答案提取（旁注提示只能从lever,wheel,ramp中选），待确认',confirmed=True)
        rule=effective_rubric(q)
        self.assertNotIn('待确认',rule)
        self.assertIn('lever、wheel、ramp',rule)
        self.assertIn('范围外具体物品判错',rule)
        self.assertEqual(effective_rubric({**q,'rubric':rule}),rule)

    def test_v2_asset_and_print_frame_recover_template_pixels_without_bands(self):
        image=np.full((80,100,3),255,np.uint8)
        cv2.line(image,(32,30),(40,35),(0,0,0),2)
        page=encode(image)
        frame=dict(matrix=[[1.,0.,10.],[0.,1.,6.]],source_size=[100,80],target_size=[120,100])
        projected=physical_page(page,frame)
        with TemporaryDirectory() as tmp:
            file=Path(tmp)/'paper.gradedesk.json'
            project=new_project()
            project['blank']=[{**page,'paper_reference':'physical_blank_v093'}]
            project['runs']=[{'review_pages':{'1':projected},'registrations':{'1':{'print_frame':frame,'alignment_checked':True}}}]
            write_project(file,project)
            saved=load_project(file)
            run=saved['runs'][0]
            self.assertIn('image_ref',run['review_pages']['1'])
            pages=_page_inputs(run,[question('word')],saved['blank'],{}, {'_privacy_names':None},{1})
            np.testing.assert_array_equal(pages[1][0],image)
            # The live prepared page is already in template space, even when
            # its registration also carries the saved paper projection.
            prepared={1:(page,run['registrations']['1'])}
            np.testing.assert_array_equal(_page_inputs(run,[],saved['blank'],prepared,{}, {1})[1][0],image)

    def test_verified_crossed_choice_can_use_clean_outside_ink(self):
        ref=np.full((240,360,3),255,np.uint8)
        scan=ref.copy()
        q=question('C')|dict(type='选择题',write_box=[.35,.4,.42,.49])
        outside=[.27,.421,.32,.474]
        cv2.putText(scan,'C',(98,114),cv2.FONT_HERSHEY_SIMPLEX,.6,(0,0,0),2)
        crop=build_crop(scan,q,outside)
        reading=dict(inside_status='crossed_out',inside_letter='',outside_status='clean',
                     outside_letter='C',final_choice='C',final_source='outside',confidence='high')
        output=fuse(row('C','needs_review'),q,[q],{},scan,ref,crop,reading,outside,[195,270])
        self.assertEqual(output['verdict'],'correct')
        self.assertEqual(output['final_answer_bbox'],outside)
