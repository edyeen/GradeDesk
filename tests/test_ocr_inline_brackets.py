"""匿名自绘双栏练习。只给定印刷 OCR 片段，走真实的定位、差分和 PDF 绘制。"""
import json
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

import cv2
import fitz
import numpy as np

from core.answer_location import reading_window, reliable_question
from core.auto_layout import auto_layout
from core.engine import overlay_pdf
from core.geometry import encode
from core.image_store import image_base64_hash
from core.ink import analyze_ink
from core.layout import output_issue, place_mark, review_issue
from core.marks import output_rows, review_symbol
from core.teacher_layout import validate_template_layout_before_batch


W, H = 2000, 1000
PAPER = (297, 210)


def printed(image, label='1', x=1040, y=410, *, split=True, dot=False):
    """合成一道行中括号题。印刷题号在行首，括号在 x+500 处。"""
    cv2.putText(image, label+'.', (x,y+10), cv2.FONT_HERSHEY_SIMPLEX, .85, (0,0,0), 2)
    for dx in [*range(60,440,25), *range(560,840,25)]:
        image[y-10:y+10,x+dx:x+dx+15] = 0
    for dx,start in ((461,96),(539,-84)):
        cv2.ellipse(image,(x+dx,y),(7,10),0,start,start+168,(0,0,0),2)
    if dot:
        image[y-2:y+1,x+499:x+501] = 0
    def fragment(text, a, b):
        return dict(text=text,score=.99,box=[(x+a)/W,(y-12)/H,(x+b)/W,(y+12)/H])
    first = label+'.周末进行社团活动，请从下列方案中选择（'
    last = '）再讨论各班活动安排的细节。'
    rows = [fragment(first,0,468),fragment(last,532,860)] if split else [fragment(first+last,0,860)]
    q = dict(id='q'+label,label=label,page=1,type='单项选择',group='二、选择题',
             prompt=first+last,confirmed=True,answer='A',rubric='选对字母得满分')
    return q,rows


