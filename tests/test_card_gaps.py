"""重涂漏题、本地补漏和混排空白卡。全程合成图、离线替身。"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from core.blank_card_layout import detect_blank
from core.card_ai_layout import proposals
from core.card_gaps import repair
from core.geometry import decode, encode
from core.student_card_layout import _layout
from server import workflow_ops as wf
from server.question_batch import layout_token
from server.session import WorkspaceSession
from test_student_card_middle import row


def sample():
    gray = row()
    left,_,right = sorted(_layout(gray), key=lambda q:q['write_box'][0])
    for q,n in ((left,'1'),(right,'3')):
        q.update(id='p'+n,group='三·任务二',label=n,page=1,type='涂卡单选',
                 card_number_source='printed',layout_source='card_print')
    left.update(confirmed=True,answer='B',needs_context=False,rubric='教师答案')
    right.update(card_number_pending=True,card_number_note='第 1 题到第 3 题之间有跳号，请检查漏框')
    return [dict(encode(gray),student_card_template=True,pdf_mm=[195,270])],[left,right]


class GapTests(unittest.TestCase):
    def test_explicit_only_and_atomic(self):
        templates,rows = sample()
        with TemporaryDirectory() as d, patch('core.auto_layout.ocr_rows',return_value=[]), \
                patch('core.auto_layout.recognize_number_crops',return_value=[('2',.99)]), \
                patch('core.engine.call_model',side_effect=AssertionError('禁止外发')):
            s = WorkspaceSession(Path(d)/'ws')
            s.project.update(card_mode=True,blank=templates,questions=rows)
            token = layout_token(s)
            before = deepcopy(s.project)
            self.assertNotIn('project_id',before)
            setup = wf.get_setup_state(s)
            self.assertTrue(setup['can_repair_card'])
            self.assertFalse(setup['can_redetect_card'])
            with patch.object(s,'checkpoint',side_effect=OSError('no space')), self.assertRaises(OSError):
                wf.redetect_card(s,token)
            self.assertEqual(s.project,before)
            wf.redetect_card(s,token)
            self.assertTrue(s.project.get('project_id'))
            result = s.project['questions']
            self.assertEqual(result[0],rows[0])
            self.assertEqual([q['label'] for q in result],list('123'))
            self.assertFalse(any(q.get('card_number_pending') for q in result))
            self.assertNotIn('card_layout_edited',result[1])
            self.assertFalse(result[1]['answer'] or result[1]['confirmed'])
            self.assertEqual(result[2]['write_box'],rows[1]['write_box'])
            self.assertEqual(s.project['blank'][0]['pdf_mm'],[195,270])
            self.assertFalse(wf.get_setup_state(s)['can_repair_card'])
            cleaned = decode(s.project['blank'][0])
            self.assertFalse((cleaned[1663:1677,569:590] < 210).any())
            np.testing.assert_array_equal(cleaned[:1600],decode(templates[0])[:1600])
            with self.assertRaisesRegex(ValueError,'刷新'):
                wf.redetect_card(s,token)

    def test_reject_unverified_number_and_moved_box(self):
        templates,rows = sample()
        with patch('core.auto_layout.ocr_rows',return_value=[]):
            for digit,score in [('7',.99),('2',.8)]:
                with patch('core.auto_layout.recognize_number_crops',return_value=[(digit,score)]):
                    with self.assertRaises(ValueError):
                        repair(templates,rows)
        rows[0]['card_layout_edited'] = True
        with self.assertRaises(ValueError):
            repair(templates,rows)

    def test_ai_fallback_requires_single_verified_pair(self):
        templates,rows = sample()
        proposed = (1,[0,'三·任务二','2',2,[372,829,419,841],[347,829,359,840]])
        with patch('core.omr.detect',return_value=[]):
            found,skipped = proposals(rows,templates,[proposed])
            self.assertEqual((len(found),skipped),(1,0))
            self.assertEqual(len(found[0]['omr_boxes']),2)
            self.assertEqual(proposals(rows,[encode(row('number'))],[proposed]),([],1))
            self.assertEqual(proposals(rows,templates,[proposed,proposed]),([],2))

    def test_blank_mixed_sections_require_complete_evidence(self):
        page = encode(np.full((800,600,3),255,np.uint8))
        words = []
        page['local_ocr'] = dict(rows=words)
        seeded = []
        for i,group in enumerate(['一、填空','二、选择']):
            y = .25+.35*i
            words.append(dict(text=group,score=.99,box=[.1,y,.3,y+.02]))
            for j in range(2):
                x = .18+.35*j
                box = [x,y+.08,x+.15,y+.11]
                words.append(dict(text=str(j+1),score=.99,box=[x-.025,y+.085,x-.01,y+.1]))
                q = dict(page=1,type='涂卡单选' if i else '填空题',write_box=box,label=str(len(seeded)+1))
                if i:
                    q.update(omr_boxes=[box],option_letters=['A','B'])
                seeded.append(q)
        with patch('core.card_layout.detect_card_questions',return_value=seeded):
            self.assertIs(detect_blank([page],True),seeded)
            parsed = detect_blank([page])
            self.assertEqual([(q['group'],q['label']) for q in parsed],
                             [('一','1'),('一','2'),('二','1'),('二','2')])
            self.assertEqual(len({q['id'] for q in parsed}),4)
            words.pop()
            self.assertIs(detect_blank([page]),seeded)
