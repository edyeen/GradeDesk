"""程序绘制的匿名答题卡，核对清理前后全分辨率像素。"""
from copy import deepcopy
import unittest

import cv2
import numpy as np

from core.student_card_clean import clean_writing
from core.student_card_layout import _clean


W,H = 1000,1400


def box(x,y,r,b):
    return [x/W,y/H,r/W,b/H]


def card():
    a = np.full((H,W,3),255,np.uint8)
    black = (30,)*3
    questions = []
    cv2.putText(a,'HEADER',(280,80),0,1.1,black,2)
    for x in (12,946):
        for y in (18,1350):
            cv2.rectangle(a,(x,y),(x+40,y+20),black,-1)
    cv2.rectangle(a,(58,441),(941,632),black,2)
    for x in (350,650):
        cv2.line(a,(x,441),(x,632),black,2)
    for i,x in enumerate((114,408,704)):
        for j,y in enumerate((507,592)):
            cv2.putText(a,str(2*i+j+1)+'.',(x-32,y-7),0,.6,black,1,cv2.LINE_AA)
            cv2.line(a,(x,y),(x+194,y),black,2)
            cv2.putText(a,'m',(x+202,y-5),0,.5,black,1)
            questions.append(dict(type='填空题',write_box=box(x,y-36,x+194,y+8),
                                  number_bbox=box(x-35,y-27,x-8,y)))
    cv2.putText(a,'PRINTED INSTRUCTIONS',(155,426),0,.7,black,1,cv2.LINE_AA)
    return a,questions


def written(blank, variant=0):
    a = blank.copy()
    for x in (114,408,704):
        for y in (507,592):
            cv2.putText(a,'735' if not variant else '581',(x+9+variant*28,y-5),
                        0,.88,(37,)*3,2,cv2.LINE_AA)
            cv2.ellipse(a,(x+117,y-21),(32,18),-18,0,360,(15,)*3,2,cv2.LINE_AA)
            cv2.line(a,(x+103,y-30),(x+136,y+7),(25,)*3,2)
    return a


def light_of(*samples, scale=.62):
    def small(sample):
        return cv2.resize(cv2.cvtColor(sample,cv2.COLOR_RGB2GRAY),None,fx=scale,fy=scale,
                          interpolation=cv2.INTER_AREA)
    light = small(samples[0])
    for sample in samples[1:]:
        np.maximum(light,cv2.erode(small(sample),np.ones((3,3),np.uint8)),out=light)
    return light


