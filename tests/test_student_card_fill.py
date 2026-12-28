"""匿名整叠卡，图像全部现场绘制，整页和局部识别均使用离线替身。"""
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from core.geometry import encode
from core.student_card_layout import _printed_rows, build_student_card_layout


def sheet(*, missed=(1, 2, 5), no_line=(), no_digit=(), heavy=(), offset=0, pitch=47):
    gray = np.full((1178, 850), 255, np.uint8)
    words = []

    def word(text, x, y, u, v):
        words.append(dict(text=text, score=.99, box=[x/850, y/1178, u/850, v/1178]))

    for heading, y in (('一、填空', 180), ('二、任务一', 475), ('任务二', 620),
                       ('三、任务一', 858), ('任务二', 950)):
        word(heading, 90, y-12, 200, y)
    for y, options, count in ((520, 2, 4), (906, 4, 4), (1000, 2, 3)):
        cv2.rectangle(gray, (96, y-16), (807, y+32), 40, 1)
        for j, x in enumerate([151, 319, 484, 650][:count]):
            cv2.putText(gray, str(j+1), (x-21, y+11), 0, .43, 45, 1)
            word(str(j+1), x-21, y+1, x-10, y+12)
            for k in range(options):
                p = x+20*k
                cv2.rectangle(gray, (p, y), (p+20, y+14), 35, 1)
                cv2.putText(gray, 'ABCD'[k], (p+6, y+10), 0, .30, 50, 1)
            p = x+20*((j+1) % options)
            cv2.rectangle(gray, (p+2, y+2), (p+18, y+12), 25, -1)
    for n in range(1, 6):
        y = 220 + (n-1)*46
        cv2.putText(gray, str(n), (130, y-2), 0, .55, 45, 1)
        word(str(n), 130, y-16, 142, y-1)
        cv2.line(gray, (148, y), (465, y), 35)
    cv2.rectangle(gray, (96, 638), (807, 788), 35)
    for n in range(1, 7):
        x, u = ((147, 442) if n < 4 else (501, 790))
        x, u = x + offset, u + offset
        y = 670 + (n-1) % 3 * pitch
        if n not in no_digit:
            cv2.putText(gray, str(n), (x-19, y-2), 0, .55, 45, 1)
            if n in missed:
                word(f'{n}.demo', x-19, y-19, x+85, y+2)
            else:
                word(str(n), x-19, y-16, x-6, y-1)
        if n not in no_line:
            cv2.line(gray, (x, y), (u, y), 35)
            cv2.putText(gray, 'flying', (x+8, y-1), 3, .7, 20, 2)
            if n in heavy:
                for dy in range(-10, 10, 3):
                    cv2.line(gray, (x+35, y+dy), (x+82, y+dy+1), 35, 2)
    return gray, words


def detect(gray, words, recognize=lambda crops: [], *, more=()):
    pages = [dict(encode(cv2.resize(image, (1443, 2000))), pdf_mm=[195, 270]) for image in (gray, *more)]
    with patch('core.ocr_setup.find_local_models', return_value=dict(det=1, cls=1, rec=1)), \
            patch('core.auto_layout.ocr_rows', return_value=words), \
            patch('core.auto_layout.recognize_number_crops', side_effect=recognize):
        return build_student_card_layout(pages, False)[1]


def glyph(gray):
    yy, xx = np.where(gray < 155)
    return cv2.resize(gray[yy.min():yy.max()+1, xx.min():xx.max()+1], (20, 30)) < 155


def recognize_digits(crops):
    # 真正比较裁到的合成字形，避免按 OCR 请求顺序硬给出预期题号。
    references = {}
    for n in '123456789':
        gray = np.full((30, 30), 255, np.uint8)
        cv2.putText(gray, n, (5, 22), 0, .55, 45, 1)
        references[n] = glyph(gray)
    result = []
    for crop in crops:
        if crop.shape[1] > crop.shape[0]*2 or crop.min() >= 155:
            result.append(('', 0.))
            continue
        target = glyph(crop[:, :, 0])
        _, n = min((np.mean(target != template), label) for label, template in references.items())
        result.append((n, .99))
    return result


