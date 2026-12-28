"""Check the actual PDF geometry on anonymous worksheets (dimensions in mm)."""
import unittest

import cv2
import fitz
import numpy as np

from core.geometry import encode
from core.stat_sheet import MM, SAFE, ReportOptions, report_pdf


class Sheet:
    def __init__(self, paper):
        self.paper = paper
        self.pixels = np.full((paper[1]*6, paper[0]*6, 3), 255, np.uint8)
        self.items = []

    def box(self, x, y, w, h):
        width, height = self.paper
        return [x/width, y/height, (x+w)/width, (y+h)/height]

    def print_at(self, text, x, y):
        cv2.putText(self.pixels, text, (int(x*6), int(y*6)),
                    cv2.FONT_HERSHEY_SIMPLEX, .56, (40, 40, 40), 1, cv2.LINE_AA)

    def add(self, group, label, x, y, w, answer, options=''):
        n = len(self.items)+1
        q = dict(id=str(n), page=1, group=group, label=str(label), answer=answer,
                 confirmed=True, write_box=self.box(x, y, w, 6),
                 number_bbox=self.box(x-5, y, 4, 6))
        self.print_at(str(label)+'.', x-5, y+5)
        if options:
            q['omr_boxes'] = []
            for j, letter in enumerate(options):
                left = x+j*8
                q['omr_boxes'].append(self.box(left, y, 6, 6))
                cv2.rectangle(self.pixels, (left*6, y*6), ((left+6)*6, (y+6)*6), (40,)*3, 1)
                self.print_at(letter, left+2, y+4)
        else:
            cv2.line(self.pixels, (x*6, (y+6)*6), ((x+w)*6, (y+6)*6), (0,)*3, 1)
        self.items.append(dict(question=q, ordinal=n, reviewed=22, rate=n/22, pending=1))

    def render(self, **options):
        stats = dict(items=self.items, pending=len(self.items))
        return report_pdf([encode(self.pixels)], stats, self.paper, ReportOptions(summary=False, **options))


