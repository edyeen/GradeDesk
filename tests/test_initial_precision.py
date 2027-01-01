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


class InitialBlankPrintedWordTests(unittest.TestCase):
    """Issue #18: verify suffix, full word, missing letter, adjacent printed word, and revision."""

    def _q(self, **overrides):
        base = dict(
            id='q1', label='1', page=1, type='首字母填空', group='四、根据首字母提示完成句子',
            prompt='1. He went on a t____ to Beijing.', answer='trip',
            rubric='拼写完全正确得1分，不允许给半对', confirmed=True, needs_context=False,
            write_box=[.35, .20, .55, .24],
        )
        base.update(overrides)
        return base

    def _grade(self, q, text, **extra):
        row = dict(id=q['id'], transcription=text, literal_chars=list(text),
                   is_blank=False, uncertain=False)
        row.update(extra)
        return spelling_verdict(q, row, spelling_spec(q), True)

    def _check_split(self, q, text, *, blocked):
        row = self._grade(q, text)
        if blocked:
            self.assertEqual(row['verdict'], 'needs_review')
            self.assertTrue(row['partial_score_hold'])
            self.assertNotIn('score_ratio', row)
        else:
            self.assertEqual(row['verdict'], 'partial')
            self.assertEqual(row['score_ratio'], .5)

    def test_required_initial_in_question_fields(self):
        for fields in (
            dict(rubric='不允许遗漏首字母'),
            dict(rubric='首字母不允许遗漏'),
            dict(rubric='必须写出首字母'),
            dict(rubric='请务必填写首字母'),
            dict(rubric='请不要遗漏首字母'),
            dict(rubric='别漏写首字母'),
            dict(group='请写上已给出的首字母，再补全单词'),
            dict(prompt='需要一并填写首字母。He took a t____.'),
            dict(group='无需写出首字母的读音，但必须写出首字母。'),
            dict(type='单词填空', group='', prompt='首字母也必须写出。He took a t____.'),
            dict(type='单词填空', group='根据首字母提示，必须写出完整单词'),
            dict(type='首字母填空（要求完整单词）'),
            dict(type='单词填空（首字母必写）'),
            dict(rubric='必须写出full word'),
            dict(rubric='不需要写出完整单词的释义，但首字母也必须写出'),
            dict(group='根据首字母提示，首字母也要重新填写'),
            dict(group='首字母不得遗漏', rubric='不需要写出完整单词'),
        ):
            # 保留各处“必须写首字母”的要求，同一作答分别核对默认断词给分和原题禁令。
            rule = fields.get('rubric', '拼写完全正确得1分')
            for rubric, blocked in ((rule, False), (rule + '，不允许给半对', True)):
                with self.subTest(fields=fields, rubric=rubric):
                    q = self._q(**dict(fields, rubric=rubric))
                    self.assertEqual(spelling_spec(q)[0], ['trip'])
                    self.assertEqual(self._grade(q, 'rip')['verdict'], 'incorrect')
                    self._check_split(q, 't rip', blocked=blocked)
                    self.assertEqual(self._grade(q, 'trip')['verdict'], 'correct')
                    for text in ('rip', 't rip'):
                        self.assertNotEqual(_text({'transcription': text}, q), 'trip')

    def test_optional_full_word_in_question_fields(self):
        for fields in (
            dict(rubric='不需要写出完整单词'),
            dict(type='单词填空', group='根据首字母提示，无需填写完整的单词'),
            dict(type='单词填空', group='', prompt='首字母已给出，不要求完整拼写。He took a t____.'),
            dict(type='首字母填空（不用写完整单词）'),
            dict(rubric='只写后半词，不允许给半对'),
            dict(rubric='不需要写出首字母'),
            dict(rubric='不用再写首字母'),
            dict(rubric='不要求填写首字母'),
            dict(rubric='无须重复写上首字母'),
            dict(rubric='不要写首字母，只填后半词'),
            dict(rubric='必须写出首字母后面的字母'),
            dict(rubric='不允许省略标点，只写剩余字母'),
            dict(rubric='首字母要求大写，已印好，只写剩余字母'),
            dict(group='根据首字母提示，只填后半词，不允许省略标点'),
            dict(group='首字母要求大写，已印好，只写剩余字母'),
            dict(prompt='Do not write the full word. He took a t____.'),
        ):
            with self.subTest(fields=fields):
                q = self._q(**fields)
                for text in ('rip', 't rip', 'trip'):
                    self.assertEqual(self._grade(q, text)['verdict'], 'correct')
                    self.assertEqual(_text({'transcription': text}, q), 'trip')
                self.assertEqual(self._grade(q, 'ri')['verdict'], 'incorrect')

    def test_suffix_full_word_and_printed_initial_space_split(self):
        # 1. Suffix only, full word, and '<printed initial> <suffix>' with non-omission '不允许' rubric
        q = self._q()
        self.assertEqual(self._grade(q, 'rip')['verdict'], 'correct')
        self.assertEqual(self._grade(q, 'trip')['verdict'], 'correct')
        spaced = self._grade(q, 't rip')
        self.assertEqual(spaced['verdict'], 'correct')
        self.assertEqual(_text({'transcription': 't rip'}, q), _text({'transcription': 'trip'}, q))
        self.assertEqual(_text({'transcription': 'rip'}, q), _text({'transcription': 'trip'}, q))

        # Group/prompt cue still enables printed-initial suffix even when type='单词填空'
        q_group = self._q(type='单词填空', group='三、根据首字母填空', rubric='拼写完全正确得1分')
        self.assertEqual(self._grade(q_group, 'rip')['verdict'], 'correct')

        # Multi-variant spelling answers (e.g., British/American) support both suffixes
        q_multi = self._q(prompt='What c____ is the bag?', answer='colour / color')
        self.assertEqual(self._grade(q_multi, 'olour')['verdict'], 'correct')
        self.assertEqual(self._grade(q_multi, 'olor')['verdict'], 'correct')
        self.assertEqual(self._grade(q_multi, 'c olour')['verdict'], 'correct')
        self.assertEqual(_text({'transcription': 'olour'}, q_multi), _text({'transcription': 'colour'}, q_multi))
        self.assertEqual(_text({'transcription': 'olor'}, q_multi), _text({'transcription': 'color'}, q_multi))

        # Rubrics explicitly allowing suffix-only must NOT be vetoed
        for allow_rubric in (
            '首字母已给出，只需填写剩余字母',
            '首字母不需要再写',
            '首字母无需写出，只写后半词',
            '首字母不用重复写',
            '只判对错，不允许给半对',
        ):
            with self.subTest(allow_rubric=allow_rubric):
                q_allow = self._q(rubric=allow_rubric)
                self.assertEqual(self._grade(q_allow, 'rip')['verdict'], 'correct')
                self.assertEqual(self._grade(q_allow, 't rip')['verdict'], 'correct')

        # “tr ip”是真正的词内断开，区别于允许只填后半词时的“t rip”。
        self._check_split(q, 'tr ip', blocked=True)
        self._check_split(self._q(rubric='拼写完全正确得1分'), 'tr ip', blocked=False)
        for strict_rubric in (
            '不允许省略首字母，必须写出完整单词',
            '不允许漏掉首字母',
            '不能少写首字母',
            '首字母不可省略',
            '首字母不允许漏掉',
            '首字母也需要再写一次',
            '首字母也要重新填写',
        ):
            with self.subTest(rubric=strict_rubric):
                q_full = self._q(rubric=strict_rubric)
                self.assertEqual(self._grade(q_full, 'rip')['verdict'], 'incorrect')
                self._check_split(q_full, 't rip', blocked=False)
                self._check_split(self._q(rubric=strict_rubric + '，不允许给半对'), 't rip', blocked=True)
        # Repeated leading letters ('ooze', 'llama') must NOT double-strip on spaced reads
        for prompt, answer, good_suffix, good_spaced, bad_spaced, bad_short in (
            ('The liquid will o____ out.', 'ooze', 'oze', 'o oze', 'o ze', 'ze'),
            ('We saw a l____ at the zoo.', 'llama', 'lama', 'l lama', 'l ama', 'ama'),
        ):
            with self.subTest(answer=answer):
                q_dbl = self._q(prompt=prompt, answer=answer)
                self.assertEqual(self._grade(q_dbl, good_suffix)['verdict'], 'correct')
                self.assertEqual(self._grade(q_dbl, good_spaced)['verdict'], 'correct')
                self.assertEqual(self._grade(q_dbl, bad_short)['verdict'], 'incorrect')
                self.assertNotEqual(self._grade(q_dbl, bad_spaced)['verdict'], 'correct')
                self.assertNotEqual(_text({'transcription': bad_spaced}, q_dbl), answer)
                self.assertNotEqual(_text({'transcription': bad_short}, q_dbl), answer)
        # Missing literal_chars or uncertain must stay needs_review even for 't rip'
        self.assertEqual(self._grade(q, 't rip', literal_chars=[])['verdict'], 'needs_review')
        self.assertEqual(self._grade(q, 't rip', uncertain=True)['verdict'], 'needs_review')

    def test_missing_letters_and_wrong_words_stay_incorrect(self):
        q = self._q()
        for wrong in ('ri', 'tri', 'trp', 'ip', 'trap', 'train', 'trips'):
            with self.subTest(wrong=wrong):
                self.assertEqual(self._grade(q, wrong)['verdict'], 'incorrect')
        # Printed initial + space + missing letter cannot silently pass
        self.assertEqual(self._grade(q, 't ri')['verdict'], 'needs_review')
        # Plural '-s' must NOT be confused with right adjacent word 'soon'
        q_soon = self._q(prompt='He went on a t____ soon.')
        self.assertEqual(self._grade(q_soon, 'trips')['verdict'], 'incorrect')

    def test_adjacent_printed_words_held_for_review_across_passes(self):
        from core.dual_review import _spelling_pair
        from core.evidence17 import both_exclude
        from core.score_agreement import resolve as score_resolve

        q = self._q(prompt='There are m____ students in our school.', answer='many')
        # Clean reads vs missing letters still graded accurately
        self.assertEqual(self._grade(q, 'any')['verdict'], 'correct')
        self.assertEqual(self._grade(q, 'many')['verdict'], 'correct')
        self.assertEqual(self._grade(q, 'man')['verdict'], 'incorrect')
        self.assertEqual(self._grade(q, 'mny')['verdict'], 'incorrect')

        # Adjacent printed words (exact, spaced, or glued) must stay needs_review
        contaminated = (
            'students', 'are', 'Students',
            'are many', 'many students', 'any students', 'm any students',
            'aremany', 'areany', 'manystudents', 'anystudents', 'aremanystudents',
            'm anystudents', 'many, students',
        )
        for sample in contaminated:
            with self.subTest(sample=sample):
                res = self._grade(q, sample)
                self.assertEqual(res['verdict'], 'needs_review')
                self.assertIn('印刷词', res['reason'])
                # Even with uncertain=True, certainly_wrong must NOT turn it into incorrect
                res_unc = self._grade(q, sample, uncertain=True)
                self.assertEqual(res_unc['verdict'], 'needs_review')

        # Precise dual-review / score-agreement / both_exclude / card_judge must NOT auto-fail
        box = [.35, .20, .55, .24]
        first = dict(id='q1', page=1, transcription='any students', literal_chars=list('any students'),
                     verdict='needs_review', reason='读数疑似混入相邻印刷词，请核对题框与原字迹',
                     uncertain=False, answer_bbox=box, mark_box=box, is_blank=False)
        second = dict(id='q1', page=1, transcription='anystudents', literal_chars=list('anystudents'),
                      verdict='incorrect', uncertain=False, answer_bbox=box, mark_box=box, is_blank=False)
        self.assertIsNone(_spelling_pair(first, second, q, 'qwen-plus'))
        self.assertIsNone(score_resolve(
            dict(first, transcription='students', literal_chars=list('students'), verdict='incorrect', reason='wrong'),
            dict(second, transcription='students', literal_chars=list('students')),
            q,
        ))
        self.assertFalse(both_exclude(
            dict(first, transcription='students', literal_chars=list('students'), verdict='incorrect', reason='wrong'),
            dict(second, transcription='students', literal_chars=list('students')),
            q,
        ))
        from core.card_judge import adjudicate
        cand = dict(first)
        self.assertFalse(adjudicate(cand, q, dict(confidence='high', verdict='incorrect',
                                                  answer='students', reason='printed', blank=False), [195, 270]))

    def test_revisions_and_clean_initial_notes(self):
        from core.auto_review import merge_auto_review
        from core.revisions import revision_state

        q = self._q()
        # Clean note mentioning printed initial + no revision must NOT trigger in_place
        for clean_note in (
            '印刷首字母t清晰，无划改',
            '题干给出首字母t，没有涂改',
            '首字母清晰，未划改',
            'first letter printed, no correction',
        ):
            with self.subTest(note=clean_note):
                self.assertIsNone(revision_state({'note': clean_note}))
        # Actual single-letter/initial revision still returns in_place
        self.assertEqual(revision_state({'note': '首字母被划改成b'}), 'in_place')
        self.assertEqual(revision_state({'note': '单词中间单个字母涂改'}), 'in_place')

        # Crossed-out rewrite: Pass 1 reads suffix 'rip', Pass 2 reads full 'trip' -> agrees cleanly
        box = [.35, .20, .55, .24]
        r1 = dict(id='q1', page=1, transcription='rip', literal_chars=list('rip'), verdict='correct',
                  uncertain=False, is_blank=False, revision_state='replaced',
                  final_answer_bbox=box, mark_box=box)
        r2 = dict(r1, transcription='trip', literal_chars=list('trip'))
        merged, resolved = merge_auto_review([r1], [r2], [q], {'q1': 'rewrite'})
        self.assertEqual(resolved, 1)
        self.assertEqual(merged[0]['verdict'], 'correct')
        self.assertEqual(merged[0]['auto_review'], 'resolved')

        # Ambiguous revision stays needs_review
        amb = self._grade(q, 'rip', revision='ambiguous', uncertain=True, note='划改后两处仍保留')
        self.assertEqual(amb['verdict'], 'needs_review')

    def test_pipeline_adds_initial_blank_guard_without_leaking_prompt_or_answer(self):
        import json
        import numpy as np
        from core.geometry import encode
        from core.pipeline import grade_template

        page = dict(encode(np.full((500, 361, 3), 255, np.uint8)), pdf_mm=[195, 270])
        qs = [
            self._q(id='q1', label='1', prompt='He went on a t____ to Beijing.', answer='trip', write_box=[.35, .20, .55, .24]),
            self._q(id='q2', label='2', prompt='There are m____ students.', answer='many', write_box=[.35, .30, .55, .34]),
            self._q(id='q3', label='3', prompt='Open the w____ now.', answer='window', write_box=[.35, .40, .55, .44]),
            self._q(id='q4', label='4', prompt='She likes a____ pie.', answer='apple', write_box=[.35, .50, .55, .54]),
        ]
        items = [
            dict(id='q1', transcription='rip', literal_chars=list('rip'), is_blank=False, uncertain=False, answer_bbox=[.1, .17, .55, .75], note='印刷首字母t清晰，无划改'),
            dict(id='q2', transcription='manystudents', literal_chars=list('manystudents'), is_blank=False, uncertain=False, answer_bbox=[.1, .17, .55, .75], note=''),
            dict(id='q3', transcription='windo', literal_chars=list('windo'), is_blank=False, uncertain=False, answer_bbox=[.1, .17, .55, .75], note=''),
            dict(id='q4', transcription='a pple', literal_chars=list('a pple'), is_blank=False, uncertain=False, answer_bbox=[.1, .17, .55, .75], note=''),
        ]
        def fake_model(config, prompt, pages):
            self.assertIn('相邻印刷词', prompt)
            for secret in ('trip', 'many', 'window', 'apple', 'Beijing', 'students'):
                self.assertNotIn(secret, prompt)
            return json.dumps({'items': items}), {}

        with patch('core.engine.call_model', side_effect=fake_model):
            run = grade_template({}, qs, [page], {'pages': [page], 'mapping': [1]}, [195, 270], lambda _: None)
        verdicts = {r['id']: r['verdict'] for r in run['results']}
        self.assertEqual(verdicts, {'q1': 'correct', 'q2': 'needs_review', 'q3': 'incorrect', 'q4': 'correct'})
        self.assertIsNone(run['results'][0].get('revision_state'))
