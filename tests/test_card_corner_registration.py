"""仅用合成印刷图样验证答题卡定位，不依赖扫描仪或真实学生卷。"""
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from core.geometry import decode, encode
from core.scan_alignment import prepare_submission, register_corner_fiducials


W, H = 850, 1178
BLOCKS = [(25, 29, 14), (785, 29, 36), (25, 1100, 58), (783, 1100, 38)]


def card(*, filled=False, other=False):
    image = np.full((H, W, 3), 255, np.uint8)
    for x, y, width in BLOCKS:
        image[y:y+14, x:x+width] = 0
    for i in range(10):
        y = 350 + 60*i
        for col in range(2):
            x = 110 + 365*col
            if other:
                cv2.putText(image, f'Q{i+1+col*10}: _______', (x, y+31), 0, .72, (0, 0, 0), 2)
                continue
            cv2.putText(image, f'{i+1+col*10}.', (x, y), 0, .58, (0, 0, 0), 2)
            for j, letter in enumerate('ABCD'):
                left = x+45+52*j
                cv2.rectangle(image, (left, y-18), (left+31, y+4), (30, 30, 30), 2)
                cv2.putText(image, letter, (left+10, y-2), 0, .55, (25, 25, 25), 1)
                if filled and j == (i+col) % 4:
                    image[y-17:y+4, left+1:left+31] = 8
    return image


class CornerRegistrationTests(unittest.TestCase):
    def test_asymmetric_card_precedes_feed_fit_and_retains_ink(self):
        template = dict(encode(card()), pdf_mm=[195, 270])
        original = card(filled=True)
        # A new, larger dark blob in one corner must not displace the real block.
        original[120:146, 65:115] = 0
        shape = (1360, 1595)
        src = np.float32([[0, 0], [W, 0], [0, H], [W, H]])
        dst = np.float32([[105, 17], [1330, 42], [57, 1528], [1292, 1580]])
        scan = cv2.warpPerspective(original, cv2.getPerspectiveTransform(src, dst), shape,
                                   borderValue=(255, 255, 255))
        page = dict(encode(scan), scan_policy='verify', scan_mm=[211, 270], scan_dpi=180)
        q = dict(id='1', page=1, write_box=[.18, .28, .42, .31], omr_boxes=[[.18, .28, .22, .31]])
        with patch('core.pdf_reference.fit_reference', side_effect=AssertionError('未优先使用四角')):
            aligned, reg = prepare_submission([template], {'mapping':[1], 'pages':[page]}, [q])[1]
        self.assertEqual(reg['mode'], 'corner_fiducials')
        self.assertTrue(reg['alignment_checked'])
        self.assertEqual(reg['source_size'], [W, H])
        self.assertEqual(reg['target_size'], list(shape))
        self.assertEqual(aligned['pdf_mm'], template['pdf_mm'])
        self.assertGreaterEqual(reg['heldout_tiles'], 4)
        self.assertLessEqual(reg['heldout_p95_px'], 1.5)
        out = decode(aligned)
        self.assertEqual(out.shape, original.shape)
        for x, y in [(170, 343), (639, 883)]:
            self.assertLess(out[y-6:y+6, x-8:x+8].mean(), 45)
        mapped = cv2.perspectiveTransform(src[None], np.asarray(reg['homography']))[0]
        self.assertLess(np.max(np.abs(mapped-dst)), 1.5)

    def test_soft_high_resolution_template_and_smaller_scan(self):
        template = cv2.GaussianBlur(cv2.resize(card(), (2*W, 2*H)), (0, 0), 1.2)
        aligned, reg = register_corner_fiducials(template, card(filled=True))
        self.assertEqual(decode(aligned).shape, template.shape)
        self.assertEqual(reg['target_size'], [W, H])
        self.assertGreaterEqual(reg['heldout_tiles'], 4)

    def test_same_blocks_on_wrong_or_empty_page_are_insufficient(self):
        a = card()
        blank = a.copy()
        blank[200:1050] = 255
        partial = a.copy()
        partial[800:1000] = 255
        for b in (card(other=True), blank, partial):
            with self.assertRaisesRegex(ValueError, '内部版面不匹配'):
                register_corner_fiducials(a, b)

    def test_corresponding_blocks_must_be_solid_and_match(self):
        a = card()
        for damage in ('hollow', 'width', 'missing', 'shift'):
            b = a.copy()
            b[1100:1114, 25:83] = 255
            if damage == 'hollow':
                cv2.rectangle(b, (25, 1100), (82, 1113), (0, 0, 0), 1)
            if damage == 'width':
                b[1100:1114, 25:39] = 0
            if damage == 'shift':
                b[980:994, 110:168] = 0
            with self.subTest(damage=damage), self.assertRaises(ValueError):
                register_corner_fiducials(a, b)

    def test_missing_corner_falls_back_to_print_registration(self):
        a = card()
        b = a.copy()
        b[29:43, 25:39] = 255
        _, reg = prepare_submission([encode(a)], {'mapping':[1], 'pages':[encode(b)]}, [])[1]
        self.assertNotEqual(reg['mode'], 'corner_fiducials')
        self.assertTrue(reg['alignment_checked'])

    def test_fallback_must_resolve_interior_mismatch(self):
        a = card()
        q = dict(id='1', page=1, write_box=[.18, .28, .42, .31], omr_boxes=[[.18, .28, .22, .31]])
        def align(scan):
            return prepare_submission([encode(a)], {'mapping':[1], 'pages':[encode(scan)]}, [q])[1]
        # Matching numbers alone can produce many convincing feature matches.
        with self.assertRaisesRegex(ValueError, '对齐未通过'):
            align(card(other=True))
        moved = a.copy()
        moved[200:1050] = np.roll(a[200:1050], 6, axis=0)
        page, reg = align(moved)
        self.assertNotEqual(reg['mode'], 'corner_fiducials')
        self.assertLess(np.mean(cv2.absdiff(a[300:950], decode(page)[300:950])), 3)

    def test_missing_answer_pixels_and_abnormal_shape_still_rejected(self):
        a = card()
        with self.assertRaisesRegex(ValueError, '纸面比例'):
            register_corner_fiducials(a, cv2.resize(a, (2*W, H)))
        # The bottom margin can contain writing even below the corner marks.
        q = dict(page=1, id='21', write_box=[.2, .965, .8, .99])
        with self.assertRaisesRegex(ValueError, '答题区'):
            prepare_submission([encode(a)], {'mapping':[1], 'pages':[encode(a[:1130])]}, [q])
