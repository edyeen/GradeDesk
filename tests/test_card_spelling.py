"""匿名合成答题卡，验证新判分与保留复核的边界。"""
from contextlib import nullcontext
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from core import card_spelling as card
from core.auto_review import grade_with_review
from core.dual_review import _merge
from core.geometry import encode
from core.layout import enforce_run_review_holds, review_issue
from core.ownership import fraction
from core.revisions import merge_rechecked_answer
from core.spelling import spelling_spec, spelling_verdict


Q = dict(id='w-1', page=1, group='一', label='1', type='填空题', prompt='单词拼写',
         answer='planet', rubric='单词拼写，逐字母核对', confirmed=True,
         write_box=[.3, .3, .66, .33], number_bbox=[.27, .311, .285, .32],
         card_number_source='printed', layout_confirmed=True, layout_source='card_print')
REG = dict(accepted=True, alignment_checked=True, residual_px=1.5, ink_status='available')
EMPTY = dict(id='w-1', transcription='', uncertain=False, is_blank=True, literal_chars=[], answer_bbox=None)
WEAK = dict(ink_state='uncertain', ink_bbox=None)
PAPER = [195, 270]


def sheet():
    ref = np.full((1800, 1300, 3), 255, np.uint8)
    cv2.line(ref, (390, 582), (858, 582), (42, 42, 42), 3)
    scan = np.roll(ref, -2, axis=0)
    # 稀疏灰点使简单差分超过判空阈值，但没有成笔。
    scan[400:729:8, 210:1090:8] = 219
    return ref, scan


def run_sheet(reply, *, evidence=None, questions=None, scan=None):
    ref, noisy = sheet()
    template = dict(encode(ref), pdf_mm=PAPER, paper_reference='physical_blank_v093')
    page = encode(noisy if scan is None else scan)
    config = dict(model='mock', _grading_mode='fast', _disable_auto_review=True)
    mock = patch('core.engine.call_model', side_effect=reply if callable(reply) else
                 lambda *_: (json.dumps({'items': [reply]}), {'finish_reason': 'stop'}))
    local = (patch('core.ink.analyze_ink', return_value={'w-1': evidence})
             if evidence is not None else nullcontext())
    with mock as api, local:
        run = grade_with_review(config, questions or [Q], [template], dict(mapping=[1], pages=[page]),
                                PAPER, lambda _: None, prepared={1: (page, dict(REG))}, only_ids={'w-1'})
        assert api.call_count == 1
        return run['results'][0]


def split_read(text='blue sky', q=Q):
    row = dict(id='w-1', transcription=text, literal_chars=list(text), uncertain=False, is_blank=False,
               source_answer_bbox=[.2, .25, .8, .75], read_box=[.3, .295, .6, .335],
               ink_bbox=[.36, .305, .54, .325], ink_state='ink', ink_core_fraction=.99,
               crop_ink_checked=True, geometry_review=False)
    return dict(row, **spelling_verdict(q, row, spelling_spec(q), True))


