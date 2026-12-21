import unittest
from types import SimpleNamespace
from unittest.mock import Mock,patch
from core.workflow import Workflow
from core.layout_approval import approve,approved
from core.roster_matcher import match_roster,read_headers
from core.pipeline import full_word_window

class LayoutTests(unittest.TestCase):
    def setUp(self):
        self.q=dict(id='a',page=1,write_box=[.2,.3,.4,.35])
        self.p=dict(blank=[dict(image='abc')],questions=[self.q])

    def test_stale_or_closed(self):
        app=SimpleNamespace(project=self.p,template_editor=Mock(),status=Mock(),grade_connections=Mock())
        for _ in range(2):
            Workflow.start_prepared_batch(app,'b',None,[self.q],0)
        self.assertEqual(app.template_editor.call_count,2)
        app.grade_connections.assert_not_called()
        approve(self.p)
        self.q['confirmed']=True
        self.assertTrue(approved(self.p))
        self.q['write_box'][2]=.55
        self.assertFalse(approved(self.p))
        approve(self.p)
        self.p['blank'][0]['image']='xyz'
        self.assertFalse(approved(self.p))

    def test_word_tail_and_next_slot(self):
        b=full_word_window(self.q,[self.q,dict(id='b',page=1,write_box=[.5,.3,.6,.35])],[.21,.31,.39,.33])
        self.assertGreater(b[2],.42)
        self.assertLessEqual(b[2],.45)

    def test_approve_marks_questions_layout_confirmed_and_clears_stale_note(self):
        self.q['auto_layout_note']='未唯一匹配印刷题干，沿用AI候选区域，需检查'
        approve(self.p)
        self.assertTrue(approved(self.p))
        self.assertTrue(self.q['layout_confirmed'])
        self.assertNotIn('auto_layout_note',self.q)

class MatchingTests(unittest.TestCase):
    students=[dict(id='a',number='5',name='林青'),dict(id='b',number='15',name='王晴')]

    def test_collision(self):
        a=dict(raw_student_no='05',raw_name='姓名：林青 学号05')
        b=dict(raw_student_no='5号',raw_name='王晴')
        for rows in ([a,b],[b,a]):
            result=match_roster(dict(enumerate(rows)),self.students)
            self.assertEqual({r['student_id'] for r in result.values()},{'a','b'})
        result=match_roster({0:a,1:b,2:dict(raw_student_no='15')},self.students)
        self.assertEqual(sum(r['student_id']=='b' for r in result.values()),1)
        self.assertIsNone(result[1]['student_id'])
        self.assertIsNone(match_roster({0:a,1:a},self.students)[0]['student_id'])

    def test_retry_only_unresolved(self):
        import numpy as np
        from core.geometry import encode
        header=encode(np.full((70,320,3),255,np.uint8))
        replies=iter(['{}','{"raw_name":"王晴","name_confidence":"high"}'])
        with patch('core.roster_matcher.roster_front',return_value=header),patch(
                'core.engine.call_model',side_effect=lambda *a:(next(replies),{})) as call:
            data=read_headers([(0,{})],None,[],{},students=self.students,remote={},local_ocr=lambda h:{})
            self.assertEqual(call.call_count,2)
            self.assertEqual(data[0][0]['raw_name'],'王晴')
