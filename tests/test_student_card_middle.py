"""横排 A/B 中间整题被重涂吞掉。只使用现场绘制的匿名像素和离线识别替身。"""
from unittest import TestCase
from unittest.mock import patch

import cv2
import numpy as np

from core.geometry import decode, encode
from core.student_card_grid import middle_pair_boxes
from core.student_card_layout import _layout, build_student_card_layout

LEFT = [.177978,.8285,.224377,.84]
RIGHT = [.566482,.8295,.612881,.8415]


def row(mark='pencil', offset=0):
    gray = np.full((2000,1427),255,np.uint8)
    cv2.rectangle(gray,(166,1632),(1350,1708),35,2)
    for j,x in enumerate((254,531+offset,808)):
        y = 1657+j
        middle = j == 1
        if middle and mark == 'missing':
            continue
        cv2.putText(gray,str(j+1),(x-34,y+18),0,.62,35,1,cv2.LINE_AA)
        if middle and mark == 'number':
            continue
        if middle and mark == 'solid':
            cv2.rectangle(gray,(x,y),(x+66,y+23),40,-1)
            continue
        for i,letter in enumerate('AB'):
            p = x+i*33
            if middle and i and mark == 'single':
                continue
            cv2.rectangle(gray,(p,y),(p+33,y+23),35,1)
            cv2.putText(gray,letter,(p+11,y+17),0,.46,40,1,cv2.LINE_AA)
        if not middle:
            cv2.rectangle(gray,(x+35,y+2),(x+64,y+21),30,-1)
        elif mark == 'pencil':
            for k in range(-3,34,3):
                cv2.line(gray,(x+33+k,y+28),(x+40+k,y-5),55,4)
        elif mark == 'block':
            cv2.rectangle(gray,(x+29,y-5),(x+72,y+28),20,-1)
    return gray


class MiddlePairs(TestCase):
    def test_validate_locally_and_follow_print_not_spacing(self):
        for mark,offset in (('pencil',7), ('block',-6), ('unfilled',0)):
            with self.subTest(mark=mark):
                cells = middle_pair_boxes(row(mark,offset), LEFT, RIGHT)
                self.assertIsNotNone(cells)
                np.testing.assert_allclose(np.array(cells)*[1427,2000,1427,2000], [
                    [531+offset,1658,564+offset,1681], [564+offset,1658,597+offset,1681]], atol=1)

    def test_no_interpolation_over_missing_cells(self):
        for mark in ('missing','number','single','solid'):
            with self.subTest(mark=mark):
                gray = row(mark)
                self.assertIsNone(middle_pair_boxes(gray,LEFT,RIGHT))
                self.assertEqual(len(_layout(gray)),2)
        gray = row()
        gray[1640:1695,245:330] = 255
        self.assertIsNone(middle_pair_boxes(gray,LEFT,RIGHT))
        self.assertIsNone(middle_pair_boxes(row(),LEFT,[.566,.71,.613,.722]))

    def test_no_sample_or_cutting_a_longer_group(self):
        gray = row('unfilled')
        cv2.rectangle(gray,(597,1658),(630,1681),35,1)
        self.assertIsNone(middle_pair_boxes(gray,LEFT,RIGHT))
        gray = np.roll(row(),-1100,axis=0)
        cv2.rectangle(gray,(412,558),(445,581),25,-1)
        left,right = [[x,y-.55,r,b-.55] for x,y,r,b in (LEFT,RIGHT)]
        self.assertIsNone(middle_pair_boxes(gray,left,right))

    def test_same_b_forty_times_cleans_template_only(self):
        gray = row()
        page = dict(encode(gray),pdf_mm=[195,270])
        original = dict(page)
        with patch('core.ocr_setup.find_local_models',return_value={}):
            templates,questions = build_student_card_layout([page]*40,False)
        self.assertEqual(page,original)
        self.assertEqual(len(questions),3)
        q = questions[1]
        self.assertTrue(q['card_number_pending'])
        self.assertFalse(q['answer'] or q['confirmed'] or q['layout_confirmed'])
        self.assertAlmostEqual(np.mean(q['number_bbox'][::2])*1427,503,delta=3)
        clean = decode(templates[0])[:,:,0]
        np.testing.assert_array_equal(clean[1650:1688,490:554],gray[1650:1688,490:554])
        for y,b,x,r in ((1663,1677,569,590),(1644,1656,556,614),(1684,1698,556,614)):
            self.assertFalse((clean[y:b,x:r] < 210).any())
        self.assertEqual(len(_layout(clean)),3)

    def test_mixed_sheet_recovers_22_with_printed_section_and_number(self):
        from test_student_card_fill import detect, recognize_digits, sheet
        gray, words = sheet()
        gray[1001:1014,320:339] = 255
        cv2.putText(gray,'A',(325,1010),0,.30,50,1)
        for u in range(-2,20,2):
            cv2.line(gray,(339+u,1017),(343+u,997),60,3)
        qs = detect(gray,words,recognize_digits)
        self.assertEqual(len(qs),22)
        last = [q for q in qs if q['group'] == '三·任务二']
        self.assertEqual([q['label'] for q in last],list('123'))
        self.assertFalse(any(q.get('card_number_pending') for q in last))
        self.assertAlmostEqual(last[1]['write_box'][0]*850,319,delta=2)