class FillRowsTests(unittest.TestCase):
    def test_涂卡外框顶边断开不能抢走首题印刷号(self):
        gray, words = sheet(heavy=(1, 2, 5))
        # 模拟四选项区上边框左段断开，剩余长横线落在第一个题号上方。
        gray[893:929, :844] = gray[906:942, 6:].copy()
        gray[929:942] = 255
        gray[880:893] = 255
        cv2.line(gray, (201, 880), (801, 880), 40)
        for word in words:
            x, y, u, v = word['box']
            if 906/1178 <= y <= 920/1178:
                word['box'] = [x-6/850, y-13/1178, u-6/850, v-13/1178]
        questions = detect(gray, words, recognize_digits)
        self.assertEqual(len(questions), 22)
        self.assertFalse(any(q.get('card_number_pending') for q in questions))
        first = [q for q in questions if q['label'] == '1']
        self.assertEqual([q['group'] for q in first], ['一', '二·任务一', '二·任务二', '三·任务一', '三·任务二'])
        self.assertEqual([len(q.get('omr_boxes', [])) for q in first], [0, 2, 0, 4, 2])
        self.assertEqual([q['label'] for q in questions if q['group'] == '二·任务二'], list('123456'))

    def test_只按纸面位置排除同一个印刷号(self):
        # 同一行有两处实印的 1，保留独立的第二处，交给已有重号检查。
        gray = np.full((1200, 850), 255, np.uint8)
        first = [.147, .758, .158, .768]
        second = [.501, .758, .512, .768]
        words = [dict(text='1', score=.99, box=box) for box in (first, second)]
        bubbles = [dict(write_box=[.17, .758, .209, .77],
                        omr_boxes=[[.17, .758, .189, .77], [.189, .758, .209, .77]])]
        candidates = [dict(type='填空题', write_box=[x, .744, x+.23, .774]) for x in (.225, .524)]
        with patch('core.ocr_setup.find_local_models', return_value=dict(det=1, cls=1, rec=1)), \
                patch('core.auto_layout.ocr_rows', return_value=words), \
                patch('core.student_card_layout.detect_card_questions', return_value=candidates):
            written = _printed_rows(gray, bubbles)
        self.assertEqual(bubbles[0]['number_bbox'], first)
        self.assertEqual([q['number_bbox'] for q in written], [second])

    def test_下行独立数字不能绑定到上方横线(self):
        gray = np.full((1200, 850), 255, np.uint8)
        words = [dict(text='1', score=.99, box=[.147, .758, .158, .768])]
        candidate = dict(type='填空题', write_box=[.238, .722, .950, .754])
        with patch('core.ocr_setup.find_local_models', return_value=dict(det=1, cls=1, rec=1)), \
                patch('core.auto_layout.ocr_rows', return_value=words), \
                patch('core.student_card_layout.detect_card_questions', return_value=[candidate]):
            self.assertEqual(_printed_rows(gray, []), [])

    def test_多份倾斜卡与不同笔迹共同定位(self):
        gray, words = sheet(heavy=(1, 2, 5))
        copies = []
        for angle in (-.25, .32):
            sample = gray.copy()
            cv2.putText(sample, 'birds', (270, 670), 3, .7, 40, 2)
            matrix = cv2.getRotationMatrix2D((425, 589), angle, 1)
            copies.append(cv2.warpAffine(sample, matrix, (850, 1178), borderValue=255))
        for more in ([], [gray, copies[1]]):
            questions = detect(copies[0], words, recognize_digits, more=more)
            self.assertEqual(len(questions), 22)
            self.assertEqual([q['label'] for q in questions if q['group'] == '二·任务二'], list('123456'))

    def test_整页连读和连通域过高分别恢复五组二十二题(self):
        for case in ({}, dict(missed=(), heavy=(1, 2, 5)),
                     dict(heavy=(1, 2, 5), offset=-11, pitch=41), dict(missed=())):
            with self.subTest(case=case):
                gray, words = sheet(**case)
                questions = detect(gray, words, recognize_digits)
                expected = [(label, str(n), count) for label, size, count in (
                    ('一', 5, 0), ('二·任务一', 4, 2), ('二·任务二', 6, 0),
                    ('三·任务一', 4, 4), ('三·任务二', 3, 2)) for n in range(1, size+1)]
                self.assertEqual([(q['group'], q['label'], len(q.get('omr_boxes', [])))
                                  for q in questions], expected)
                self.assertEqual(len({q['id'] for q in questions}), 22)
                for q in questions:
                    self.assertFalse(q.get('card_number_pending') or q['confirmed'] or q['answer'])
                    self.assertEqual(q['card_number_source'], 'printed')
                    self.assertNotIn('demo', str(q))
                    if q['group'] != '二·任务二':
                        continue
                    n = int(q['label'])
                    x, y, u, v = q['write_box']
                    left, right = (147, 442) if n < 4 else (501, 790)
                    self.assertAlmostEqual(x*850, left + case.get('offset', 0), delta=4)
                    self.assertAlmostEqual(u*850, right + case.get('offset', 0), delta=4)
                    line = 670 + (n-1) % 3 * case.get('pitch', 47)
                    self.assertTrue(y*1178 < line-14 < line < v*1178 < line+13)
                    self.assertLess(q['number_bbox'][2], x)

    def test_局部读不清仍有框但不按位置补号(self):
        for rec in (lambda crops: [], lambda crops: [('9', .87)]*len(crops)):
            questions = detect(*sheet(), rec)
            group = [q for q in questions if q['group'] == '二·任务二']
            self.assertEqual(len(group), 6)
            pending = [q for q in group if q['card_number_source'] == 'pending']
            self.assertEqual(len(pending), 3)
            self.assertTrue(all(q['card_number_pending'] and not q['label'].isdigit() for q in pending))
            self.assertCountEqual([q['label'] for q in group if q['label'].isdigit()], ['3', '4', '6'])
            self.assertEqual([q['card_number_source'] for q in group],
                             ['pending', 'pending', 'printed', 'printed', 'pending', 'printed'])

    def test_只有数字或只有横线不能补题(self):
        questions = detect(*sheet(no_line=(1,), no_digit=(5,)), recognize_digits)
        group = [q['label'] for q in questions if q['group'] == '二·任务二']
        self.assertEqual(group, ['2', '3', '4', '6'])

    def test_同列冲突读数和重复号不能用于自动匹配(self):
        def wrong(crops):
            return [('3', .99) if n == '2' else (n, score) for n, score in recognize_digits(crops)]
        questions = detect(*sheet(), wrong)
        duplicates = [q for q in questions if q['group'] == '二·任务二' and q['label'] == '3']
        self.assertEqual(len(duplicates), 2)
        self.assertTrue(all(q['card_number_pending'] for q in duplicates))

    def test_不跨任务或外框借用下一行(self):
        gray, words = sheet()
        for y in (815, 846):
            cv2.line(gray, (147, y), (442, y), 35)
            cv2.putText(gray, '7', (128, y-2), 0, .55, 45, 1)
        words.append(dict(text='任务三', score=.99, box=[.11, .698, .18, .710]))
        questions = detect(gray, words, recognize_digits)
        self.assertEqual(len(questions), 22)
        self.assertFalse(any(q['label'] == '7' or q.get('group') == '二·任务三' for q in questions))

    def test_同列倒序和相邻任务证据不足都不可补号(self):
        def wrong(crops):
            return [('8', .99) if n == '1' else (n, score) for n, score in recognize_digits(crops)]
        questions = detect(*sheet(), wrong)
        eight, = [q for q in questions if q['label'] == '8']
        self.assertTrue(eight['card_number_pending'])
        gray, words = sheet()
        words.append(dict(text='任务三', score=.99, box=[.1, .584, .18, .593]))
        questions = detect(gray, words, recognize_digits)
        self.assertFalse(any(q['group'] == '二·任务二' and q['label'] == '1' for q in questions))

    def test_同宽矩形表格边线不是下划线(self):
        gray, words = sheet(no_line=(2,))
        cv2.rectangle(gray, (147, 693), (442, 717), 35)
        questions = detect(gray, words, recognize_digits)
        self.assertFalse(any(q['group'] == '二·任务二' and q['label'] == '2' for q in questions))
