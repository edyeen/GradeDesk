"""精确双判的单词首尾标点。只用自编题和内存模拟的模型响应。"""
import json
import unittest
from copy import deepcopy
from unittest.mock import patch

import cv2
import numpy as np

from core.auto_review import grade_with_review
from core.dual_review import _merge
from core.geometry import encode
from core.layout import review_issue
from core.spelling import spelling_spec, spelling_verdict


Q = dict(id='q', label='1', page=1, type='单词拼写', confirmed=True,
         prompt='Write the word ____', answer='harbor', rubric='按拼写给分',
         write_box=[.15, .25, .50, .32])
INK = [.19, .27, .32, .30]


def read(word, **changes):
    row = dict(id='q', page=1, transcription=word, literal_chars=list(word),
               uncertain=False, is_blank=False, ink_bbox=INK, mark_box=INK, reviewed=False)
    row.update(spelling_verdict(Q, row, spelling_spec(Q), True))
    return dict(row, **changes)


def merge(first, second, q=Q, **options):
    args = dict(precise=True, initial_model='reader', review_model='auditor')
    return _merge(first, second, q, **dict(args, **options))


class PreciseSpellingPunctuation(unittest.TestCase):
    def test_same_letters_keep_original_reading_and_position(self):
        for a, b in [('harbor', 'harbor.'), (',harbor', 'harbor'), ('Harbor,', 'harbor')]:
            with self.subTest(a=a, b=b):
                first, second = read(a), read(b)
                original = deepcopy((first, second))
                result, state = merge(first, second)
                self.assertEqual((state, result['verdict']), ('agreed', 'correct'))
                self.assertFalse(review_issue(result))
                self.assertEqual(result['transcription'], a)
                self.assertEqual(result['mark_box'], INK)
                self.assertEqual((first, second), original)

    def test_each_reader_must_supply_literal_and_location_evidence(self):
        for change in (dict(literal_chars=None), dict(literal_chars=[]),
                       dict(literal_chars=['harbor']), dict(literal_chars=list('harbo')),
                       dict(ink_bbox=None), dict(ink_bbox=[.19,.38,.32,.41]), dict(mark_box=None),
                       dict(uncertain=True), dict(rejected_read={'text':'harbors'}),
                       dict(geometry_review=True), dict(position_pending=True),
                       dict(crop_suspect=True), dict(source_location_conflict=True),
                       dict(revision_state='replaced', final_answer_bbox=INK),
                       dict(note='两处作答'), dict(teacher_verdict=True),
                       dict(spelling_checked=False), dict(model_request_failed=True), dict(score_ratio=.5)):
            for index in (0,1):
                with self.subTest(index=index, change=change):
                    pair = [read('harbor.'), read('harbor')]
                    pair[index].update(change)
                    self.assertNotIn(merge(*pair)[1], ('agreed','resolved'))

    def test_no_evidence_from_duplicate_model_or_missing_review(self):
        first, second = read('harbor.'), read('harbor')
        self.assertEqual(merge(first, None)[1], 'missing')
        self.assertEqual(merge(first, second, review_model=None)[1], 'conflict')
        self.assertEqual(merge(first, dict(second, fallback_model='vendor/reader:free'))[1], 'conflict')
        self.assertEqual(merge(first, second, precise=False)[1], 'conflict')

    def test_no_general_punctuation_or_letter_forgiveness(self):
        for word in ('harbo', 'harb?r', 'har,bor', 'harbor?', 'harbor/port', 'har bor', "harbor'"):
            with self.subTest(word=word):
                self.assertNotIn(merge(read('harbor'), read(word))[1], ('agreed','resolved'))
        for q in (dict(Q, rubric='标点必须正确'), dict(Q, prompt='Include a comma.'),
                  dict(Q, type='拼音拼写'), dict(Q, answer='harbors'),
                  dict(Q, answer='harbor city'),
                  dict(Q, rubric='区分大小写', answer='Harbor')):
            with self.subTest(q=q):
                self.assertNotIn(merge(read('harbor'), read('harbor.'), q)[1], ('agreed','resolved'))

    def test_open_answers_keep_their_existing_comparison(self):
        q = dict(Q, type='英语简答题', rubric='按含义判分')
        first = read('harbor', spelling_checked=False)
        second = read('harbor.', spelling_checked=False)
        self.assertEqual(merge(first, second, q), (first, 'agreed'))

    def run_sheet(self, words, *, arbitration=False):
        paper = [195,270]
        sheet = np.full((1350,975,3),255,np.uint8)
        blank = dict(encode(sheet), paper_reference='physical_blank_v093', pdf_mm=paper)
        questions = []
        for i, (key, (word, _, _)) in enumerate(words.items()):
            y = 280 + 140*i
            questions.append(dict(Q, id=key, label=str(i+1), answer=word,
                                  write_box=[.15,(y-37)/1350,.44,(y+13)/1350]))
            cv2.putText(sheet, word, (180,y), cv2.FONT_HERSHEY_SIMPLEX, .75, (0,0,0), 2)
        page = dict(encode(sheet), pdf_mm=paper)
        calls = []

        def offline(config, prompt, images):
            calls.append(config['model'])
            items = []
            for key, (reference, a, b) in words.items():
                word = {'reader':a, 'auditor':b, 'arbiter':reference}[config['model']]
                if word is not None and f'"{key}"' in prompt:
                    items.append(dict(id=key, transcription=word, literal_chars=list(word),
                                      uncertain=False, is_blank=False, answer_bbox=[.16,.3,.5,.72]))
            return json.dumps(dict(items=items)), dict(http_status=200, finish_reason='stop')

        config = dict(model='reader', _grading_mode='precise')
        if arbitration:
            config['_tie_breaker'] = dict(model='arbiter')
        with patch('core.engine._call_model_network', side_effect=offline):
            run = grade_with_review(config, questions,
                                    [blank], dict(mapping=[1], pages=[page]), paper, lambda _:None,
                                    reviewer=dict(model='auditor'), scope='all',
                                    prepared={1:(page, {'alignment_checked':True})})
        return run, calls

    def test_offline_sheet_keeps_real_disagreements_pending(self):
        words = {'p1': ('harbor','harbor','harbor.'), 'p2': ('sunrise',',sunrise','sunrise'),
                 'same': ('salt','salt','salt'), 'short': ('helmet','helmet','helme'),
                 'unclear': ('kitten','kitten','kit?en'), 'space': ('coast','coast','co ast'),
                 'missing': ('tulip','tulip',None)}
        run, calls = self.run_sheet(words)
        self.assertEqual(calls, ['reader','auditor'])
        self.assertEqual({r['id'] for r in run['results'] if review_issue(r)},
                         {'short','unclear','space','missing'})
        self.assertEqual(run['auto_review_summary']['remaining'], 4)
        pairs = run['dual_review']['items']
        self.assertEqual(pairs['missing']['state'], 'missing')
        for key in ('p1','p2','same'):
            self.assertEqual(pairs[key]['state'], 'agreed')
            self.assertEqual(pairs[key]['first']['transcription'], words[key][1])
            self.assertEqual(pairs[key]['second']['transcription'], words[key][2])
            self.assertEqual(pairs[key]['first']['verdict'], 'correct')
            self.assertEqual(pairs[key]['second']['verdict'], 'correct')

    def test_independent_words_do_not_need_a_third_call(self):
        words = {'t1': ('lagoon','lagoon,','lagoon'), 't2': ('finch','finch','.finch')}
        run, calls = self.run_sheet(words, arbitration=True)
        self.assertEqual(calls, ['reader','auditor'])
        self.assertEqual(len(run['results']), 2)
        for row in run['results']:
            self.assertEqual(row['verdict'], 'correct')
            self.assertFalse(review_issue(row))
