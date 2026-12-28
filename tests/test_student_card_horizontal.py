"""仅用合成像素，验证同一行的两选项格和独立模板清理。"""
import unittest

import cv2
import numpy as np

from core import student_card_layout as layout


def card(*, mixed=True, end=3, choice=0, mark='pencil', tilt=0):
    gray = np.full((1178,850),255,np.uint8)
    for y,n,count in ([(594,2,4),(906,4,4),(1000,2,3)] if mixed else [(594,2,4)]):
        cv2.rectangle(gray,(96,y-16),(807,y+32),40,1)
        for j,x in enumerate([151,319,484,650][:count]):
            corner = y == 594 and j == end
            if corner and mark == 'missing':
                continue
            cv2.putText(gray,str(j+1),(x-21,y+11),0,.43,45,1)
            if corner and mark in ('number','solid','single'):
                if mark == 'solid':
                    cv2.rectangle(gray,(x,y),(x+40,y+14),20,-1)
                if mark == 'single':
                    cv2.rectangle(gray,(x+20,y),(x+40,y+14),35,1)
                continue
            for k in range(n):
                p = x+20*k
                cv2.rectangle(gray,(p,y),(p+20,y+14),35,1)
                cv2.putText(gray,'ABCD'[k],(p+6,y+10),0,.30,50,1)
            p = x+20*(choice if corner else (j+1)%n)
            if not corner:
                cv2.rectangle(gray,(p+2,y+2),(p+18,y+12),25,-1)
            elif mark == 'pencil':
                for u in range(-2,20,2):
                    cv2.line(gray,(p+u,y+17),(p+u+4,y-3),60,3)
            elif mark == 'block':
                cv2.rectangle(gray,(p-2,y-2),(p+22,y+16),35,-1)
    if mixed:
        cv2.rectangle(gray,(175,356),(196,370),20,-1)
        for x in (280,310,340):
            cv2.rectangle(gray,(x,356),(x+20,370),35,1)
            cv2.putText(gray,'X',(x+6,367),0,.4,30,1)
        for y in (450,490,700,740,780):
            cv2.line(gray,(155,y),(690,y),35,1)
    if tilt:
        gray = cv2.warpAffine(gray,cv2.getRotationMatrix2D((425,589),tilt,1),(850,1178),borderValue=255)
    return cv2.resize(gray,(1443,2000))


class HorizontalPairs(unittest.TestCase):
    def test_different_counts_in_three_bands(self):
        for mark in ('block','pencil','unfilled'):
            with self.subTest(mark=mark):
                qs = layout._layout(card(mark=mark))
                self.assertEqual([len(q['omr_boxes']) for q in qs],[2]*4+[4]*4+[2]*3)
                self.assertAlmostEqual(qs[3]['write_box'][0]*850,650,delta=4)
                self.assertAlmostEqual(qs[3]['write_box'][1]*1178,594,delta=3)
                self.assertFalse(any(q['answer'] or q['confirmed'] or q['layout_confirmed'] for q in qs))

    def test_single_row_either_end_and_either_option(self):
        for end,choice,tilt in ((0,0,0),(0,1,0),(3,0,0),(3,1,0),(3,0,.45)):
            with self.subTest(end=end,choice=choice,tilt=tilt):
                qs = layout._layout(card(mixed=False,end=end,choice=choice,tilt=tilt))
                self.assertEqual(len(qs),4)
                for x,q in zip((151,319,484,650),qs):
                    centers = [(a+c)*425 for a,_,c,_ in q['omr_boxes']]
                    np.testing.assert_allclose(centers,[x+10,x+30],atol=3)

    def test_no_options_no_repair(self):
        for mark in ('number','missing','single','solid'):
            with self.subTest(mark=mark):
                qs = layout._layout(card(mark=mark))
                self.assertEqual([len(q['omr_boxes']) for q in qs],[2]*3+[4]*4+[2]*3)
                self.assertLess(qs[2]['write_box'][2],.65)
        self.assertEqual(layout._layout(np.full((2000,1443),255,np.uint8)),[])

    def test_cleanup_preserves_original_number_and_other_letter(self):
        for mark in ('block','pencil'):
            gray = card(mark=mark)
            before = gray.copy()
            qs = layout._layout(gray)
            rgb = cv2.cvtColor(gray,cv2.COLOR_GRAY2RGB)
            layout._clean(rgb,gray,qs)
            clean = rgb[:,:,0]
            np.testing.assert_array_equal(gray,before)
            for x,r in ((1058,1090),(1148,1165)):
                np.testing.assert_array_equal(clean[1011:1031,x:r],before[1011:1031,x:r])
            self.assertFalse((clean[1014:1027,1112:1131] < 210).any())
            self.assertFalse((clean[997:1006,1096:1144] < 210).any())
            self.assertFalse((clean[1036:1045,1096:1144] < 210).any())
            self.assertEqual(len(layout._layout(clean)),11)
