import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from core.auto_review import _text
from core.card_judge import judge_pending, independent_card_review
from core.layout import enforce_run_review_holds, review_issue
from core.spelling import spelling_spec, spelling_verdict
from core.project_store import new_project, load_project, write_project


class PrecisionTests(unittest.TestCase):
    def test_printed_initial(self):
        for word in ('mix','Nobody','trip','Thousands','Once'):
            q=dict(id='q',type='首字母填空',confirmed=True,prompt='Write '+word[0]+'___',answer=word,rubric='只写剩余字母')
            def grade(question, text):
                return spelling_verdict(question,dict(transcription=text,literal_chars=list(text)),spelling_spec(question),True)['verdict']
            self.assertEqual(grade(q,word[1:]),'correct')
            self.assertEqual(grade(q,word),'correct')
            self.assertEqual(_text(dict(transcription=word[1:]),q),_text(dict(transcription=word),q))
            self.assertEqual(grade(q,word[2:]),'incorrect')
            for change in [dict(prompt='____'),dict(type='单词拼写'),dict(prompt='z____'),dict(rubric='要求完整单词')]:
                self.assertEqual(grade(dict(q,**change),word[1:]),'incorrect')

    def test_reject_non_initial_and_ambiguous_gaps(self):
        q=dict(type='首字母填空',confirmed=True,prompt='A___',answer='apple',rubric='按拼写判分')
        for change in [dict(prompt='A ___'),dict(prompt='a___ and ____'),dict(rubric='区分大小写'),
                       dict(rubric='必须完整写出'),dict(rubric='首字母也要写')]:
            self.assertEqual(spelling_spec(dict(q,**change))[0],['apple'])

    def test_duplicate_or_missing_reader(self):
        pair=dict(state='uncertain',first=dict(read_model='reader'),second=dict(read_model='checker'))
        run=dict(dual_review=dict(items={'q':pair}))
        self.assertFalse(independent_card_review(run,'missing','judge'))
        pair['second']['fallback_model']='relay/reader:free'
        self.assertFalse(independent_card_review(run,'q','judge'))
        pair['second']['fallback_model']='relay/judge'
        self.assertFalse(independent_card_review(run,'q','judge'))
        pair['second']=None
        self.assertFalse(independent_card_review(run,'q','judge'))

    def test_retry_after_reload_and_actual_fallback(self):
        pair=dict(state='conflict',first=dict(read_model='reader'),second=dict(read_model='checker'))
        row=dict(id='q',page=1,verdict='needs_review',answer_bbox=[.3,.3,.34,.32],literal_chars=['x'])
        run=dict(results=[row],dual_review=dict(items={'q':pair}),grading_mode='precise')
        q=dict(id='q',page=1,type='单词拼写',answer='mix',rubric='拼写',confirmed=True,write_box=[.3,.3,.35,.35])
        enforce_run_review_holds(run)
        self.assertTrue(row['incomplete_review_hold'])
        response='{"confidence":"high","answer":"mix","verdict":"correct","reason":"清晰","blank":false}'
        with (patch('core.card_judge.card',return_value=('test',[])),
              patch('core.engine.call_model',side_effect=[(response,{'fallback_model':'vendor/checker'}),
                                                          (response,{'fallback_model':'judge2'})])):
            def retry():
                judge_pending({'_tie_breaker':{'model':'judge'}},run,[q],[195,270],lambda _:None,lambda _:None)
            retry()
            self.assertTrue(review_issue(row))
            self.assertNotIn('precision_review',run)
            retry()
        with TemporaryDirectory() as folder:
            path=Path(folder)/'test.gradedesk.json'
            write_project(path,dict(new_project(),runs=[run],questions=[q]))
            saved=load_project(path)['runs'][0]
        self.assertFalse(review_issue(saved['results'][0]))
        third=saved['precision_review']['items']['q']['third']
        self.assertEqual(third['read_model'],'judge2')
        self.assertEqual(third['transcription'],'mix')
        self.assertNotIn('literal_chars',third)

    def test_card_review_saved(self):
        pair=dict(state='conflict',first=dict(read_model='reader'),second=dict(read_model='checker'))
        row=dict(id='q',verdict='needs_review',read_model='reader',page=1)
        run=dict(results=[row],dual_review=dict(items={'q':pair}))
        self.assertFalse(independent_card_review(run,'q','custom/reader'))
        self.assertFalse(independent_card_review(run,'q','checker'))
        def approve(row,*args):
            row.update(verdict='correct',transcription='yes',uncertain=False,mark_box=[.1,.2,.2,.3])
            return True
        with (
            patch('core.card_judge.card',return_value=('test',[])),
            patch('core.card_judge.ask',return_value=dict(confidence='high',verdict='correct')),
            patch('core.card_judge.adjudicate',side_effect=approve),
        ):
            judge_pending({'_tie_breaker':{'model':'judge'}},run,[dict(id='q',confirmed=True)],None,None,lambda _:None)
        enforce_run_review_holds(run)
        self.assertFalse(review_issue(row))
        self.assertEqual(run['precision_review']['items']['q']['third']['read_model'],'judge')
        pair['state']='missing'
        self.assertFalse(independent_card_review(run,'q','judge'))
        enforce_run_review_holds(run)
        self.assertTrue(review_issue(row))
