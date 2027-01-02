"""应用题批注的匿名纸面、复核与实际 PDF 绘制回归。"""
from copy import deepcopy
from unittest import TestCase

import fitz
import numpy as np

from core.engine import overlay_pdf
from core.geometry import encode
from core.layout import place_mark
from core.marks import output_rows, review_symbol
from core.review_position import restore_reliable_positions


PAPER = [210, 297]


class MathProblemMarks(TestCase):
    def setUp(self):
        self.area = [.08, .20, .58, .41]
        self.ink = [.21, .28, .42, .38]
        self.q = dict(id='q', label='1', page=1, layout_source='math_problem',
                      write_box=self.area, bbox=self.area, number_bbox=[.09, .20, .12, .23])
        self.r = dict(id='q', page=1, verdict='correct', transcription='26+18\n=44',
                      answer_bbox=self.ink, uncertain=False, is_blank=False)
        self.image = np.full((1000, 1000, 3), 255, np.uint8)
        self.image[200:250, 90:550] = 0
        self.image[280:305, 210:420] = 0
        self.image[350:380, 210:330] = 0
        self.image[410:445, 80:580] = 0
        self.image[200:400, 580:720] = 0

    def draw(self, row, opts=None):
        output = output_rows([row], dict(questions=[self.q]), opts, PAPER)
        symbol = review_symbol(row, self.q, opts, PAPER)
        self.assertEqual(len(output), 1)
        self.assertEqual(output[0]['_display_box'], symbol['box'])
        with fitz.open(stream=overlay_pdf(output, [1], *PAPER, marks=opts), filetype='pdf') as pdf:
            pg = pdf[0]
            pix = pg.get_pixmap(matrix=fitz.Matrix(1000/pg.rect.width, 1000/pg.rect.height),
                                colorspace=fitz.csGRAY)
            red = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width) < 210
        yy, xx = np.nonzero(red)
        self.assertGreater(len(xx), 10)
        self.assertTrue(80 < xx.min() < xx.max() < 580 and 250 < yy.min() < yy.max() < 410)
        self.assertFalse(np.any(self.image[yy, xx, 0] < 195))

    def test_teacher_decision_avoids_work_and_preserves_drag(self):
        from core.regrade import reshape_mark_for_verdict
        run = dict(review_pages={'1': encode(self.image, '作答')})
        for old in ('needs_review', 'incorrect'):
            row = dict(self.r, teacher_verdict=True, mark_box=self.ink)
            reshape_mark_for_verdict(row, old, self.q, PAPER, run=run)
            self.draw(row)
            row['verdict'] = 'incorrect'
            reshape_mark_for_verdict(row, 'correct', self.q, PAPER, run=run)
            self.assertLess(row['mark_box'][0], self.ink[0])
            self.assertGreater(row['mark_box'][2], self.ink[2])
            row.update(verdict='correct', teacher_position=True, mark_box=self.ink)
            reshape_mark_for_verdict(row, 'incorrect', self.q, PAPER, run=run)
            self.assertEqual(self.ink, row['mark_box'])

    def test_one_large_tick_beside_actual_work_and_no_print_overlap(self):
        for verdict in ('correct', 'partial'):
            row = place_mark(dict(self.r, verdict=verdict), self.q, PAPER, page_image=self.image)
            self.assertGreater(row['check_mm'], 10)
            self.assertGreater(row['mark_box'][0], self.ink[2])
            self.assertEqual(row['verdict'], verdict)
            self.draw(row)
            self.draw(row, {'tick': '长尾勾'})

    def test_blocked_right_edge_reads_physical_pixels_and_uses_left(self):
        self.image[250:410, 420:580] = 0
        row = place_mark(dict(self.r, ink_bbox=[.70, .40, .90, .80]), self.q, PAPER,
                         page_image=encode(self.image))
        self.assertLess(row['mark_box'][2], self.ink[0])
        self.draw(row)

    def test_wide_multicolumn_envelope_only_uses_verified_white_gap(self):
        self.image[265:402, 90:255] = 0
        self.image[265:402, 405:575] = 0
        row = place_mark(dict(self.r, answer_bbox=[.09, .265, .575, .402]), self.q, PAPER,
                         page_image=self.image)
        self.draw(row)

    def test_tight_page_edge_and_full_ink_keep_tick_in_this_question(self):
        area = [.86, .86, .998, .999]
        q = dict(self.q, write_box=area, number_bbox=[.87, .86, .9, .89])
        row = place_mark(dict(self.r, answer_bbox=[.87, .90, .997, .998]),
                         q, [195, 270], page_image=np.zeros_like(self.image))
        x, y, u, v = row['mark_box']
        self.assertTrue(.86 < x < u < .998 and .89 < y < v < .999)
        self.assertLessEqual(row['check_mm'], 6)

    def test_last_step_requires_reason_and_matching_separate_lines(self):
        wrong = dict(self.r, verdict='incorrect', transcription='26+18\n=45',
                     reason='列式正确，最后一步计算错误。')
        row = place_mark(dict(wrong), self.q, PAPER, page_image=self.image)
        self.assertGreater(row['mark_box'][1], .305)
        self.assertLess(row['mark_box'][1], .35)
        self.assertGreater(row['mark_box'][3], .38)
        self.draw(row)
        for delta in (dict(reason='与参考答案不同'), dict(reason='不属最后一步计算错误。'),
                      dict(reason='列式错误，最后一步计算错误。'),
                      dict(transcription='26+18=45'), dict(transcription='26+18\n=40+4\n=45'),
                      dict(teacher_verdict=True), dict(revision_state='inserted')):
            whole = place_mark(dict(wrong, **delta), self.q, PAPER, page_image=self.image)
            self.assertLess(whole['mark_box'][1], .28)
            self.assertLess(whole['mark_box'][0], .20)
            self.assertGreater(whole['mark_box'][3], .38)
            self.assertLess(whole['mark_box'][3], .41)
        self.image[300:360, 210:260] = 0
        self.assertLess(place_mark(wrong, self.q, PAPER, page_image=self.image)['mark_box'][1], .28)

    def test_geometry_without_image_does_not_guess_last_step(self):
        check = place_mark(dict(self.r), self.q, PAPER)
        self.assertGreater(check['mark_box'][0], self.ink[2])
        wrong = place_mark(dict(self.r, verdict='incorrect', reason='末步错误'), self.q, PAPER)
        self.assertLess(wrong['mark_box'][1], .28)

    def test_reported_last_value_must_agree_and_follow_visible_strokes(self):
        # 末行实际到 .380，识别框切在字符内部。只修批注，不延长识别框或重判。
        wrong = dict(self.r, verdict='incorrect', transcription='26+18\n=45(本)',
                     last_line='＝45（本）', reason='列式26+18正确，但学生应得44，学生末步算成45，最终结果错误。',
                     answer_bbox=[.21, .28, .42, .371])
        original = deepcopy(wrong)
        row = place_mark(dict(wrong), self.q, PAPER, page_image=self.image)
        self.assertGreater(row['mark_box'][1], .305)
        self.assertGreater(row['mark_box'][3], .380)
        self.assertEqual({k: row[k] for k in original}, original)
        self.draw(row)
        for delta in (dict(last_line=None), dict(last_line='=44(本)'),
                      dict(reason=wrong['reason'].replace('算成45', '算成44')),
                      dict(reason=wrong['reason'].replace('算成45', '算成450')),
                      dict(reason=wrong['reason'].replace('结果错误', '结果正确')),
                      dict(reason='列式正确，疑似最后一步计算错误。'),
                      dict(reason='列式错误，学生末步算成45，最终结果错误。')):
            whole = place_mark(dict(wrong, **delta), self.q, PAPER, page_image=self.image)
            self.assertLess(whole['mark_box'][1], .28)
        for key in ('manual_mark', 'teacher_position'):
            manual = dict(wrong, mark_box=[.11, .25, .19, .29], **{key: True})
            self.assertEqual(place_mark(deepcopy(manual), self.q, PAPER, page_image=self.image), manual)

    def test_no_crop_if_ellipse_catches_other_text_or_stroke_runs_off_edge(self):
        wrong = dict(self.r, verdict='incorrect', transcription='26+18\n=45', reason='末步错误')
        for start, end, x, u in ((358, 366, 201, 206),  # 旁边有字
                                 (380, 414, 215, 300),  # 续笔越过本题
                                 (380, 385, 370, 395)):  # 另一个字刚好在下一像素行
            image = self.image.copy()
            image[start:end, x:u] = 0
            whole = place_mark(dict(wrong), self.q, PAPER, page_image=image)
            self.assertLess(whole['mark_box'][1], .28)
            self.assertLess(whole['mark_box'][3], self.area[3])

    def test_narrow_box_preserves_left_stroke_and_checks_penultimate_expression(self):
        self.image[318:337, 205:380] = 0
        wrong = dict(self.r, verdict='incorrect', transcription='(36+12)÷6\n=48÷6\n=9(份)',
                     reason='前两步列式正确，但末步48÷6计算错误；故判错。', last_line='=9(份)',
                     answer_bbox=[.224, .285, .411, .372])
        before = deepcopy(wrong)
        row = place_mark(dict(wrong), self.q, PAPER, page_image=self.image)
        self.assertLess(row['mark_box'][0], .21)
        self.assertGreater(row['mark_box'][1], .337)
        self.assertGreater(row['mark_box'][3], .38)
        self.assertEqual({k: row[k] for k in before}, before)
        self.draw(row)
        for delta in (dict(reason='结果错误'), dict(reason='前两步列式正确，但末步48÷8计算错误。'),
                      dict(last_line='=8(份)'), dict(math_read_conflict='末行读数不一致'),
                      dict(last_line=None), dict(teacher_verdict=True)):
            with self.subTest(delta=delta):
                whole = place_mark(dict(wrong, **delta), self.q, PAPER, page_image=self.image)
                self.assertLess(whole['mark_box'][0], .205)
                self.assertLess(whole['mark_box'][1], .28)
                self.assertGreater(whole['mark_box'][2], .42)
                self.assertGreater(whole['mark_box'][3], .38)
                self.draw(whole)

    def test_reported_value_with_units_before_and_after_independent_check(self):
        reason = '列式方向正确，但末行写为45(本)，26+18应为44(本)，结果错误且没有步骤分。'
        wrong = dict(self.r, verdict='incorrect', transcription='26+18\n=45(本)', reason=reason)
        for verified in (False, True):
            row = place_mark(dict(wrong, math_read_verified=verified), self.q, PAPER, page_image=self.image)
            self.assertGreater(row['mark_box'][1], .305)
            self.draw(row)
        for stated in ('45(册)', '4(本)', '450(本)'):
            row = place_mark(dict(wrong, reason=reason.replace('45(本)', stated), math_read_verified=True),
                             self.q, PAPER, page_image=self.image)
            self.assertLess(row['mark_box'][1], .28)
        mismatched = dict(wrong, reason=reason.replace('26+18', '126+18'))
        self.assertLess(place_mark(mismatched, self.q, PAPER, page_image=self.image)['mark_box'][1], .28)

    def test_bare_unit_and_upward_offset_follow_only_the_connected_last_line(self):
        # 下沿落在末行上半部，尚有约 6 mm 连续笔画；首批时独读标志可能稍后才写入。
        self.image[317:338, 213:365] = 0
        reason = '列式正确，但末行算得13米，正确结果应为12米，按规则结果错误判错。'
        wrong = dict(self.r, verdict='incorrect', transcription='(20+16)÷3\n=36÷3\n=13（米）',
                     reason=reason, answer_bbox=[.21, .26, .42, .36])
        for extra in ({}, dict(math_read_verified=True), dict(last_line='=13米'),
                      dict(transcription='(20+16)÷3\n=36÷3\n=13米', last_line='=13(米)')):
            before = dict(wrong, **extra)
            row = place_mark(deepcopy(before), self.q, PAPER, page_image=self.image)
            self.assertEqual({k: row[k] for k in before}, before)
            self.assertTrue(.338 < row['mark_box'][1] < .35 and .38 < row['mark_box'][3] < .41)
            self.draw(row)
        for extra in (dict(reason=reason.replace('13米', '13厘米')),
                      dict(reason=reason.replace('13米', '13.5米')),
                      dict(reason=reason.replace('12米', '13.0米')),
                      dict(reason=reason.replace('12米', '12千米')),
                      dict(reason=reason.replace('按规则', '并非')),
                      dict(reason=reason.replace('列式正确', '列式不正确')),
                      dict(math_read_conflict='独读冲突'), dict(last_line='=12米'),
                      dict(teacher_transcription=True), dict(math_read_verified=False),
                      dict(math_read_verified=False, reason=reason.replace('正确结果应为12米，', ''))):
            with self.subTest(extra=extra):
                before = dict(wrong, math_read_verified=True)
                before.update(extra)
                row = place_mark(before, self.q, PAPER, page_image=self.image)
                self.assertLess(row['mark_box'][1], .28)
                self.assertGreater(row['mark_box'][3], .38)
                self.draw(row)

    def test_shifted_box_cannot_jump_a_gap_or_borrow_the_next_question(self):
        wrong = dict(self.r, verdict='incorrect', transcription='26+18\n=45(件)',
                     reason='列式正确，末行写成45件，结果错误。', math_read_verified=True)
        for cut, end in ((.347, 380), (.36, 414), (.351, 390)):
            image = self.image.copy()
            image[350:end, 210:330] = 0
            row = place_mark(dict(wrong, answer_bbox=[.21, .26, .42, cut]),
                             self.q, PAPER, page_image=image)
            self.assertLess(row['mark_box'][1], .28)
            self.assertLess(row['mark_box'][3], .41)

    def test_antialiased_last_line_keeps_gray_edge_inside_printed_circle(self):
        import cv2
        w, h = 1470, 2079
        area = [.08, .17, .67, .49]
        q = dict(self.q, write_box=area, bbox=area, number_bbox=[.09, .18, .12, .21])
        wrong = dict(self.r, verdict='incorrect', transcription='16+20\n=37(m)', last_line='=37m',
                     reason='列式正确，但末行算得37m，正确结果应为36m，按规则结果错误判错。',
                     math_read_verified=True, answer_bbox=[211/w, 490/h, 558/w, 664/h])
        image = np.full((h, w, 3), 255, np.uint8)
        for x, y, text in ((153, 410, '1. A + B = ?'), (220, 554, '16 + 20'),
                           (220, 684, '= 37(m)'), (153, 1040, '2. 11 x 12 = ?')):
            cv2.putText(image, text, (x, y), cv2.FONT_HERSHEY_SIMPLEX, 2.3,
                        (0, 0, 0), 4, cv2.LINE_AA)
        row = place_mark(dict(wrong), q, PAPER, page_image=image)
        self.assertTrue(560 < row['mark_box'][1]*h < 624 and row['mark_box'][3]*h > 703)
        out = output_rows([row], dict(questions=[q]), {}, PAPER)
        self.assertEqual(review_symbol(row, q, {}, PAPER)['box'], out[0]['_display_box'])
        with fitz.open(stream=overlay_pdf(out, [1], *PAPER), filetype='pdf') as pdf:
            pg = pdf[0]
            pix = pg.get_pixmap(matrix=fitz.Matrix(w/pg.rect.width, h/pg.rect.height),
                                colorspace=fitz.csGRAY)
            red = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width)[:h, :w] < 210
            self.assertTrue(red.any())
            self.assertFalse(np.any(image[red] < 195))

    def test_gray_edge_cannot_bridge_gap_spread_or_supply_evidence(self):
        wrong = dict(self.r, verdict='incorrect', transcription='26+18\n=45', reason='末步错误')
        for start, end, gray, last in ((330, 331, 175, True), (330, 331, 194, True),
                                       (331, 332, 180, False), (330, 332, 180, False)):
            image = self.image[:, :, 0].copy()
            image[363:366, start:end] = gray
            row = place_mark(dict(wrong), self.q, PAPER, page_image=image)
            self.assertEqual(row['mark_box'][1] > .305, last)
            whole = place_mark(dict(wrong, reason='结果不一致'), self.q, PAPER, page_image=image)
            self.assertLess(whole['mark_box'][1], .28)

    def test_missing_box_after_revision_keeps_hold_checks_on_reopen(self):
        row = place_mark(dict(self.r, revision_state='replaced', answer_bbox=None), self.q,
                         PAPER, page_image=self.image)
        self.assertTrue(row['template_mark_fallback'])
        run = dict(coordinate_space='template', results=[row],
                   registrations={'1': dict(accepted=True, alignment_checked=True)})
        previous = row['mark_box'][:]
        restore_reliable_positions(run, [self.q], PAPER)
        self.assertEqual(previous, row['mark_box'])
        self.assertFalse(row['geometry_review'])
        self.draw(row)
        resized = deepcopy(run)
        restore_reliable_positions(resized, [self.q], [195, 270])
        self.assertNotIn('math_clearance', resized['results'][0])
        run['registrations']['1']['accepted'] = False
        restore_reliable_positions(run, [self.q], PAPER)
        self.assertTrue(row['geometry_review'])

    def test_independent_right_column_decimal_on_smaller_paper(self):
        import cv2
        paper = [195, 270]
        q = dict(self.q, write_box=[.51, .55, .97, .82], number_bbox=[.53, .56, .57, .59])
        image = np.full((1350, 975, 3), 255, np.uint8)
        for y, text in ((787, '7. Cost per item?'), (860, '(18+12)/4'), (940, '=30/4'), (1020, '=7.6')):
            cv2.putText(image, text, (545, y), cv2.FONT_HERSHEY_SIMPLEX, 1.3, (0, 0, 0), 3)
        row = dict(self.r, verdict='incorrect', transcription='(18+12)÷4\n=30÷4\n=7.6',
                   reason='列式正确，学生末行写成7.6，最终结果错误。', last_line='=7.6',
                   answer_bbox=[.55, .60, .9, .752])
        place_mark(row, q, paper, page_image=image)
        l, t, r, b = row['mark_box']
        self.assertTrue(.51 < l < r < .97 and 945 < t*1350 < 990 and 1022 < b*1350 < 1107)
        out = output_rows([row], dict(questions=[q]), {}, paper)
        self.assertEqual(review_symbol(row, q, {}, paper)['box'], out[0]['_display_box'])
        with fitz.open(stream=overlay_pdf(out, [1], *paper), filetype='pdf') as pdf:
            pg = pdf[0]
            pix = pg.get_pixmap(matrix=fitz.Matrix(975/pg.rect.width, 1350/pg.rect.height),
                                colorspace=fitz.csGRAY)
            red = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width)[:1350, :975] < 210
            self.assertTrue(red.any())
            self.assertFalse(np.any(image[red] < 195))

    def test_manual_review_and_ordinary_questions_unchanged(self):
        for key in ('manual_mark', 'teacher_position'):
            row = dict(self.r, reviewed=True, mark_box=[.32, .24, .35, .26], **{key: True})
            before = deepcopy(row)
            place_mark(row, self.q, PAPER, page_image=self.image)
            self.assertEqual(row, before)
        ordinary = dict(self.q, layout_source='manual')
        row = place_mark(dict(self.r), ordinary, PAPER, page_image=self.image)
        self.assertEqual(row, place_mark(dict(self.r), ordinary, PAPER))
        self.assertEqual(row['check_mm'], 10)
        for delta in (dict(verdict='needs_review'), dict(verdict='incorrect', is_blank=True, answer_bbox=None),
                      dict(revision_state='ambiguous'), dict(uncertain=True, crop_suspect=True)):
            expected = place_mark(dict(self.r, **delta), ordinary, PAPER)
            self.assertEqual(place_mark(dict(self.r, **delta), self.q, PAPER, page_image=self.image), expected)
