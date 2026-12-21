import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import numpy as np

from core.project_store import load_project
from core.geometry import decode, encode
from core.pipeline import grade_template
from core.spelling import merge_spelling_results, spelling_spec, spelling_verdict


def question(id, answer, kind='选词填空', **kwargs):
    return dict(id=id, label=id, page=1, type=kind, prompt='This prompt discloses '+answer,
                answer=answer, rubric='按词库填空', confirmed=True,
                write_box=[.35,.20,.62,.24], **kwargs)


def reading(id, transcription, chars=None, **extra):
    return dict(id=id, transcription=transcription, literal_chars=list(transcription) if chars is None else chars,
                is_blank=False, uncertain=False, answer_bbox=[.1,.17,.55,.75]) | extra


class StrictSpellingTests(unittest.TestCase):
    def test_chinese_and_tone_marked_pinyin_are_not_english_spelling_tasks(self):
        for kind, answer in (
            ('选词填空（关联词）', '因为'),
            ('选词填空（关联词）', '虽然 / 尽管'),
            ('选词填空（关联词）', '因为 / because'),
            ('拼音拼写', 'qiāo'),
            ('拼音拼写', 'qia\u0304o'),
        ):
            with self.subTest(kind=kind, answer=answer):
                self.assertIsNone(spelling_spec(question('q', answer, kind)))

    def test_ascii_english_spelling_tasks_remain_enabled(self):
        self.assertEqual(spelling_spec(question('q', 'bridge')), (['bridge'], False))

    def test_literal_wrong_correct_alternatives_and_open(self):
        for expected, raw, verdict in [('bridge','bridg','incorrect'), ('pushed','puched','incorrect'),
                                        ('pushed','push','incorrect'),('colour / color','COLOR','correct'),
                                        ('gave up / quit','gave up','correct')]:
            q=question('q',expected)
            self.assertEqual(spelling_verdict(q,reading('q',raw),spelling_spec(q),True)['verdict'],verdict)
        self.assertIsNone(spelling_spec(question('q','bridge','翻译')))
        self.assertIsNone(spelling_spec(question('q','B','单选')))
        self.assertIsNone(spelling_spec(question('q','bridge','简答')))

    def test_ambiguous_or_silently_normalized_read_is_not_correct(self):
        q=question('q','bridge')
        for r in (reading('q','bridge',list('bridg')), reading('q','bridge',[]),
                  reading('q','brid?e',uncertain=True),reading('q','bridge / bridg')):
            self.assertEqual(spelling_verdict(q,r,spelling_spec(q),True)['verdict'],'needs_review')

    def test_spell_requests_omit_printed_context_and_never_delegate_score(self):
        img=np.full((500,361,3),255,np.uint8)
        img[25:65]=0  # stand-in for the printed word bank, well outside every crop
        page=dict(encode(img),pdf_mm=[195,270])
        qs=[question('first','bridge'),question('fifth','pushed')]
        data=[reading('first','bridg'),reading('fifth','puched')]
        def model(config,prompt,pages):
            self.assertNotIn('bridge',prompt)
            self.assertNotIn('pushed',prompt)
            self.assertNotIn('This prompt',prompt)
            self.assertIn('literal_chars',prompt)
            self.assertEqual(len(pages),2)
            self.assertTrue(all(decode(p).min()==255 for p in pages))
            return json.dumps({'items':data}),{}
        sub={'pages':[page],'mapping':[1]}
        with patch('core.engine.call_model',side_effect=model) as call:
            run=grade_template({},qs,[page],sub,[195,270],lambda _:None)
        self.assertEqual(call.call_count,1)
        self.assertEqual([r['verdict'] for r in run['results']],['incorrect','incorrect'])
        self.assertTrue(all(r['mark_box'] for r in run['results']))

    def test_recheck_routes_only_spelling_and_preserves_other_rows_and_teacher_judgment(self):
        q=question('q','bridge')
        q2=question('q2','pushed')
        q3=question('translate','go away','翻译')
        page=dict(encode(np.full((500,361,3),255,np.uint8)),pdf_mm=[195,270])
        sub={'pages':[page],'mapping':[1]}
        with patch('core.engine.call_model',return_value=(json.dumps({'items':[reading('q','bridg')]}),{})) as call:
            checked=grade_template({},[q,q2,q3],[page],sub,[195,270],lambda _:None,only_ids={'q'})
        self.assertEqual([p['name'] for p in call.call_args.args[2]],['q'])
        base={'label':'q','verdict':'correct','transcription':'bridge','reviewed':True,
              'mark_box':[.35,.20,.44,.24],'ink_bbox':[.34,.205,.45,.235]}
        untouched=dict(base,id='translate',transcription='Go home.')
        teacher=dict(base,id='q2',teacher_verdict=True)
        rows=[dict(base,id='q'),teacher,untouched]
        run={'results':rows,'original_results':rows}
        after=merge_spelling_results(run,checked,[195,270])
        self.assertEqual(after[0]['verdict'],'incorrect')
        self.assertFalse(after[0]['reviewed'])
        self.assertEqual(after[1:],[teacher,untouched])
        self.assertEqual(run['results'][0]['verdict'],'correct')

    def test_missing_work_area_remains_pending_instead_of_using_whole_page(self):
        q=question('q','bridge')
        q.pop('write_box')
        page=dict(encode(np.full((500,361,3),255,np.uint8)),pdf_mm=[195,270])
        sub={'pages':[page],'mapping':[1]}
        with patch('core.engine.call_model') as call:
            result=grade_template({},[q],[page],sub,[195,270],lambda _:None)['results'][0]
        call.assert_not_called()
        self.assertEqual(result['verdict'],'needs_review')

    @unittest.skipUnless(os.environ.get('GRADEDESK_PROJECT10'),'需要项目10原始副本')
    def test_project10_actual_scan_crops_and_recorded_misspellings(self):
        p=load_project(Path(os.environ['GRADEDESK_PROJECT10']))
        qs=p['questions']
        ids={q['id'] for q in qs if q['answer'] in ('bridge','pushed') and spelling_spec(q)}
        run=next(r for r in p['runs'] if {'bridg','puched'} <= {
                 row['transcription'] for row in r.get('original_results',r['results'])})
        existing={r['id']:r['transcription'] for r in run.get('original_results',run['results'])}
        called=[]
        def fake_reader(config,prompt,pages):
            self.assertEqual({page['name'] for page in pages},ids)
            self.assertTrue(all(65<=decode(page).shape[0]<145 for page in pages))
            self.assertTrue(all(decode(page).min()<155 for page in pages))
            self.assertNotIn('bridge',prompt)
            items=[reading(page['name'],existing[page['name']]) for page in pages]
            called.append(items)
            return json.dumps({'items':items}),{}
        with patch('core.engine.call_model',side_effect=fake_reader):
            out=grade_template({},qs,p['blank'],p['submissions'][run['submission']],
                               [195,270],lambda _:None,only_ids=ids)
        self.assertEqual(len(called),1)
        self.assertEqual({(r['transcription'],r['verdict']) for r in out['results']},
                         {('bridg','incorrect'),('puched','incorrect')})
