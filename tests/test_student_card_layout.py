"""离线合成卡测试。可另指定本机匿名演示 PDF，测试不附带任何材料。"""
import copy
import os
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from core import student_card_layout as layout
from core.geometry import decode, encode
from core.layout import seed_layout
from core.marks import valid_box
from core.scan_alignment import prepare_submission


def card(rows=6, *, contiguous=False, offset=0, tilt=0, fill=1, skip=-1):
    rgb = np.full((1400, 1000, 3), 255, np.uint8)
    for x in (40, 940):
        for y in (40, 1340):
            cv2.rectangle(rgb, (x,y), (x+20,y+20), (0,0,0), -1)
    cv2.putText(rgb, 'ID 001', (300,180), cv2.FONT_HERSHEY_SIMPLEX, .8, (10,10,10), 2)
    for i in range(rows):
        y = 260 + i*95
        cv2.putText(rgb, f'{i+1}.', (104+offset,y+23), cv2.FONT_HERSHEY_SIMPLEX, .7, (40,40,40), 2)
        for j, letter in enumerate('ABCD'):
            x = 169 + offset + (36 if contiguous else 62)*j
            cv2.rectangle(rgb, (x,y), (x+36,y+26), (35,35,35), 2)
            cv2.putText(rgb, letter, (x+10,y+20), cv2.FONT_HERSHEY_SIMPLEX, .55, (80,80,80), 1)
            if i != skip and j == fill:
                cv2.rectangle(rgb, (x+2,y+2), (x+34,y+24), (10,10,10), -1)
    if tilt:
        rgb = cv2.warpAffine(rgb, cv2.getRotationMatrix2D((500,700),tilt,1),
                             (1000,1400), borderValue=(255,255,255))
    return dict(encode(rgb, 'ID 001'), pdf_mm=[210,297], scan_mm=[210,297], scan_px=[1000,1400],
                scan_dpi=300, scan_policy='normal', raw_scan={'image':'unused'}, answer_mode='teacher',
                student_consensus=True, student_id='001', native_fields=[{'text':'ID'}], teacher_demo=True,
                answer_key=True, local_ocr={'rows':[{'text':'ID'}]})


