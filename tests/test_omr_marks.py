"""匿名填涂卡，核对实涂格、复核改判和两类 PDF 的实际笔画。"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import fitz
import numpy as np

from core.card_layout import grid_bubbles_from_rect
from core.digital import export
from core.geometry import encode
from core.layout import output_issue
from core.marks import output_rows, review_symbol
from core.omr import grade, rect
from core.omr_marks import mark_boxes
from core.print_output import write_face_pdf
from server.review_print_ops import _face_plan_for_batch, get_review_run, update_review_item
from server.session import WorkspaceSession


PAPER = [195, 270]


class OmrMarks(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.s = WorkspaceSession(self.folder)
        self.cells = [[x/1000, .30, (x+40)/1000, .32] for x in (200, 270, 340, 410)]
        self.q = dict(id='q', page=1, label='17', answer='B', type='涂卡单选', confirmed=True,
                      number_bbox=[.12,.30,.15,.32], write_box=rect(self.cells), omr_boxes=self.cells)

    def read(self, text):
        gray = np.full((1000,1000), 255, np.uint8)
        for letter in text:
            cell = self.cells['ABCD'.index(letter)]
            x,y,u,v = [round(t*1000) for t in cell]
            gray[y:v, x:u] = 0
        row = grade(self.q, gray, dict(alignment_checked=True), PAPER)
        page = dict(encode(np.repeat(gray[:,:,None], 3, axis=2)), pdf_mm=PAPER)
        self.run_data = dict(submission=0, revision=1, coordinate_space='template',
                             review_pages={'1':page}, results=[row])
        self.s.project.update(revision=1, card_mode=True, blank=[page], settings=dict(paper=PAPER),
            questions=[self.q], batches=[dict(id='b', name='test')],
            submissions=[dict(id='s', batch_id='b', name='001', pages=[page], mapping=[1])],
            runs=[self.run_data])
        return row

    def edit(self, **changes):
        return update_review_item(self.s, 0, 'q', changes)['run']['items'][0]

    def assert_ellipse(self, box, cell):
        x,y,u,v = box
        a,b,c,d = cell
        np.testing.assert_allclose([x+u,y+v], [a+c,b+d])
        self.assertAlmostEqual(((c-a)/(u-x))**2+((d-b)/(v-y))**2, 1)

    def vertical(self, left=.3):
        self.cells = grid_bubbles_from_rect([left,.4,left+.03,.48],1,1,4,orientation='vertical')[0]
        self.q.update(omr_boxes=self.cells,write_box=rect(self.cells),number_bbox=[.25,.4,.27,.42],answer='A')

    def assert_same_row(self, box, cell):
        x,y,u,v = box
        self.assertAlmostEqual(y+v, cell[1]+cell[3])
        self.assertGreater(y,cell[1])
        self.assertLess(v,cell[3])
        self.assertTrue(.003 <= x < u <= .997)

    def test_vertical_tick_tracks_a_not_b_then_manual_wrong_and_blank(self):
        self.vertical()
        row = self.read('A')
        self.assertEqual(row['verdict'],'correct')
        self.assert_same_row(row['mark_box'],self.cells[0])
        self.assertGreater(row['mark_box'][0],self.cells[0][2])
        self.assertEqual(get_review_run(self.s,0)['items'][0]['symbol']['box'],row['mark_box'])
        moved = [.55,.46,.58,.48]
        self.edit(mark_box=moved, confirm_position=True)
        self.assertEqual(output_rows([row],self.s.project,{},PAPER)[0]['_display_box'],moved)
        row = self.read('D')
        self.assert_ellipse(row['mark_box'],self.cells[3])
        self.read('')
        item = self.edit(verdict='incorrect',is_blank=True,reviewed=True)
        self.assert_ellipse(item['symbol']['box'],self.q['number_bbox'])

    def test_vertical_mapped_obstacles_paper_edge_and_tight_columns(self):
        self.vertical(.965)
        row = dict(id='q',page=1,verdict='partial',transcription='B')
        box, = mark_boxes(row,self.q,PAPER)
        self.assert_same_row(box,self.cells[1])
        self.assertLess(box[2],.965)
        self.vertical()
        run = dict(registrations={'1':dict(print_frame=dict(source_size=[1,1],target_size=[1,1],
                   matrix=[[.8,0,.05],[0,.8,.05]]))})
        neighbor = dict(id='next',page=1,number_bbox=[.332,.42,.36,.44],write_box=[.4,.4,.46,.48])
        questions = [self.q,neighbor]
        symbol = review_symbol(row,self.q,{},PAPER,run=run,questions=questions)
        self.assertEqual(len(symbol['paths']),2)
        self.assert_same_row(symbol['box'],[.29,.386,.314,.402])
        self.assertLess(symbol['box'][2],.29)
        self.assertEqual(output_rows([row],dict(questions=questions),{},PAPER,run=run)[0]['_display_box'],
                         symbol['box'])
        # 左侧是本题题号，右侧是邻题选项，不能借用相邻选项或挤进邻题。
        self.q['number_bbox'] = [.27,.42,.30,.44]
        neighbor.update(number_bbox=None,omr_boxes=[[.33,.42,.36,.44]])
        box, = mark_boxes(row,self.q,PAPER,questions=questions)
        self.assert_same_row(box,self.cells[1])
        self.assertTrue(.30 < box[0] < box[2] < .33)
        neighbor['page'] = 2
        box, = mark_boxes(row,self.q,PAPER,questions=questions)
        self.assertGreater(box[0],.33)

    def test_vertical_multi_matches_preview_and_both_pdf_strokes(self):
        self.vertical()
        self.q.update(type='涂卡多选',answer='AC')
        row = self.read('AC')
        self.assertEqual(row['verdict'],'correct')
        row['mark_box'] = self.cells[1][:]  # 旧项目保留了落到 B 的自动勾。
        before = deepcopy(row)
        symbol = get_review_run(self.s,0)['items'][0]['symbol']
        self.assertEqual(len(symbol['boxes']),2)
        for box,cell in zip(symbol['boxes'],self.cells[::2]):
            self.assert_same_row(box,cell)
        plan = _face_plan_for_batch(self.s,'b',1)
        self.assertEqual([r['_display_box'] for r in plan[0]['rows']],symbol['boxes'])
        path,_,_ = write_face_pdf(plan,1,PAPER,[0,0],self.folder)
        digital = self.folder/'vertical.pdf'
        export(self.s.project,'b',PAPER,digital)
        expected = [(a,b) for stroke in symbol['paths'] for a,b in zip(stroke,stroke[1:])]
        for file in (path,digital):
            with fitz.open(file) as doc:
                lines = [[list(a),list(b)] for d in doc[0].get_drawings() for _,a,b in d['items']]
                np.testing.assert_allclose(np.array(lines)*25.4/72,expected,atol=.001)
        self.assertEqual(row,before)

    def test_tight_vertical_pairs_share_gap_without_overlapping(self):
        # 两列只能向中间落笔，第二格起点有轻微识别误差。
        left = dict(id='q',page=1,number_bbox=[.28,.4,.3,.42],
                    omr_boxes=[[.3,.4,.33,.42],[.3,.419,.33,.44]])
        right = dict(id='r',page=1,omr_boxes=[[.37,.4,.40,.42],[.37,.42,.40,.44]])
        questions = [left,right,dict(id='s',page=1,write_box=[.4,.4,.42,.44])]
        row = dict(verdict='correct',transcription='A')
        a, = mark_boxes(row,left,PAPER,questions=questions)
        b, = mark_boxes(row,right,PAPER,questions=questions)
        self.assert_same_row(a,left['omr_boxes'][0])
        self.assert_same_row(b,right['omr_boxes'][0])
        self.assertTrue(.33 < a[0] < a[2] < b[0] < b[2] < .37)

    def test_stale_position_requires_same_filled_cell_and_same_symbol(self):
        from core.review_position import restore_reliable_positions
        for letter in ('A', 'B'):
            row = self.read(letter)
            reg = dict(alignment_checked=True, accepted=True)
            self.run_data['registrations'] = {'1': reg}
            row.update(geometry_review=True, position_pending=True)
            restore_reliable_positions(self.run_data, [self.q], PAPER)
            self.assertFalse(row['position_pending'] or row['geometry_review'])
            row.update(geometry_review=True, transcription='D')
            restore_reliable_positions(self.run_data, [self.q], PAPER)
            self.assertTrue(row['geometry_review'])
            row.update(transcription=letter)
            reg.update(accepted=False)
            restore_reliable_positions(self.run_data, [self.q], PAPER)
            self.assertTrue(row['geometry_review'])

    def test_move_single_question_tracks_fill_and_leaves_room_for_next_line(self):
        from server.workflow_ops import update_question
        self.read('B')
        self.q.update(needs_context=False,rubric='选 B')
        self.s.project['questions'].append(dict(id='next',page=1,write_box=[.2,.345,.46,.37]))
        update_question(self.s,'q',dict(write_box=[.21,.31,.46,.33],sync_marks_only=True))
        moved = self.run_data['results'][0]
        self.assertEqual(moved['verdict'],'correct')
        x,y,u,v = moved['mark_box']
        self.assertAlmostEqual((x+u)/2,.3)
        self.assertGreater(y,.33)
        self.assertLess(v,.345)

    def test_actual_fill_wrong_then_correct_and_teacher_position(self):
        row = self.read('D')
        self.assertEqual(row['verdict'], 'incorrect')
        self.assert_ellipse(row['mark_box'], self.cells[3])
        item = self.edit(verdict='correct', is_blank=False)
        x,y,u,v = item['symbol']['box']
        self.assertGreater(y, .32)
        self.assertAlmostEqual((x+u)/2, .43)
        self.assertGreater((u-x)*PAPER[0], 7)
        self.assertTrue(all(py > .32*PAPER[1] for _,py in item['symbol']['paths'][0]))
        moved = [.53,.42,.57,.44]
        self.edit(mark_box=moved, confirm_position=True)
        self.assertEqual(self.edit(verdict='incorrect')['symbol']['box'], moved)
        self.assertEqual(output_rows([row], self.s.project, {}, PAPER)[0]['_display_box'], moved)

    def test_unread_then_confirmed_blank_replaces_even_a_legacy_candidate(self):
        row = self.read('')
        self.assertEqual(row['verdict'], 'needs_review')
        self.assertIsNone(review_symbol(row, self.q, {}, PAPER))
        row.update(mark_box=self.q['write_box'], position_pending=True, geometry_review=True)
        item = self.edit(verdict='incorrect', is_blank=True, reviewed=True)
        self.assert_ellipse(item['symbol']['box'], self.q['number_bbox'])
        self.assertFalse(item['issue'] or item['position_pending'] or item['geometry_review'])
        self.assertIsNone(output_issue(row))
        self.assertTrue(row['reviewed'])
        self.assertEqual(_face_plan_for_batch(self.s,'b',1)[0]['rows'][0]['_display_box'], item['symbol']['box'])

    def test_missing_number_and_ambiguous_single_never_guess_from_answer(self):
        self.q.pop('number_bbox')
        row = self.read('AC')
        self.assertEqual(row['verdict'], 'needs_review')
        self.assertIsNone(self.edit(verdict='incorrect', is_blank=False)['symbol'])
        self.assertTrue(row['position_pending'])
        row['print_number_bbox'] = self.q['write_box']
        self.assertTrue(self.edit(verdict='incorrect', is_blank=True)['position_pending'])
        with self.assertRaises(ValueError):
            _face_plan_for_batch(self.s,'b',1)
        item = self.edit(transcription='C', verdict='incorrect', is_blank=False)
        self.assert_ellipse(item['symbol']['box'], self.cells[2])
        self.assertFalse(item['issue'])

    def test_drag_automatic_mark_uses_filled_cell_not_legacy_row_size(self):
        from core.regrade import merge_results
        for letter, wrong in [('D','circle'),('D','cross'),('B','circle')]:
            with self.subTest(letter=letter,wrong=wrong):
                row = self.read(letter)
                fresh = dict(deepcopy(self.run_data),auto_review_summary={})
                row['mark_box'] = self.q['write_box'][:]
                self.s.save_mark_settings(dict(placement='question_center',sizing='write',
                                               wrong=wrong,wrong_pct=175,check_pct=75))
                item = get_review_run(self.s,0)['items'][0]
                for dx,dy in ((.1,.13),(-.035,.04)):
                    start = item['symbol']['box']
                    target = [v+d for v,d in zip(start,(dx,dy)*2)]
                    item = self.edit(mark_box=target,drag_from=start,confirm_position=True,
                                     action='drag',review_token=item['review_token'])
                    np.testing.assert_allclose(item['symbol']['box'],target,atol=3e-5)
                self.assertTrue(row['manual_mark'])
                reopened = WorkspaceSession(self.s.data_dir)
                reopened.open_project(str(self.s.path))
                shown = get_review_run(reopened,0)['items'][0]['symbol']
                np.testing.assert_allclose(shown['box'],target,atol=3e-5)
                plan = _face_plan_for_batch(reopened,'b',1)
                self.assertEqual(plan[0]['rows'][0]['_display_box'],shown['box'])
                merged = merge_results(reopened.project['runs'][0],fresh,None,[self.q],PAPER,
                                       preserve_teacher=True)
                kept = review_symbol(merged['results'][0],self.q,reopened.mark_options,PAPER,run=merged)
                self.assertEqual(kept['box'],shown['box'])

    def test_multi_move_does_not_collapse_other_marks(self):
        self.q.update(type='涂卡多选',answer='AB')
        row = self.read('AC')
        item = get_review_run(self.s,0)['items'][0]
        before = deepcopy(row)
        boxes = item['symbol']['boxes']
        for changes in (dict(action='move',mark_box=[.3,.4,.5,.6]),
                        dict(action='position'),dict(action='drag',drag_from=boxes[1],mark_box=boxes[0])):
            with self.assertRaisesRegex(ValueError,'多个填涂批注'):
                self.edit(**changes,confirm_position=True,review_token=item['review_token'])
            self.assertEqual(row,before)
            self.assertEqual(get_review_run(self.s,0)['items'][0]['symbol']['boxes'],boxes)

    def test_multi_separate_symbols_legacy_preview_and_both_pdf_exports(self):
        self.q.update(type='涂卡多选', answer='AB')
        row = self.read('AC')
        row['mark_box'] = self.q['write_box'][:]
        before = deepcopy(row)
        item = get_review_run(self.s,0)['items'][0]
        boxes = item['symbol']['boxes']
        self.assertEqual(len(boxes), 2)
        for box, cell in zip(boxes, self.cells[::2]):
            self.assert_ellipse(box, cell)
        plan = _face_plan_for_batch(self.s,'b',1)
        path,_,_ = write_face_pdf(plan,1,PAPER,[0,0],self.folder)
        digital = self.folder/'digital.pdf'
        export(self.s.project,'b',PAPER,digital)
        for file in (path,digital):
            with fitz.open(file) as doc:
                page = doc[0]
                drawings = page.get_drawings()
                self.assertEqual(len(drawings), 2)
                for drawing,box in zip(drawings,boxes):
                    np.testing.assert_allclose(np.array(list(drawing['rect'])) / ([page.rect.width,page.rect.height]*2),
                                               box, atol=1e-5)
        self.assertEqual(row, before)
        item = self.edit(verdict='correct', review_token=item['review_token'])
        self.assertEqual(len(item['symbol']['paths']), 2)
        self.assertTrue(all(b[1]>.32 for b in item['symbol']['boxes']))

    def test_partial_and_tight_next_row(self):
        self.q.update(type='涂卡多选', answer='AB')
        row = self.read('B')
        self.assertEqual(row['verdict'], 'partial')
        self.s.project['questions'].append(dict(id='next', page=1, write_box=[.2,.334,.45,.354]))
        item = get_review_run(self.s,0)['items'][0]
        self.assertEqual(len(item['symbol']['paths']), 2)
        self.assertLess(item['symbol']['box'][3], .334)
        self.assertGreater(item['symbol']['box'][1], .32)

    def test_tick_preview_and_pdf_strokes_match_on_actual_fill(self):
        self.read('B')
        item = get_review_run(self.s,0)['items'][0]
        path,_,_ = write_face_pdf(_face_plan_for_batch(self.s,'b',1),1,PAPER,[0,0],self.folder)
        digital = self.folder/'digital.pdf'
        export(self.s.project,'b',PAPER,digital)
        for file in (path,digital):
            with fitz.open(file) as doc:
                lines = [d['items'][0] for d in doc[0].get_drawings()]
                points = [list(lines[0][1])] + [list(line[2]) for line in lines]
                np.testing.assert_allclose(np.array(points)*25.4/72, item['symbol']['paths'][0], atol=.001)

    def test_old_mapped_number_and_ink_only_record(self):
        row = self.read('D')
        row.pop('transcription')
        self.run_data['registrations'] = {'1':dict(print_frame=dict(source_size=[1,1], target_size=[1,1],
            matrix=[[.8,0,.05],[0,.8,.05]]))}
        item = get_review_run(self.s,0)['items'][0]
        self.assert_ellipse(item['symbol']['box'], [.378,.29,.41,.306])
        self.q.pop('number_bbox')
        row['print_number_bbox'] = [.146,.29,.17,.306]
        item = self.edit(verdict='incorrect', is_blank=True)
        self.assert_ellipse(item['symbol']['box'], row['print_number_bbox'])
