"""合成 A/B 选项和细窄印刷题号，只用裁图像素和离线识别替身。"""
from unittest import TestCase
from unittest.mock import patch

import cv2
import numpy as np

from core.student_card_layout import _number_box, _printed_rows
from core.student_card_numbers import bind_bubbles, number_candidates


ROWS = ([.179,.493,.229,.507], [.175,.826,.217,.838])


def row(index, text='1', *, tilt=0, border=True):
    gray = np.full((2000,1443),255,np.uint8)
    h,w = gray.shape
    x,y,r,b = ROWS[index]
    mid = (x+r)/2
    q = dict(page=1,type='涂卡单选',write_box=[x,y,r,b],
             omr_boxes=[[x,y,mid,b],[mid,y,r,b]],option_letters=['A','B'])
    for l,t,u,v in q['omr_boxes']:
        cv2.rectangle(gray,(round(l*w),round(t*h)),(round(u*w),round(v*h)),32,2)
    cy = round((y+b)*h/2)
    edge = round((.115 if index == 0 else .124)*w)
    if border:
        cv2.line(gray,(edge-tilt,cy-39),(edge+tilt,cy+39),34,2,cv2.LINE_AA)
        for j in (cy-39,cy+39):
            cv2.line(gray,(edge,j),(1330,j),34,2)
    if text:
        cv2.putText(gray,text,(round(.146*w),cy+7),0,.68,35,1,cv2.LINE_AA)
    return gray,q,edge


class ThinPrintedNumber(TestCase):
    def test_outer_edge_never_enters_digit_crop(self):
        for index in range(2):
            for tilt in (0,2,-2):
                with self.subTest(row=index,tilt=tilt):
                    gray,q,_ = row(index,tilt=tilt)
                    expected,_q,_ = row(index,border=False)
                    bounds = _number_box(gray,q)
                    self.assertIsNotNone(bounds)
                    self.assertEqual(bounds,_number_box(expected,q))
                    self.assertAlmostEqual((bounds[0]+bounds[2])/2,.15,delta=.005)
                    self.assertNotIn('_printed_number',q)

    def test_missed_first_number_requires_high_confidence_digit(self):
        for reply,want in [(('1',.99),1),(('7',.99),7),(('1',.96),None),(('I',.999),None)]:
            with self.subTest(reply=reply):
                gray,q,_ = row(0,'7' if want == 7 else '1')
                rows = [q]
                with patch('core.ocr_setup.find_local_models',return_value={'a':1,'b':1,'c':1}), \
                        patch('core.auto_layout.ocr_rows',return_value=[]), \
                        patch('core.auto_layout.recognize_number_crops',return_value=[reply]) as read:
                    _printed_rows(gray,rows)
                read.assert_called_once()
                crop = read.call_args.args[0][0]
                self.assertTrue((crop < 160).any())
                self.assertFalse((crop[:,:2] < 160).any())
                self.assertEqual(q.get('_printed_number'),want)
                self.assertEqual(number_candidates(rows)[0]['card_number_source'],
                                 'printed' if want else 'pending')

    def test_two_digit_and_punctuation_are_not_cut_off(self):
        for text in ('12','1.'):
            gray,q,_ = row(0,text)
            expected,_,_ = row(0,text,border=False)
            box = _number_box(gray,q)
            self.assertIsNotNone(box)
            self.assertEqual(box,_number_box(expected,q))
            self.assertGreater(box[2],.158)

    def test_both_tasks_use_real_crops_with_page_numbers_missing(self):
        from test_student_card_fill import sheet, detect, recognize_digits
        gray,words = sheet()
        # 整页替身漏掉两处首题。局部替身按裁图字形比对，不按请求顺序给号。
        words = [w for w in words if not (w['text'] == '1' and
                 (510 < w['box'][1]*1178 < 540 or 990 < w['box'][1]*1178 < 1010))]
        qs = detect(gray,words,recognize_digits)
        self.assertEqual(len(qs),22)
        self.assertFalse(any(q.get('card_number_pending') for q in qs))
        for group,labels in (('二·任务一','1234'),('三·任务二','123')):
            bubbles = [q for q in qs if q.get('group') == group]
            self.assertEqual([q['label'] for q in bubbles],list(labels))
            self.assertEqual(len(bubbles[0]['omr_boxes']),2)
            self.assertEqual(bubbles[0]['card_number_source'],'printed')

    def test_no_digit_with_vertical_border_and_later_numbers(self):
        gray,q,edge = row(1,'')
        self.assertIsNone(_number_box(gray,q))
        _,y,_,b = q['write_box']
        words = [dict(text='1',score=.99,box=[(edge-2)/1443,y,(edge+2)/1443,b])]
        rows = [q]
        for i in (2,3,4):
            x = .18+.19*(i-1)
            rows.append(dict(q,write_box=[x,y,x+.045,b]))
            words.append(dict(text=str(i),score=.99,box=[x-.03,y,x-.02,b]))
        with patch('core.auto_layout.recognize_number_crops') as read:
            bind_bubbles(gray,rows,words,read_crops=True)
        read.assert_not_called()
        self.assertNotIn('_printed_number',q)
        self.assertEqual([r.get('_printed_number') for r in rows[1:]],[2,3,4])
        number_candidates(rows)
        self.assertTrue(q['card_number_pending'])

    def test_conflicting_digits_still_require_review(self):
        gray,q,_ = row(0)
        words = [dict(text=n,score=.99,box=[.146,.496,.155,.504]) for n in ('1','4')]
        with patch('core.auto_layout.recognize_number_crops') as read:
            bind_bubbles(gray,[q],words,read_crops=True)
        read.assert_not_called()
        self.assertTrue(q['_number_conflict'])
        self.assertNotIn('_printed_number',q)
