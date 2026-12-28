"""纯合成版面，覆盖已填学生卡第 4 题越界、断框和无印刷行。"""
import copy
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from core import student_card_layout as layout
from core.geometry import decode, encode


def sheet(*, joined=False, columns=2, damage='pencil', choice=1, shift=0, skip=-1, count=8):
    image = np.full((1400, 1000), 255, np.uint8)
    pitch = 36 if joined else 58
    for column in range(columns):
        for row in range(count):
            x, y = 142 + column*440, 344 + row*52
            cv2.putText(image, f'{row+column*count+1}.', (x-53,y+18), 0,.55,35,1)
            if column == 0 and row == skip:
                continue
            for i, letter in enumerate('ABCD'):
                l = x + i*pitch
                cv2.rectangle(image, (l,y), (l+36,y+24), 48, 2)
                cv2.putText(image,letter,(l+11,y+18),0,.5,90,1)
            if column or row != 3:
                l = x + (row+shift)%4*pitch
                cv2.rectangle(image,(l+3,y+3),(l+33,y+21),20,-1)
                continue
            l = x + choice*pitch
            if damage == 'pencil':
                for step in range(-5,40,5):
                    cv2.line(image,(l+step,y+28),(l+step+7,y-5),62,5)
            elif damage == 'over':
                cv2.ellipse(image,(l+15,y+11),(26,18),10,0,360,60,-1)
            elif damage == 'edge':
                cv2.rectangle(image,(l-1,y-3),(l+39,y+6),255,-1)
            elif damage == 'pale':
                cv2.rectangle(image,(l-2,y+2),(l+39,y+23),195,-1)
    return image


class StudentGridTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch('core.ocr_setup.find_local_models',return_value={}))

    def test_fourth_row_lost_without_repair_and_restored_before_consensus(self):
        for joined in (True, False):
            gray = sheet(joined=joined)
            with patch.object(layout,'restore_rows',side_effect=lambda _, rows: rows):
                original = layout._layout(gray)
            self.assertEqual(len(original),15)
            self.assertFalse(any(.34 < q['write_box'][1] < .37 and q['write_box'][0]<.5 for q in original))
            self.check_grid(layout._layout(gray), joined)

    def check_grid(self, rows, joined):
        self.assertEqual(len(rows),16)
        for i, q in enumerate(rows):
            self.assertEqual(len(q['omr_boxes']),4)
            self.assertEqual(q['write_box'], q['bbox'])
            for j, box in enumerate(q['omr_boxes']):
                l,t,r,b = layout._pixels(box, (1400,1000))
                self.assertAlmostEqual((l+r)/2, 160+440*(i//8)+j*(36 if joined else 58), delta=3)
                self.assertAlmostEqual((t+b)/2, 356+52*(i%8), delta=3)

    def test_same_answer_single_and_multiple_sheets_template_only(self):
        for joined, copies in ((False,1),(True,3)):
            pages = [encode(sheet(joined=joined,shift=i)) for i in range(copies)]
            before = copy.deepcopy(pages)
            templates, rows = layout.build_student_card_layout(pages,False)
            self.assertEqual(pages,before)
            self.check_grid(rows,joined)
            q = rows[3]
            self.assertEqual(q['label'],'4')
            self.assertFalse(q['answer'] or q['confirmed'] or q['layout_confirmed'])
            self.assertTrue(q['needs_context'])
            image = decode(templates[0])[:,:,0]
            self.check_grid(layout._layout(image), joined)
            x = 142 + (36 if joined else 58)
            self.assertLess((image[505:520,x+4:x+32] < 210).mean(), .20)
            self.assertFalse((image[492:498,x:x+36] < 210).any())
            np.testing.assert_array_equal(image[490:540,80:130],decode(pages[0])[490:540,80:130,0])

    def test_clipped_edge_and_last_option_not_split_or_truncated(self):
        for joined in (False, True):
            for damage in ('edge','over','pale'):
                for choice in (1,3):
                    with self.subTest(joined=joined,damage=damage,choice=choice):
                        self.check_grid(layout._layout(sheet(joined=joined,damage=damage,choice=choice)),joined)

    def test_fourth_is_last_in_column(self):
        rows = layout._layout(sheet(count=4,columns=1))
        self.assertEqual(len(rows),4)
        self.assertAlmostEqual(rows[3]['write_box'][1]*1400,500,delta=3)

    def test_complementary_images_keep_each_others_printed_rows(self):
        a = layout._layout(sheet(skip=3))
        b = layout._layout(sheet(skip=5))
        self.check_grid(layout.merge_rows(a,b),False)

    def test_light_rotation_and_joined_cells_still_find_crossed_row(self):
        image = sheet(joined=True)
        transform = cv2.getRotationMatrix2D((500,700), 1.2, 1)
        rows = layout._layout(cv2.warpAffine(image,transform,(1000,1400),borderValue=255))
        self.assertEqual(len(rows),16)
        self.assertEqual(len(rows[3]['omr_boxes']),4)
        x,y,r,b = layout._pixels(rows[3]['omr_boxes'][1],image.shape)
        expected = transform @ np.array([196,512,1])
        np.testing.assert_allclose([(x+r)/2,(y+b)/2],expected,atol=3)

    def test_no_inferred_row_across_gap_number_line_or_solid_patch(self):
        for joined in (True,False):
            for mark in ('number','rule','solid'):
                image = sheet(joined=joined,skip=3)
                if mark == 'rule':
                    cv2.line(image,(136,500),(359,500),60,2)
                if mark == 'solid':
                    cv2.rectangle(image,(152,500),(247,524),60,-1)
                rows = layout._layout(image)
                self.assertEqual(len(rows),15)
                self.assertFalse(any(.34 < q['write_box'][1] < .37 and q['write_box'][0]<.5 for q in rows))

    def test_unrelated_three_option_row_does_not_gain_a_fourth(self):
        image = sheet(damage='edge',choice=3)
        image[493:532,310:367] = 255
        rows = layout._layout(image)
        sizes = [len(q['omr_boxes']) for q in rows if .34 < q['write_box'][1] < .37 and q['write_box'][0] < .5]
        self.assertEqual(sizes,[3])
