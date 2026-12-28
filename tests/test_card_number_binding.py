"""Student stack regression. Only shapes and invented answer keys."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from core.geometry import encode, decode
from core.student_card_layout import build_student_card_layout
from core.student_card_numbers import bind_bubbles, number_candidates
from server import workflow_ops as wf
from server.session import WorkspaceSession


def group(y, n=None):
    q = dict(page=1, type='涂卡单选', write_box=[.18,y,.40,y+.02],
             omr_boxes=[[.18+i*.06,y,.22+i*.06,y+.02] for i in range(4)])
    if n:
        q['_printed_number'] = n
    return q


def sample_card():
    a = np.full((1400,1000,3),255,np.uint8)
    for i in range(8):
        y = 420+i*65 if i else 314
        if i:
            cv2.putText(a,f'{i}.',(104,y+23),cv2.FONT_HERSHEY_SIMPLEX,.7,(20,)*3,2)
        for j,letter in enumerate('ABCD'):
            x = 169+j*62
            cv2.rectangle(a,(x,y),(x+36,y+26),(35,)*3,2)
            cv2.putText(a,letter,(x+10,y+20),cv2.FONT_HERSHEY_SIMPLEX,.55,(80,)*3,1)
            if j == i%4:
                d = 4 if i == 4 else -2
                cv2.rectangle(a,(x-d,y-d),(x+36+d,y+26+d),(10,)*3,-1)
    return encode(a)


class StudentCardNumbers(unittest.TestCase):
    def test_tall_letter_stems_cannot_split_a_wide_cell_into_two_questions(self):
        from core.student_card_layout import _layout
        g = np.full((1800,1300),255,np.uint8)
        for y in range(585,966,76):
            for i in range(4):
                x = 230 + i*74
                g[y:y+31,x:x+47]=40
                g[y+2:y+29,x+2:x+45]=255
                if i in (1,3):
                    g[y+6:y+25,x+18:x+21]=50
                    g[y+6:y+8,x+18:x+30]=50
                    g[y+23:y+25,x+18:x+30]=50
        rows = _layout(g)
        self.assertEqual([len(q['omr_boxes']) for q in rows],[4]*6)
        for q in rows:
            np.testing.assert_allclose([box[0]*1300 for box in q['omr_boxes']], [230,304,378,452],atol=1)

    def test_example_and_unanimous_fourth_do_not_shift_the_key(self):
        page = sample_card()
        words = [dict(text=f'{i}.', score=.99, box=[.103,(420+i*65)/1400,.124,(444+i*65)/1400])
                 for i in range(1,8) if i != 1]
        with patch('core.ocr_setup.find_local_models',return_value={'a':1,'b':1,'c':1}), \
                patch('core.auto_layout.ocr_rows',return_value=words), \
                patch('core.auto_layout.recognize_number_crops',return_value=[('1.',.999)]) as rec:
            templates, rows = build_student_card_layout([page]*5,False)
        self.assertEqual(len(rec.call_args.args[0]), 1)
        self.assertEqual([q['label'] for q in rows],list('1234567'))
        self.assertFalse(any(q.get('card_number_pending') for q in rows))
        for i,q in enumerate(rows,1):
            self.assertAlmostEqual(q['write_box'][1]*1400,420+i*65,delta=6)
            self.assertEqual(len(q['omr_boxes']),4)
        self.assertLess(int(decode(page)[693,185,0]),30)
        self.assertGreater(int(decode(templates[0])[693,185,0]),230)

    def test_no_ocr_never_silently_approves_positional_labels(self):
        with patch('core.ocr_setup.find_local_models',return_value={}):
            _, rows = build_student_card_layout([sample_card()],False)
        self.assertEqual(len(rows),7)
        self.assertTrue(all(q['card_number_pending'] for q in rows))

    def test_header_cue_and_nearby_number_do_not_steal_a_row(self):
        qs = [group(.225),group(.257),group(.281)]
        words = [dict(text='填涂示例',score=.95,box=[.05,.225,.16,.245]),
                 dict(text='2.',score=.99,box=[.12,.282,.15,.30])]
        bind_bubbles(None,qs,words)
        self.assertEqual(len(qs),2)
        rows = number_candidates(qs)
        self.assertTrue(rows[0]['card_number_pending'])
        self.assertNotEqual(rows[0]['label'],'2')
        self.assertEqual(rows[1]['label'],'2')
        self.assertTrue(rows[1]['card_number_pending'])

    def test_gap_duplicate_and_out_of_order_are_not_renumbered(self):
        for ns in ([1,2,4,5],[1,2,2,4],[1,3,2,4]):
            expected = [str(n) for n in ns]
            rows = number_candidates([group(.3+i*.04,n) for i,n in enumerate(ns)])
            self.assertEqual([q['label'] for q in sorted(rows,key=lambda q:q['write_box'][1])],expected)
            self.assertEqual(len(set(q['id'] for q in rows)),len(rows))
            self.assertTrue(any(q.get('card_number_pending') for q in rows))


class NumberReview(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.s = WorkspaceSession(self.root/'ws')
        blank = dict(encode(np.full((100,100,3),255,np.uint8)),student_card_template=True)
        self.s.project.update(card_mode=True, blank=[blank], context=[dict(blank,student_card_template=False,card_paper='blank')],
                              questions=number_candidates([group(.3,1),group(.4),group(.5,3)]))
        self.s.checkpoint()

    def token(self):
        return wf.get_questions_state(self.s)['layout_token']

    def test_no_calls_no_paste_and_no_confirmation_of_placeholder(self):
        with patch.object(wf,'_answer_config',side_effect=AssertionError('不可调用模型')):
            with self.assertRaisesRegex(ValueError,'核对题号'):
                wf.start_analyze_task(self.s,None)
        with self.assertRaisesRegex(ValueError,'核对题号'):
            wf.update_setup_options(self.s,pasted='1.A 2.B 3.C')
        with self.assertRaisesRegex(ValueError,'实际印刷'):
            wf.confirm_card_numbers(self.s,self.token())
        self.assertFalse(any(q['answer'] for q in self.s.project['questions']))

    def test_teacher_edits_checked_before_answer_import_and_on_reopen(self):
        qid = self.s.project['questions'][1]['id']
        old = self.token()
        wf.update_question(self.s,qid,dict(label='03',confirm=False))
        with self.assertRaisesRegex(ValueError,'刷新'):
            wf.confirm_card_numbers(self.s,old)
        with self.assertRaisesRegex(ValueError,'重复'):
            wf.confirm_card_numbers(self.s,self.token())
        wf.update_question(self.s,qid,dict(label='2',confirm=False))
        before = deepcopy(self.s.project['questions'])
        with patch.object(self.s,'checkpoint',side_effect=OSError('write failed')):
            with self.assertRaises(OSError):
                wf.confirm_card_numbers(self.s,self.token())
        self.assertEqual(self.s.project['questions'],before)
        state = wf.confirm_card_numbers(self.s,self.token())['questions']
        self.assertFalse(state['layout_approved'])
        self.assertFalse(any(q.get('card_number_pending') or q['confirmed'] or q['answer'] for q in state['items']))
        self.assertEqual(state['items'][1]['card_number_source'],'teacher')
        other = WorkspaceSession(self.root/'other')
        other.open_project(str(self.s.path))
        wf.update_setup_options(other,pasted='1.A 2.B 3.C')
        self.assertEqual([q['answer'] for q in other.project['questions']],list('ABC'))