class InlineBrackets(TestCase):
    def setUp(self):
        self.image = np.full((H,W,3),255,np.uint8)
        self.enterContext(patch('core.engine.call_model',side_effect=AssertionError('离线测试')))

    def locate(self, qs, rows):
        self.page = encode(self.image)
        self.page['local_ocr'] = dict(sha256=image_base64_hash(self.page),rows=rows)
        before = deepcopy((qs,self.page))
        result,_ = auto_layout(qs,[self.page])
        self.assertEqual(before,(qs,self.page))
        return result

    def grade(self, q, student, *, consensus=False, blank=False):
        from core.pipeline import grade_template
        page = dict(self.page,pdf_mm=PAPER)
        if consensus:
            page['student_consensus'] = True
        else:
            page['paper_reference'] = 'physical_blank_v093'
        reg = dict(mode='clean_affine',alignment_checked=True,accepted=True)
        scan = dict(encode(student),pdf_mm=PAPER)
        reply = dict(items=[dict(id=q['id'],transcription='' if blank else 'A',is_blank=blank,
                                 uncertain=False,geometry_uncertain=False,
                                 answer_bbox=None if blank else [.45,.25,.65,.8])])
        with patch('core.engine.call_model',return_value=(json.dumps(reply),{})):
            run = grade_template({},[q],[page],dict(mapping=[1],pages=[scan]),PAPER,
                                 lambda _:None,prepared={1:(scan,reg)})
        return page,run

    def test_split_and_speck_with_other_column_do_not_admit_prompt_ink(self):
        for split in (False,True):
            for dot in (False,True):
                with self.subTest(split=split,dot=dot):
                    self.image.fill(255)
                    q,rows = printed(self.image,split=split,dot=dot)
                    rows.insert(0,dict(text='左栏无关文字',score=.98,box=[.08,.399,.4,.422]))
                    found, = self.locate([q],rows)
                    self.assertEqual(found.get('layout_source'),'ocr_parentheses_v096')
                    self.assertTrue(reliable_question(found))
                    box = found['choice_slot_box']
                    self.assertEqual(box,found['write_box'])
                    np.testing.assert_allclose(box,[.75,.395,.7905,.425],atol=.002)
                    read = reading_window(found,{},[found])
                    self.assertLess(read[2]-read[0],.08)
                    for x,state in ((1360,'no_ink'),(1540,'ink')):
                        student = self.image.copy()
                        cv2.putText(student,'A',(x-9,420),cv2.FONT_HERSHEY_SIMPLEX,.85,(0,0,0),2)
                        e = analyze_ink(self.image,student,[found])[q['id']]
                        self.assertEqual(e['ink_state'],state)

    def test_blank_pdf_circles_leading_number_not_last_word(self):
        q,rows = printed(self.image,split=False)
        found, = self.locate([q],rows)
        number = found['number_bbox']
        self.assertTrue(1035 <= number[0]*W < number[2]*W < 1080)
        row = dict(id=q['id'],page=1,verdict='incorrect',is_blank=True,ink_state='no_ink',
                   uncertain=False,print_number_bbox=number)
        place_mark(row,found,PAPER)
        symbol = review_symbol(row,found,{},PAPER)
        out, = output_rows([row],dict(questions=[found]),{},PAPER)
        self.assertEqual(symbol['box'],out['_display_box'])
        with fitz.open(stream=overlay_pdf([out],[1],*PAPER),filetype='pdf') as doc:
            drawing, = doc[0].get_drawings()
            rect = drawing['rect']
            self.assertTrue(1035 < rect.x0*W/doc[0].rect.width < rect.x1*W/doc[0].rect.width < 1080)

    def test_overlapping_ocr_fragments_require_both_edges_inside_same_gap(self):
        for mode in ('clear','speck','body','outside','intervening','too_wide','bars'):
            with self.subTest(mode=mode):
                self.image.fill(255)
                q,rows = printed(self.image,dot=mode=='speck')
                left,right = rows
                left['box'][2],right['box'][0] = 1572/W,1563/W
                if mode=='body':
                    left['box'][2],right['box'][0] = 1410/W,1401/W
                if mode=='outside':
                    left['box'][2] = 1584/W
                if mode=='intervening':
                    rows.append(dict(text='另一题',score=.99,box=[1564/W,.398,1570/W,.422]))
                if mode=='too_wide':
                    right['box'][0] = 1510/W
                if mode=='bars':
                    self.image[390:430,1490:1590] = 255
                    self.image[398:422,1499:1502] = self.image[398:422,1579:1582] = 0
                found, = self.locate([q],rows)
                if mode in ('clear','speck'):
                    self.assertEqual(found['layout_source'],'ocr_parentheses_v096')
                    np.testing.assert_allclose(found['choice_slot_box'],[.75,.395,.7905,.425],atol=.002)
                else:
                    self.assertFalse(reliable_question(found))

    def test_small_number_period_stops_before_close_first_character(self):
        q,rows = printed(self.image,label='7')
        self.image[390:425,1030:1100] = 255
        cv2.line(self.image,(1041,403),(1048,403),(0,0,0),2)
        cv2.line(self.image,(1048,403),(1043,418),(0,0,0),2)
        self.image[416:419,1052:1055] = 0
        self.image[400:420,1064:1086] = 0
        found, = self.locate([q],rows)
        number = found['number_bbox']
        self.assertLess(number[0]*W,1041)
        self.assertTrue(1055 <= number[2]*W < 1064)
        for consensus in (False,True):
            with self.subTest(consensus=consensus):
                _,run = self.grade(found,self.image,consensus=consensus,blank=True)
                row, = run['results']
                self.assertTrue(row['is_blank'])
                self.assertEqual(row['ink_state'],'no_ink')
                out, = output_rows([row],dict(questions=[found]),{},PAPER)
                self.assertEqual(review_symbol(row,found,{},PAPER)['box'],out['_display_box'])
                with fitz.open(stream=overlay_pdf([out],[1],*PAPER),filetype='pdf') as doc:
                    drawing, = doc[0].get_drawings()
                    self.assertLess(drawing['rect'].x1*W/doc[0].rect.width,1064)

    def test_low_speck_after_first_digit_does_not_cut_double_digit(self):
        q,rows = printed(self.image,label='13')
        self.image[390:425,1030:1100] = 255
        self.image[403:420,1040:1045] = 0
        self.image[417:419,1046:1047] = 0
        self.image[403:420,1052:1062] = 0
        self.image[416:419,1065:1068] = 0
        self.image[400:420,1077:1097] = 0
        found, = self.locate([q],rows)
        self.assertTrue(1062 < found['number_bbox'][2]*W < 1077)

    def test_missing_digit_never_recovers_body_text_on_either_side(self):
        q,rows = printed(self.image)
        self.image[390:425,1030:1100] = 255
        found, = self.locate([q],rows)
        self.assertIn('choice_slot_box',found)
        self.assertNotIn('number_bbox',found)

    def test_horizontal_overflow_keeps_location_pending_even_for_clear_letter(self):
        from core.review_cleanup import repair_saved_review
        from core.review_position import restore_reliable_positions
        q,rows = printed(self.image)
        self.image[390:435,1470:1490] = 255
        q, = self.locate([q],rows)
        cases = [((1482,402,1515,417),True),((1567,402,1598,417),True),
                 ((1525,380,1555,411),False),((1525,413,1555,445),False),
                 ((1525,402,1555,417),False),((1557,402,1587,417),False)]
        for (x,y,u,v),pending in cases:
            for consensus in (False,True):
                with self.subTest(x=x,y=y,consensus=consensus):
                    student = self.image.copy()
                    student[y:v,x:u] = 0
                    page,run = self.grade(q,student,consensus=consensus)
                    row, = run['results']
                    self.assertEqual(row['verdict'],'correct')
                    self.assertEqual(row['geometry_review'],pending)
                    self.assertEqual(review_issue(row),pending)
                    self.assertEqual(bool(output_issue(row)),pending)
                    if not pending:
                        continue
                    self.assertEqual(row['ink_review_reason'],'bracket_edge')
                    self.assertIn('括号',row['geometry_note'])
                    restore_reliable_positions(run,[q],PAPER)
                    repair_saved_review(dict(questions=[deepcopy(q)],runs=[run],blank=[page],
                                             settings=dict(paper=PAPER),revision=run.get('revision')))
                    self.assertTrue(run['results'][0]['geometry_review'])
                    self.assertFalse(run['results'][0].get('template_mark_fallback'))

    def test_edge_review_limited_to_automatic_single_choice_and_never_moves_manual_mark(self):
        from core.reposition import relocate_pending
        q,rows = printed(self.image)
        q, = self.locate([q],rows)
        student = self.image.copy()
        student[402:417,1567:1598] = 0
        for changes in (dict(layout_confirmed=True),dict(layout_source='manual'),
                        dict(type='多项选择',answer='AC'),dict(omr_boxes=[q['write_box']]),
                        dict(layout_source='fraction_circle'),dict(layout_source='native_pdf_v084')):
            with self.subTest(changes=changes):
                result = analyze_ink(self.image,student,[dict(q,**changes)])[q['id']]
                self.assertEqual(result['ink_state'],'ink')
                self.assertNotIn('source_location_conflict',result)
        manual = dict(id=q['id'],page=1,verdict='correct',manual_mark=True,
                      mark_box=[.75,.40,.76,.42],geometry_review=False)
        run = dict(results=[deepcopy(manual)],registrations={'1':dict(mode='clean_affine')},
                   review_pages={'1':encode(student)})
        template = dict(self.page,pdf_mm=PAPER,paper_reference='physical_blank_v093')
        self.assertEqual(relocate_pending(run,[q],[template],PAPER,rebuild=True),(0,0))
        self.assertEqual(run['results'],[manual])

    def test_double_digit_and_existing_number_before_underline(self):
        from core.row_geometry import measure_number_bbox
        q,rows = printed(self.image,label='17',dot=True)
        found, = self.locate([q],rows)
        self.assertTrue(found['number_bbox'][0]*W < 1050 < 1070 < found['number_bbox'][2]*W)
        cv2.putText(self.image,'4.',(650,620),cv2.FONT_HERSHEY_SIMPLEX,.85,(0,0,0),2)
        gray = cv2.cvtColor(self.image,cv2.COLOR_RGB2GRAY)
        number = measure_number_bbox(gray,'4',[.10,.598,.34,.624],[.34,.60,.52,.63],
                                     prompt_text='There 4. ______')
        self.assertTrue(640 < number[0]*W < 660 < number[2]*W < 680)

    def test_leading_brackets_do_not_confuse_closing_stroke_with_digit(self):
        for thickness in (1,2):
            with self.subTest(thickness=thickness):
                self.image = np.full((1531,1106,3),255,np.uint8)
                cv2.putText(self.image,'(    ) 1. Snow feels cold outside.',(170,590),
                            cv2.FONT_HERSHEY_SIMPLEX,.8,(0,0,0),thickness)
                row = dict(text='（　） 1. Snow feels cold outside.',score=.99,
                           box=[170/1106,570/1531,570/1106,594/1531])
                q = dict(id='1',page=1,label='1',type='判断正误',prompt='Snow feels cold outside.')
                found, = self.locate([q],[row])
                self.assertLess(found['write_box'][2]*1106,244)
                left,_,right,_ = found['number_bbox']
                self.assertTrue(250 < left*1106 < 264 < right*1106 < 290)

    def test_independent_questions_on_one_row_and_next_line(self):
        one,a = printed(self.image,x=40)
        two,b = printed(self.image,label='2')
        three,c = printed(self.image,label='3',y=480,dot=True)
        result = self.locate([one,two,three],b+c+a)
        for q,(x,y) in zip(result,[(540,410),(1540,410),(1540,480)]):
            l,t,r,v = q['choice_slot_box']
            self.assertTrue(l*W < x < r*W and t*H < y < v*H)

    def test_ambiguous_or_unmeasured_fragments_stay_for_review(self):
        for mode in ('duplicate','text_between','other_line','other_column','bars','substantial_ink','missing'):
            with self.subTest(mode=mode):
                self.image.fill(255)
                q,rows = printed(self.image)
                if mode=='duplicate':
                    rows.append(deepcopy(rows[1]))
                if mode=='text_between':
                    rows.append(dict(text='另题',score=.99,box=[.758,.398,.780,.422]))
                if mode=='other_line':
                    rows[1]['box'] = [.786,.458,.95,.482]
                if mode=='other_column':
                    rows[0]['box'] = [.08,.398,.44,.422]
                if mode=='bars':
                    self.image[390:430,1490:1590] = 255
                    self.image[398:422,1499:1502] = self.image[398:422,1579:1582] = 0
                if mode=='substantial_ink':
                    self.image[401:419,1538:1543] = 0
                if mode=='missing':
                    self.image[390:430,1470:1600] = 255
                found, = self.locate([q],rows)
                self.assertFalse(reliable_question(found))
                self.assertTrue(validate_template_layout_before_batch({},[self.page],[found]))

    def test_unmeasured_whole_row_must_not_be_promoted(self):
        from core.answer_location import fallback_printed_rows
        q,rows = printed(self.image,split=False)
        old = [.74,.4,.79,.42]
        q.update(write_box=old[:],layout_source='ocr_prompt_only')
        candidate, = fallback_printed_rows([q],rows,[])
        self.assertFalse(reliable_question(candidate))
        self.assertEqual(candidate['write_box'],old)
        self.assertTrue(candidate['auto_layout_note'])

    def test_approved_and_manual_boxes_preserved_on_mixed_page(self):
        a,rows = printed(self.image)
        b,more = printed(self.image,label='2',y=480)
        for source in ('ocr_parentheses_v096','manual'):
            with self.subTest(source=source):
                old = dict(a,layout_source=source,layout_confirmed=True,write_box=[.8,.4,.84,.43],
                           number_bbox=[.51,.4,.53,.43],prompt_bbox=[.52,.398,.95,.422])
                saved,new = self.locate([old,b],rows+more)
                self.assertEqual(saved,old)
                self.assertTrue(reliable_question(new))