class SplitWordCredit(unittest.TestCase):
    def test_严格拼写初判直接遵守本题半对禁令(self):
        ref, _ = sheet()
        scan = ref.copy()
        cv2.putText(scan, 'pla net', (444,572), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (0,0,0), 2)
        template = dict(encode(ref), pdf_mm=PAPER, paper_reference='physical_blank_v093')
        page = encode(scan)
        vote = dict(EMPTY, transcription='pla net', literal_chars=list('pla net'),
                    is_blank=False, answer_bbox=[.2,.25,.7,.75])
        for rule, blocked in (('', False), ('按拼写判分。', False), ('核对是否符合首字母要求。', False),
                              ('断词给半对。', False), ('禁止给半对。', True),
                              ('只判对错。', True), ('No partial credit.', True)):
            q = dict(Q, type='英语单词拼写', rubric=rule)
            config = dict(model='mock', _grading_mode='fast')
            response = json.dumps({'items':[vote]}), {'finish_reason':'stop'}
            with self.subTest(rule=rule), patch('core.engine.call_model', return_value=response) as api:
                run = grade_with_review(config, [q], [template], dict(mapping=[1], pages=[page]),
                                        PAPER, lambda _: None, prepared={1:(page, dict(REG))})
                api.assert_called_once()
                for row in (run['original_results'][0], run['results'][0]):
                    self.assertTrue(row['spelling_checked'])
                    self.assertEqual(row['verdict'], 'needs_review' if blocked else 'partial')
                    self.assertEqual(row.get('score_ratio'), None if blocked else .5)
                    self.assertEqual(review_issue(row), blocked)
                    if blocked:
                        self.assertTrue(row['partial_score_hold'])
                        self.assertIn('半对', row['reason'])
                self.assertEqual(run['auto_review_summary']['remaining'], int(blocked))

    def test_禁令只影响单词内部断开不影响完整词或印刷首字母(self):
        q = dict(Q, type='英语单词拼写', rubric='禁止给半对。')
        self.assertEqual(split_read('planet', q)['verdict'], 'correct')
        self.assertEqual(split_read('planat', q)['verdict'], 'incorrect')
        printed = dict(q, type='首字母填空', prompt='A p____ in space.', rubric='只写后半词。禁止给半对。')
        self.assertEqual(split_read('p lanet', printed)['verdict'], 'correct')
        for rule in ('不允许给半对。', '不要给半对。', 'No half credit.', '断词给半对的规则已取消。'):
            with self.subTest(rule=rule):
                self.assertEqual(split_read('pla net', dict(q, rubric=rule))['verdict'], 'needs_review')
        for rule in ('单词不连写给半对。', '不得省略首字母，断词给半对。', '核对是否完整。断词给半对。'):
            with self.subTest(rule=rule):
                self.assertEqual(split_read('pla net', dict(q, rubric=rule))['verdict'], 'partial')

    def test_旧断词重算不恢复被禁止的半对且保留手工结果(self):
        from core.regrade import replay_spelling
        q = dict(Q, type='英语单词拼写', rubric='禁止给半对。')
        saved = dict(split_read('pla net'), page=1, answer_bbox=Q['write_box'], mark_box=Q['write_box'])
        self.assertEqual(saved['verdict'], 'partial')
        for manual in (False, True):
            current = dict(saved, teacher_verdict=manual, reviewed=manual)
            if not manual:
                current.update(verdict='needs_review')
                current.pop('score_ratio')
            run = dict(coordinate_space='template', results=[current], original_results=[saved])
            before = deepcopy(run)
            self.assertEqual(replay_spelling(run, [q], {q['id']}, PAPER), set())
            self.assertEqual(run, before)
        pending = dict(saved, verdict='needs_review')
        pending.pop('score_ratio')
        run = dict(coordinate_space='template', results=[pending], original_results=[saved])
        self.assertEqual(replay_spelling(run, [Q], {Q['id']}, PAPER), {Q['id']})
        self.assertEqual(run['results'][0]['verdict'], 'partial')

    def test_断词半对禁令和撤销同样约束旧双票与重算(self):
        from core.auto_review import merge_auto_review
        from core.dual_review import compact, reconcile_tie
        from core.regrade import replay_spelling

        saved = dict(split_read('pla net'), page=1, answer_bbox=Q['write_box'], mark_box=Q['write_box'])
        self.assertEqual(saved['verdict'], 'partial')
        first, second = compact(saved), compact(saved)
        pending = dict(saved, verdict='needs_review')
        pending.pop('score_ratio')
        bans = ('本题不设半对', '本题不支持半对', '本题不提供半对', '本题不设置半分',
                '本题没有半对', '本题不再认可半对', '本题不设“半对”', '本题不予半对',
                '断词给半对。此规定已取消。', '断词给半对的规则已撤销。',
                '断词给半对。该条款现已废止。', '不再执行断词给半对的规则。',
                '断词给半对，上述规定不再执行。', '断词给半对，此项规定自即日起作废。')
        for rule in (*bans, '不得省略首字母，断词给半对', '按拼写判分。', '未写首字母给半对。',
                     '不再使用旧教材，断词给半对。'):
            with self.subTest(rule=rule):
                blocked = rule in bans
                q = dict(Q, type='英语单词拼写', rubric=rule)
                row = split_read('pla net', q)
                self.assertEqual(row['verdict'], 'needs_review' if blocked else 'partial')
                self.assertEqual(row.get('score_ratio'), None if blocked else .5)
                for precise in (True, False):
                    merged, state = _merge(first, second, q, precise=precise)
                    self.assertEqual(state, 'uncertain' if blocked else 'agreed')
                    self.assertEqual(merged['verdict'], row['verdict'])
                    self.assertEqual(merged.get('score_ratio'), row.get('score_ratio'))
                self.assertEqual(reconcile_tie(pending, first, None, second, q)[1],
                                 'uncertain' if blocked else 'resolved')
                self.assertEqual(merge_auto_review([pending], [second], [q], {q['id']:'line'})[1], int(not blocked))
                run = dict(coordinate_space='template', results=[deepcopy(pending)], original_results=[saved])
                self.assertEqual(replay_spelling(run, [q], {q['id']}, PAPER), set() if blocked else {q['id']})
                self.assertEqual(run['results'][0]['verdict'], row['verdict'])