class StudentCardCleanTest(unittest.TestCase):
    def test_detached_word_between_frame_and_next_heading(self):
        w,h = 2288,3208
        blank = np.full((h,w,3),255,np.uint8)
        q = dict(type='填空题',write_box=[.316,.392,.431,.420],
                 number_bbox=[.294,.395,.312,.416])
        black = (25,)*3
        cv2.putText(blank,'2.',(674,1324),0,1.3,black,2,cv2.LINE_AA)
        cv2.line(blank,(723,1328),(986,1328),black,3)
        cv2.rectangle(blank,(263,1210),(2174,1363),black,3)
        cv2.putText(blank,'III. NEXT SECTION',(690,1483),0,1.9,black,3,cv2.LINE_AA)
        # 同一列的固定印刷字也在新增的差分范围内，未提供其位置。
        cv2.putText(blank,'kg',(937,1400),0,1,black,2,cv2.LINE_AA)
        base = blank.copy()
        cv2.putText(base,'Sun',(790,1416),cv2.FONT_HERSHEY_SCRIPT_SIMPLEX,2.1,(65,)*3,3,cv2.LINE_AA)
        word = (base[:,:,0] < 220) & (blank[:,:,0] == 255)
        self.assertGreater(word.sum(),500)
        # 另一张有局部缺墨，不能把仅部分变化的印刷字母整字抹掉。
        faded = blank.copy()
        faded[1397:1412,954:981] = 255
        for samples,erase in (([base],False),([base]*3,False),([base,base,blank],True),([base,faded],True)):
            with self.subTest(count=len(samples),erase=erase):
                light = light_of(*samples,scale=2000/h)
                result = base.copy()
                clean_writing(result,light,[q],len(samples))
                np.testing.assert_array_equal(result[1440:1499],blank[1440:1499])
                np.testing.assert_array_equal(result[1250:1368],blank[1250:1368])
                np.testing.assert_array_equal(result[1370:1425,932:990],blank[1370:1425,932:990])
                self.assertEqual(int((result[:,:,0][word] < 220).sum()),0 if erase else int(word.sum()))

    def test_three_columns_single_identical_and_different_writing(self):
        blank,qs = card()
        base = written(blank)
        other = written(blank,1)
        for group in ([base],[base]*5,[base,other,other]):
            with self.subTest(count=len(group)):
                result = base.copy()
                light = light_of(*group)
                before = light.copy()
                original = deepcopy(qs)
                clean_writing(result,light,qs,len(group))
                np.testing.assert_array_equal(before,light)
                self.assertEqual(qs,original)
                np.testing.assert_array_equal(base,written(blank))
                np.testing.assert_array_equal(result[blank[:,:,0]<250],base[blank[:,:,0]<250])
                for x in (114,408,704):
                    for y in (507,592):
                        area = np.s_[y-46:y+12,x:x+194,0]
                        strokes = (blank[area] == 255) & (base[area] < 220)
                        self.assertGreater(strokes.sum(),500)
                        self.assertLess((result[area][strokes] < 220).mean(),.025)

    def test_unruled_answer_and_detached_correction_require_difference(self):
        blank,qs = card()
        q = dict(write_box=box(135,780,640,865),type='简答题')
        cv2.putText(blank,'PRINT',(152,812),0,.65,(20,)*3,1,cv2.LINE_AA)
        cv2.rectangle(blank,(130,770),(650,870),(25,)*3,2)
        base = blank.copy()
        cv2.putText(base,'536',(300,847),0,1,(25,)*3,2)
        cv2.putText(base,'42',(160,465),0,.65,(25,)*3,2)
        alternate = blank.copy()
        cv2.putText(alternate,'704',(490,846),0,1,(25,)*3,2)
        light = light_of(base,alternate)
        result = base.copy()
        clean_writing(result,light,qs+[q],2)
        np.testing.assert_array_equal(result,blank)
        # 单份且没有横线或差分的宽框，保留无法区分的黑色印刷和书写。
        result = base.copy()
        clean_writing(result,light,[q],1)
        np.testing.assert_array_equal(result,base)

    def test_no_header_or_omr_refill_and_protected_prompt(self):
        blank,qs = card()
        base = written(blank)
        cells = [box(165+36*i,658,201+36*i,682) for i in range(4)]
        for i in range(4):
            x = 165+36*i
            cv2.rectangle(base,(x,658),(x+36,682),(30,)*3,1)
        cv2.rectangle(base,(167,660),(199,680),(30,)*3,-1)
        qs.append(dict(omr_boxes=cells,write_box=box(165,658,309,682)))
        qs.append(dict(write_box=box(140,675,375,722),prompt_bbox=box(149,691,230,718)))
        cv2.line(base,(140,717),(375,717),(35,)*3,1)
        cv2.putText(base,'KEEP',(154,710),0,.56,(15,)*3,1)
        cv2.putText(base,'428',(260,710),0,.65,(30,)*3,2)
        light = light_of(base,base)
        result = base.copy()
        _clean(result,light,qs)
        prior = result.copy()
        self.assertFalse((prior[20:90,265:545] < 200).any())
        self.assertFalse((prior[666:675,174:195] < 200).any())
        clean_writing(result,light,qs,2)
        np.testing.assert_array_equal(result[:440],prior[:440])
        np.testing.assert_array_equal(result[650:685],prior[650:685])
        np.testing.assert_array_equal(result[690:715,145:230],prior[690:715,145:230])
        self.assertFalse((result[690:714,250:340] < 200).any())
        np.testing.assert_array_equal(result[1310:],prior[1310:])

    def test_no_writing_rows_keeps_template_intact(self):
        blank,_ = card()
        base = written(blank)
        result = base.copy()
        clean_writing(result,light_of(base,blank),[{},dict(write_box=box(100,400,920,670),
                      omr_boxes=[box(100,460,150,490)])],2)
        np.testing.assert_array_equal(result,base)

    def test_sloped_underline_kept_but_long_crossout_removed(self):
        for width in (800,1500,2400):
            height = int(width*1.4)
            with self.subTest(width=width):
                blank = np.full((height,width,3),255,np.uint8)
                cv2.line(blank,(int(.15*width),int(.5*height)),
                         (int(.48*width),int(.5*height+.33*width*.024)),
                         (32,)*3,max(1,width//700),cv2.LINE_AA)
                qs = [dict(write_box=[.15,.475,.48,.507])]
                result = blank.copy()
                cv2.putText(result,'6528',(int(.21*width),int(.497*height)),0,width/1200,
                            (33,)*3,max(2,width//560),cv2.LINE_AA)
                cv2.line(result,(int(.18*width),int(.488*height)),(int(.41*width),int(.488*height)),
                         (32,)*3,max(1,width//600))
                light = light_of(result,blank,scale=min(1,2000/height))
                clean_writing(result,light,qs,2)
                np.testing.assert_array_equal(result[:,:,0] < 220,blank[:,:,0] < 220)

    def test_inner_fiducial_and_wrapped_ruled_answer(self):
        blank,_ = card()
        cv2.rectangle(blank,(167,829),(190,844),(10,)*3,-1)
        for y in (860,931):
            cv2.line(blank,(135,y),(820,y),(30,)*3,2)
        result = blank.copy()
        for y in (860,931):
            cv2.putText(result,'6890',(244,y-5),0,1,(19,)*3,2)
        qs = [dict(type='简答题',write_box=box(135,821,820,938))]
        clean_writing(result,light_of(result),qs,1)
        np.testing.assert_array_equal(result,blank)

    def test_section_separator_is_not_answer_evidence(self):
        blank,_ = card()
        cv2.line(blank,(72,729),(924,729),(12,)*3,2)
        cv2.putText(blank,'SECTION',(165,719),0,.72,(25,)*3,2)
        result = blank.copy()
        clean_writing(result,light_of(blank),[dict(write_box=box(142,697,413,735))],1)
        np.testing.assert_array_equal(result,blank)