class StudentLayoutTests(unittest.TestCase):
    def setUp(self):
        # 默认合成几何测试不依赖本机是否安装 OCR。
        models = patch('core.ocr_setup.find_local_models', return_value={})
        models.start()
        self.addCleanup(models.stop)

    def test_mixed_numbered_card_keeps_printed_numbers_without_ocr_text(self):
        a = decode(card(3))
        cv2.line(a, (170,860), (501,860), (0,0,0), 2)
        words = [dict(text=f'{i+21}.', score=.99, box=[.110,y/1400,.148,(y+20)/1400])
                 for i, y in enumerate([262,357,452,833])]
        with patch('core.ocr_setup.find_local_models', return_value=dict(det=1,cls=1,rec=1)), \
                patch('core.auto_layout.ocr_rows', return_value=words):
            templates, rows = layout.build_student_card_layout([encode(a)], False)
        self.assertEqual([q['label'] for q in rows], ['21','22','23','24'])
        self.assertEqual(rows[-1]['type'], '填空题')
        self.assertFalse(any(q['answer'] or q['confirmed'] for q in rows))
        self.assertNotIn('local_ocr', templates[0])

    def check_rows(self, questions, count):
        self.assertEqual(len(questions), count)
        self.assertEqual(len({q['id'] for q in questions}), count)
        self.assertEqual([q['label'] for q in questions], [str(i+1) for i in range(count)])
        for q in seed_layout(questions):
            self.assertTrue(valid_box(q['write_box']))
            self.assertEqual(q['write_box'], q['bbox'])
            self.assertEqual(q['option_letters'], list('ABCD'))
            self.assertEqual(len(q['omr_boxes']), 4)
            self.assertTrue(all(valid_box(box) for box in q['omr_boxes']))
            self.assertFalse(q['confirmed'] or q['layout_confirmed'] or q['answer'] or q['rubric'])
            self.assertTrue(q['needs_context'])

    def test_single_filled_sheet_no_identity_or_answer_metadata(self):
        pages = [card()]
        before = copy.deepcopy(pages)
        templates, questions = layout.build_student_card_layout(pages, False)
        self.check_rows(questions, 6)
        self.assertEqual(pages, before)
        template, = templates
        self.assertEqual(set(template), {'student_card_template','image','name','pdf_mm',
                                        'scan_px','scan_dpi','scan_mm','scan_policy'})
        self.assertTrue(template['student_card_template'])
        self.assertNotIn('001', template['name'])
        self.assertIsNot(template['pdf_mm'], pages[0]['pdf_mm'])
        clean = decode(template)
        self.assertEqual(clean.shape, (1400,1000,3))
        self.assertTrue((clean[150:185,280:500] == 255).all())
        self.assertLess(int(clean[50,50,0]), 30)
        self.assertGreater(int(clean[273,249,0]), 235)
        self.assertLess(int(decode(pages[0])[273,249,0]), 20)

    def test_mask_does_not_split_a_wide_inset_registration_block(self):
        rgb = decode(card())
        rgb[30:70,920:990] = 255
        rgb[40:60,886:956] = 0
        layout._mask_header(rgb, 218)
        self.assertTrue((rgb[40:60,886:956] == 0).all())
        self.assertTrue((rgb[150:185,280:500] == 255).all())

    def test_small_loops_above_a_long_underline_are_not_ab_boxes(self):
        cells = [[.187,.573,.197,.581],[.199,.573,.209,.581]]
        gray = np.full((2000,1444),255,np.uint8)
        for x in (278,294):
            cv2.ellipse(gray,(x,1154),(7,8),0,0,360,30,2)
        self.assertFalse(layout._looks_like_writing(gray,cells))
        cv2.line(gray,(233,1171),(743,1172),0,2)
        self.assertTrue(layout._looks_like_writing(gray,cells))
        self.assertFalse(layout._looks_like_writing(gray,[[.18,.568,.204,.581],[.204,.568,.228,.581]]))

    def test_touching_boxes_identical_middle_fill_skew_and_missing_answer(self):
        pages = [card(contiguous=True), card(contiguous=True, tilt=1.5),
                 card(contiguous=True, tilt=-.9, skip=2)]
        templates, rows = layout.build_student_card_layout(pages, False)
        self.check_rows(rows, 6)
        for i, q in enumerate(rows):
            for j, (x, y, r, b) in enumerate(q['omr_boxes']):
                self.assertAlmostEqual((x+r)*500, 187+j*36, delta=4)
                self.assertAlmostEqual((y+b)*700, 273+i*95, delta=4)
        self.assertGreater(int(decode(templates[0])[273,223,0]), 235)

    def test_duplex_separate_grids_and_numbering(self):
        pages = [card(5), card(3, offset=310), card(5, fill=2), card(3, offset=310, fill=0)]
        templates, rows = layout.build_student_card_layout(pages, True)
        self.assertEqual(len(templates), 2)
        self.assertTrue(all(p['student_card_template'] for p in templates))
        self.check_rows(rows, 8)
        self.assertEqual([q['page'] for q in rows], [1]*5 + [2]*3)
        self.assertLess(rows[0]['write_box'][0], .2)
        self.assertGreater(rows[-1]['write_box'][0], .45)
        with self.assertRaisesRegex(ValueError, '正背'):
            layout.build_student_card_layout(pages[:-1], True)

    def test_no_invented_grid_or_duplicate_on_empty_back(self):
        page = encode(np.full((900,640,3), 255, np.uint8))
        templates, rows = layout.build_student_card_layout([page], False)
        self.assertEqual(rows, [])
        self.assertTrue(templates[0]['student_card_template'])
        templates, rows = layout.build_student_card_layout([card(),page], True)
        self.assertEqual(len(templates), 2)
        self.check_rows(rows, 6)
        self.assertTrue(all(q['page']==1 for q in rows))
        with patch.object(layout,'detect_card_questions',side_effect=ValueError('无可靠版面')):
            templates, rows = layout.build_student_card_layout([card()], False)
            self.assertFalse(rows)
            self.assertEqual(len(templates), 1)

    def test_consensus_beats_unrelated_denser_grid_and_samples_are_bounded(self):
        normal = card()
        pages = [card(9,offset=310)] + [normal]*30
        with patch.object(layout, 'decode', wraps=decode) as read:
            _, rows = layout.build_student_card_layout(pages, False)
        self.assertLessEqual(read.call_count, 6)
        self.check_rows(rows, 6)
        self.assertLess(rows[0]['write_box'][0], .2)
        _, rows = layout.build_student_card_layout([normal, pages[0]], False)
        self.assertEqual(rows, [])

    @unittest.skipUnless(os.environ.get('GRADEDESK_ANON_CARD_DEMO'), '可选匿名演示卡')
    def test_three_anonymous_demo_sheets(self):
        from core.engine import load_pages
        pages = load_pages(os.environ['GRADEDESK_ANON_CARD_DEMO'])
        self.assertEqual(len(pages), 3)
        before = copy.deepcopy(pages)
        templates, rows = layout.build_student_card_layout(pages, False)
        self.check_rows(rows, 20)
        for i, q in enumerate(rows):
            self.assertTrue(valid_box(q.get('number_bbox')))
            self.assertLess(q['number_bbox'][2], q['write_box'][0])
            self.assertAlmostEqual(q['write_box'][0], .189 if i < 10 else .613, delta=.004)
            self.assertAlmostEqual(q['write_box'][1], .357+(i%10)*.0502, delta=.004)
        for i, page in enumerate(pages):
            aligned, _ = prepare_submission(templates, {'mapping':[1], 'pages':[page]}, rows)[1]
            gray = cv2.cvtColor(decode(aligned), cv2.COLOR_RGB2GRAY)
            self.assertEqual(gray.shape, decode(page).shape[:2])
            # 第三份第 17 题留空，确认同一题框能覆盖实涂和未涂两种原图。
            cells = [layout._pixels(cell, gray.shape) for cell in rows[16]['omr_boxes']]
            density = [float((gray[y+6:b-6,x+6:r-6] < 140).mean()) for x,y,r,b in cells]
            self.assertEqual(sum(v > .5 for v in density), int(i != 2))
        self.assertEqual(pages, before)
