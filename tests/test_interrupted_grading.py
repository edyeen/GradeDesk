"""缺题与残句均不形成成绩。保留有效同组结果，避免重批整组。"""
import json
import unittest
from unittest.mock import patch

from core import engine, pipeline
from core.model_response import unfinished_grade_reason


class InterruptedGradingTests(unittest.TestCase):
    def test_short_complete_evidence_still_valid(self):
        for value in ('答对','正确','同义','单位错','字形','漏答','学生答错了','答 A','学生作答为 B','空白'):
            self.assertFalse(unfinished_grade_reason(value),value)
        for value in ('','　','学生答','学生作答为：','该生回答…','学生的答案','学生填写了','原答「'):
            self.assertTrue(unfinished_grade_reason(value),value)

    def test_fragment_does_not_count_or_hide_missing_siblings(self):
        raw=json.dumps([dict(id='one',verdict='partial',reason='学生答',score_ratio=.5)])
        ids=['one','two','three']
        got=engine.validate_items(engine.parse_json(raw),ids,True)
        self.assertEqual([r['id'] for r in got],ids)
        for r in got:
            self.assertTrue(r['model_request_failed'])
            self.assertFalse(r['is_blank'])
            self.assertEqual(r['verdict'],'needs_review')
            self.assertNotIn('score_ratio',r)
            self.assertNotIn('transcription',r)
        self.assertIn('完整判分依据',got[0]['reason'])
        self.assertIn('漏题',got[1]['reason'])

    def test_guided_batch_keeps_good_items_and_drops_incomplete_cache(self):
        raw=json.dumps(dict(items=[dict(id='a',verdict='partial',reason='学生答'),
                                   dict(id='b',verdict='incorrect',reason='少了单位')]))
        with patch.object(engine,'call_model',return_value=(raw,{'cache_key':'demo'})) as model, \
                patch('core.spending.forget_response') as forget:
            rows,bad=pipeline.read_group({'_grading_mode':'fast'},'模拟',[],['a','b','c'],'判分',
                                         lambda _:None,grading=True)
        self.assertEqual([v['id'] for v in rows],['b'])
        self.assertEqual(bad,{'a','c'})
        model.assert_called_once()
        forget.assert_called_once()

    def test_first_stage_text_survives_a_missing_grade(self):
        ids=['a','b','c']
        qs=[dict(id=k,label=k,page=1,type='简答题',prompt='写出做法',answer='分类',
                 rubric='答到关键动作得分',confirmed=True,mark_x=.5,mark_y=.4) for k in ids]
        reads=[dict(id=k,transcription='按种类分开放置'+k,uncertain=False,is_blank=False)
               for k in ids]
        grades=[dict(id='a',verdict='correct',reason='学生答',transcription=''),
                dict(id='b',verdict='correct',reason='已写出分类')]
        replies=[(json.dumps({'items':v}),{}) for v in (reads,grades)]
        with patch.object(engine,'call_model',side_effect=replies) as model:
            rows=engine.grade({},qs,[])
        self.assertEqual(model.call_count,2)
        self.assertEqual([r['transcription'] for r in rows],[r['transcription'] for r in reads])
        self.assertEqual([r['verdict'] for r in rows],['needs_review','correct','needs_review'])