class BlankCardLine(unittest.TestCase):
    def test_shifted_rule_and_specks_need_both_sources(self):
        row = run_sheet(EMPTY)
        self.assertTrue(row.get('local_blank_confirmed'))
        self.assertTrue(row['is_blank'])
        self.assertEqual(row['verdict'], 'incorrect')
        self.assertFalse(review_issue(row))
        self.assertEqual(row['print_number_bbox'], Q['number_bbox'])
        self.assertIsNone(row['ink_bbox'])
        for change in (dict(uncertain=True), dict(is_blank=False),
                       dict(note='疑似擦除，无法辨别'), dict(possible_reading='bus'),
                       dict(literal_chars=['?']), dict(revision='in_place'),
                       dict(uncertain=True, local_blank_confirmed=True)):
            with self.subTest(change=change):
                r = run_sheet(dict(EMPTY, **change))
                self.assertTrue(review_issue(r))
                self.assertFalse(r.get('local_blank_confirmed'))

    def test_real_ink_on_or_beside_slot_vetoes_blank(self):
        ref, scan = sheet()
        for x, y, color in ((500, 548, 230), (360, 553, 40), (890, 552, 224), (492, 596, 30)):
            with self.subTest(x=x, y=y):
                noisy = scan.copy()
                cv2.line(noisy, (x, y), (x+9, y+11), (color,)*3, 1)
                self.assertFalse(card.confirmed_empty(Q, EMPTY, WEAK, Q['write_box'], noisy, ref, REG))
                self.assertTrue(review_issue(run_sheet(EMPTY, scan=noisy, evidence=WEAK)))

    def test_sparse_faint_stroke_can_hide_below_the_no_ink_threshold(self):
        clean, _ = sheet()
        self.assertTrue(run_sheet(EMPTY, scan=clean)['is_blank'])
        self.assertTrue(review_issue(run_sheet(dict(EMPTY, uncertain=True), scan=clean)))
        for x in (500, 890):
            scan = clean.copy()
            cv2.line(scan, (x, 548), (x+9, 559), (230,)*3, 1)
            row = run_sheet(EMPTY, scan=scan)
            self.assertEqual(row['ink_state'], 'no_ink')
            self.assertTrue(review_issue(row))
            self.assertFalse(row.get('local_blank_confirmed'))

    def test_conflicts_partial_crop_and_missing_scan_stay_pending(self):
        ref, scan = sheet()
        for change in (dict(ink_review_reason='ownership'), dict(ink_review_reason='minor_overlap'),
                       dict(ink_review_reason='scan_quality'), dict(ink_state='unavailable'),
                       dict(ink_recovered=True, ink_bbox=[.21, .31, .22, .312])):
            with self.subTest(change=change):
                self.assertTrue(review_issue(run_sheet(EMPTY, evidence=dict(WEAK, **change))))
        self.assertFalse(card.confirmed_empty(Q, EMPTY, WEAK, [.3, .30, .36, .33], scan, ref, REG))
        reg = dict(REG, matrix=[[1, 0, -850], [0, 1, 0]], scan_size=[1300, 1800])
        self.assertFalse(card.confirmed_empty(Q, EMPTY, WEAK, Q['write_box'], scan, ref, reg))
        self.assertFalse(card.confirmed_empty(Q, EMPTY, WEAK, Q['write_box'], scan, scan*0+255, REG))

    def test_dense_card_speck_cannot_replace_line_or_supply_an_ink_hint(self):
        peer = dict(Q, id='w-2', label='2', write_box=[.3, .338, .66, .368])
        tiny = dict(ink_state='ink', ink_bbox=[.425, .304, .429, .307], ink_core_fraction=1.,
                    _owned_pixels=((np.array([556]), np.array([550])),))

        def blank(config, prompt, images):
            self.assertEqual(len(images), 1)
            self.assertNotIn('ink_hint_in_crop', prompt)
            self.assertNotIn('已去掉印刷符号', images[0]['tag'])
            return json.dumps({'items': [EMPTY]}), {}

        row = run_sheet(blank, questions=[Q, peer], evidence=tiny)
        self.assertGreaterEqual(fraction(Q['write_box'], row['read_box']), .99)
        self.assertTrue(row.get('local_blank_confirmed'))
        self.assertTrue(review_issue(run_sheet(dict(EMPTY, transcription='?', literal_chars=['?'],
                                                   uncertain=True), questions=[Q, peer], evidence=tiny)))
        outside = dict(tiny, ink_recovered=True, ink_core_fraction=0,
                       ink_bbox=[.22, .308, .25, .327])
        outside_row = run_sheet(blank, questions=[Q, peer], evidence=outside)
        self.assertGreaterEqual(fraction(Q['write_box'], outside_row['read_box']), .99)
        self.assertTrue(review_issue(outside_row))

    def test_failed_request_and_missing_second_never_become_blank(self):
        def failed(*_):
            raise TimeoutError

        for api in (failed, lambda *_: ('{"items":[]}', {})):
            r = run_sheet(api)
            self.assertTrue(review_issue(r))
            self.assertTrue(r['model_request_failed'])
            self.assertFalse(r.get('local_blank_confirmed'))
        first = run_sheet(EMPTY)
        for second, state in ((None, 'missing'), (dict(first, model_request_failed=True), 'agreed'),
                              (dict(first, is_blank=False, transcription='hello'), 'conflict')):
            row = deepcopy(first)
            item = dict(first=first, second=second, state=state)
            run = dict(grading_mode='precise', results=[row], dual_review=dict(items={'w-1': item}))
            enforce_run_review_holds(run)
            self.assertTrue(review_issue(row))
            self.assertTrue(row['incomplete_review_hold'])

    def test_only_confirmed_card_word_slots(self):
        self.assertTrue(card.eligible(Q, spelling_spec(Q), REG))
        for change in (dict(layout_source='teacher_ink_v119'), dict(confirmed=False),
                       dict(layout_confirmed=False), dict(card_number_pending=True),
                       dict(accepted_answers=['sky']), dict(needs_context=True),
                       dict(answer='blue sky'), dict(answer='明月'), dict(number_bbox=None)):
            q = dict(Q, **change)
            self.assertFalse(card.eligible(q, spelling_spec(q), REG))
        for change in (dict(accepted=False), dict(residual_px=7), dict(ink_status='unavailable')):
            self.assertFalse(card.eligible(Q, spelling_spec(Q), dict(REG, **change)))

    def test_precise_requires_two_certain_reads(self):
        ref, scan = sheet()
        template = dict(encode(ref), pdf_mm=PAPER, paper_reference='physical_blank_v093')
        page = encode(scan)
        unclear = dict(EMPTY, is_blank=False, transcription='?', literal_chars=['?'], uncertain=True)
        written = dict(EMPTY, is_blank=False, transcription='planet', literal_chars=list('planet'))
        for a, b, state in ((EMPTY, EMPTY, 'agreed'), (EMPTY, None, 'missing'),
                            (EMPTY, unclear, 'uncertain'), (unclear, EMPTY, 'uncertain'),
                            (EMPTY, written, 'conflict')):
            with self.subTest(first=a, second=b):
                def reply(config, prompt, images):
                    reading = a if config['model'] == 'initial' else b
                    if reading is None:
                        raise TimeoutError
                    return json.dumps({'items': [reading]}), {}

                cfg = dict(model='initial', _grading_mode='precise', _disable_auto_review=True)
                with patch('core.engine.call_model', side_effect=reply) as api:
                    run = grade_with_review(cfg, [Q], [template], dict(mapping=[1], pages=[page]),
                                            PAPER, lambda _: None, prepared={1: (page, dict(REG))},
                                            reviewer={'model': 'second'}, scope='all')
                self.assertEqual(api.call_count, 2)
                self.assertEqual(run['dual_review']['items']['w-1']['state'], state)
                self.assertEqual(review_issue(run['results'][0]), state != 'agreed')