def english_card():
    sheet = Sheet((195, 270))
    sheet.print_at('English   /   Sample answer card', 12, 14)
    for title, y in [('I', 31), ('II - 1', 68), ('II - 2', 103), ('III - 1', 180), ('III - 2', 221)]:
        sheet.print_at(title, 9, y)
    for i, word in enumerate(('tomato', 'purple', 'always', 'train', 'Saturday')):
        sheet.add('I', i+1, 13+36*i, 38, 30, word)
    for i, letter in enumerate('ABBA'):
        sheet.add('II - 1', i+1, 20+45*i, 75, 14, letter, 'AB')
    for i, phrase in enumerate(('go to the park', 'a blue jacket', 'on the desk',
                                'look at the clouds', 'sunny weather', 'play basketball')):
        sheet.add('II - 2', i+1, 14+90*(i%2), 110+18*(i//2), 81, phrase)
    for i, letter in enumerate('CDAB'):
        sheet.add('III - 1', i+1, 14+45*i, 187, 30, letter, 'ABCD')
    for i, letter in enumerate('BAB'):
        sheet.add('III - 2', i+1, 22+60*i, 228, 14, letter, 'AB')
    return sheet


def exercise():
    sheet = Sheet((210, 297))
    sheet.print_at('Practice   /   Fill in the blanks', 15, 22)
    sheet.print_at('12 x 15 =', 27, 50)
    sheet.add('I', 1, 50, 45, 35, '180')
    sheet.add('I', 2, 13, 80, 88, 'Example sentence with several words.')
    sheet.add('I', 3, 109, 80, 94, '25.40')
    sheet.add('I', 4, 13, 116, 8, '1234567890')
    sheet.add('I', 5, 187, 116, 16, '3.14')
    sheet.items[-1]['rate'] = 1
    return sheet


def labels(page):
    return [(s['text'], fitz.Rect(s['bbox'])) for b in page.get_text('dict', flags=fitz.TEXTFLAGS_TEXT)['blocks']
            for line in b['lines'] for s in line['spans'] if s['color'] in (0x17458C, 0xB42323)]


class NearQuestion(unittest.TestCase):
    def check_labels(self, page, sheet):
        safe = fitz.Rect(SAFE, SAFE, page.rect.width-SAFE, page.rect.height-SAFE)
        marks = labels(page)
        for j, (text, rect) in enumerate(marks):
            self.assertTrue(safe.contains(rect), (text, rect))
            for other, area in marks[:j]:
                self.assertFalse(rect.intersects(area), (text, other))
        positions = dict(marks)
        for item in sheet.items:
            q = item['question']
            rect = fitz.Rect(q['write_box']) * fitz.Matrix(page.rect.width, page.rect.height)
            label = f"{item['rate']:.1%}*"
            actual = positions[label]
            self.assertFalse(actual.intersects(rect), label)
            if actual.x1 <= rect.x0 or actual.x0 >= rect.x1:
                self.assertLessEqual(max(rect.x0-actual.x1, actual.x0-rect.x1), 4)
                self.assertAlmostEqual(actual.y0+actual.y1, rect.y0+rect.y1, delta=1)
            else:
                self.assertLessEqual(max(rect.y0-actual.y1, actual.y0-rect.y1), 2)
                self.assertAlmostEqual(actual.x0+actual.x1, rect.x0+rect.x1, delta=1)
            if not q.get('omr_boxes'):
                answer = positions[q['answer']]
                self.assertTrue(answer.x1 > rect.x0 and answer.x0 < rect.x1)
                self.assertLessEqual(max(rect.y0-answer.y1, answer.y0-rect.y1), 2)
        return positions

    def test_card_repeated_numbers_and_omr_groups(self):
        sheet = english_card()
        data, detail = sheet.render()
        self.assertEqual((1, 44, 0), (detail['pages'], detail['inline'], detail['appendix']))
        with fitz.open(stream=data, filetype='pdf') as doc:
            page = doc[0]
            positions = self.check_labels(page, sheet)
            self.assertEqual(11, len([d for d in page.get_drawings() if d['fill'][0] < .2]))
            for item in sheet.items[:5]:
                self.assertGreater(positions[f"{item['rate']:.1%}*"].y0, 44*MM)

    def test_exercise_edges_and_long_number(self):
        sheet = exercise()
        data, detail = sheet.render()
        self.assertEqual(0, detail['appendix'])
        with fitz.open(stream=data, filetype='pdf') as doc:
            positions = self.check_labels(doc[0], sheet)
            self.assertGreater(positions['1234567890'].y0, 122*MM)

    def test_dense_ink_and_distant_prompt_do_not_attract_rates(self):
        sheet = Sheet((195, 270))
        sheet.add('I', 1, 85, 90, 25, 'answer')
        sheet.items[0]['question']['number_bbox'] = sheet.box(13, 90, 5, 6)
        sheet.pixels[480:640, 350:820] = 25
        data, detail = sheet.render()
        self.assertEqual(0, detail['appendix'])
        with fitz.open(stream=data, filetype='pdf') as doc:
            self.check_labels(doc[0], sheet)

    def test_option_counts_and_rate_do_not_cover_each_other_or_card_cells(self):
        sheet = english_card()
        for item in sheet.items:
            cells = item['question'].get('omr_boxes')
            if cells:
                item['choice_counts'] = dict(zip('ABCD'[:len(cells)], [12, 10, 0, 0]))
        data, detail = sheet.render(choices=True)
        self.assertEqual((1, 0), (detail['pages'], detail['choice_fallback']))
        with fitz.open(stream=data, filetype='pdf') as doc:
            page = doc[0]
            self.check_labels(page, sheet)
            self.assertEqual(30, sum(text.count('人') for text, _ in labels(page)))

    def test_dense_rows_use_above_or_space_next_to_answer(self):
        sheet = Sheet((195, 270))
        for i in range(3):
            sheet.add('I', i+1, 13, 241+8*i, 174, str(i+1))
        data, detail = sheet.render()
        self.assertEqual(0, detail['appendix'])
        with fitz.open(stream=data, filetype='pdf') as doc:
            positions = dict(labels(doc[0]))
            self.assertLess(positions['4.5%*'].y1, 241*MM)
            for answer, rate in [('2', '9.1%*'), ('3', '13.6%*')]:
                self.assertLess(positions[answer].x1, positions[rate].x0)
                self.assertLess(positions[rate].x0-positions[answer].x1, 6)
                self.assertAlmostEqual(positions[rate].y0+positions[rate].y1,
                                       2*(244+8*(int(answer)-1))*MM, delta=1)

    def test_unanswered_or_unknown_do_not_make_an_extra_statistics_page(self):
        sheet = english_card()
        for item in sheet.items:
            cells = item['question'].get('omr_boxes')
            if cells:
                item['choice_counts'] = {**dict(zip('ABCD'[:len(cells)], [20, 10, 6, 0])), '未答': 3, '不明': 1}
        data, detail = sheet.render(choices=True)
        self.assertEqual((1, 0, 0), (detail['pages'], detail['choice_fallback'], detail['choice_skipped']))
        with fitz.open(stream=data, filetype='pdf') as doc:
            self.assertEqual(1, len(doc))
            self.check_labels(doc[0], sheet)
            text = doc[0].get_text()
            self.assertEqual(30, sum(s.count('人') for s,_ in labels(doc[0])))
            self.assertNotRegex(text, '未答|不明|选项人数')

    def test_no_option_location_skips_only_this_question_on_original_page(self):
        from unittest.mock import patch
        sheet = Sheet((195, 270))
        sheet.add('I', 1, 18, 40, 10, 'B')
        sheet.add('I', 2, 19, 80, 14, 'A', 'AB')
        for item in sheet.items:
            item['choice_counts'] = {'A': 7, 'B': 0}
        with patch('core.auto_layout.ocr_rows', return_value=[]):
            data, detail = sheet.render(choices=True, rates=False, answers=False)
        self.assertEqual((1, 1), (detail['pages'], detail['choice_skipped']))
        with fitz.open(stream=data, filetype='pdf') as doc:
            self.assertEqual(1, len(doc))
            self.assertEqual(2, doc[0].get_text().count('人'))

    def test_choice_uses_above_when_its_left_is_occupied(self):
        sheet = Sheet((195, 270))
        sheet.add('I', 1, 30, 40, 18, 'A')
        item = sheet.items[0]
        item['question'].update(option_letters=list('AB'),option_boxes={
            'A':sheet.box(30,40,5,5),'B':sheet.box(85,40,5,5)})
        item['choice_counts'] = {'A':38,'B':2}
        data, detail = sheet.render(choices=True,rates=False,answers=False)
        self.assertEqual(0, detail['choice_skipped'])
        with fitz.open(stream=data, filetype='pdf') as doc:
            left = doc[0].search_for('38人')[0]
            right = doc[0].search_for('2人')[0]
            self.assertLess(left.y1,40*MM)
            self.assertAlmostEqual((left.x0+left.x1)/2,32.5*MM,delta=1)
            self.assertLess(right.x1,85*MM)

    def test_impossible_layout_preserves_digits_and_pending_marker_in_appendix(self):
        sheet = Sheet((195, 270))
        sheet.add('I', 1, 26, 40, 30, '42')
        sheet.items[0]['question']['write_box'] = sheet.box(1, 1, 3, 3)
        sheet.items[0]['rate'] = 1
        data, detail = sheet.render(answers=False)
        self.assertEqual(1, detail['appendix'])
        with fitz.open(stream=data, filetype='pdf') as doc:
            self.assertIn('100.0%*', doc[1].get_text())