class CardSplitSpelling(unittest.TestCase):
    def test_clear_wrong_word_with_two_fragments(self):
        scan, _ = sheet()
        cv2.putText(scan, 'blue sky', (420, 576), cv2.FONT_HERSHEY_SIMPLEX, 1.15, (20,)*3, 2)
        reading = dict(id='w-1', transcription='blue sky', literal_chars=list('blue sky'),
                       uncertain=False, is_blank=False, answer_bbox=[.183, .237, .384, .474])
        row = run_sheet(reading, scan=scan)
        self.assertEqual(row['verdict'], 'incorrect')
        self.assertEqual(row['transcription'], reading['transcription'])
        self.assertEqual(row['answer_bbox'], row['ink_bbox'])
        self.assertFalse(review_issue(row))
        self.assertEqual(row.get('card_spelling_evidence'), 'split')
        merged, state = _merge(row, deepcopy(row), Q, precise=True)
        self.assertEqual((state, merged['verdict'], review_issue(merged)), ('resolved', 'incorrect', False))
        other = dict(row, transcription='blue sea', literal_chars=list('blue sea'))
        self.assertTrue(review_issue(_merge(row, other, Q, precise=True)[0]))
        self.assertTrue(review_issue(run_sheet(dict(reading, uncertain=True), scan=scan)))
        self.assertTrue(review_issue(run_sheet(dict(reading, answer_bbox=[.6, .3, .8, .5]), scan=scan)))

    def test_either_fragment_or_compact_answer_may_be_valid(self):
        for text in ('planet sky', 'blue planet', 'pla net', 'pl anet', 'plant sky', 'pl aned',
                     'blue sky town', 'blu? sky', 'blue skyplanet', 'pl blue'):
            with self.subTest(text=text):
                self.assertFalse(card.clearly_wrong(Q, split_read(text), spelling_spec(Q)))
        self.assertEqual(split_read('pla net')['verdict'], 'partial')
        alt = dict(Q, answer='planet / sky')
        self.assertFalse(card.clearly_wrong(alt, split_read(q=alt), spelling_spec(alt)))

    def test_revision_ambiguity_and_teacher_decisions_are_not_replaced(self):
        row = split_read()
        self.assertTrue(card.clearly_wrong(Q, row, spelling_spec(Q)))
        for change in (dict(teacher_verdict=True), dict(reviewed=True), dict(manual_mark=True),
                       dict(teacher_position=True), dict(teacher_transcription=True),
                       dict(uncertain=True), dict(note='可能有多个答案'), dict(ink_core_fraction=.7),
                       dict(ink_review_reason='ownership'), dict(ink_recovered=True), dict(crop_suspect=True),
                       dict(literal_chars=list('blue fly')), dict(possible_reading='planet'),
                       dict(revision_state='inserted'), dict(revision_state='replaced'),
                       dict(revision_state='in_place'), dict(final_answer_bbox=Q['write_box']),
                       dict(ink_bbox=[.24, .305, .4, .325]), dict(source_answer_bbox=None),
                       dict(model_request_failed=True), dict(incomplete_review_hold=True)):
            with self.subTest(change=change):
                self.assertFalse(card.clearly_wrong(Q, dict(row, **change), spelling_spec(Q)))
        teacher = dict(row, verdict='correct', teacher_verdict=True, reviewed=True)
        self.assertFalse(merge_rechecked_answer(teacher, run_sheet(EMPTY), allow_plain=True))
        self.assertEqual(teacher['verdict'], 'correct')
