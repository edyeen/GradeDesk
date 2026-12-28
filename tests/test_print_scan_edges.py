import base64
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import fitz
import numpy as np

from core.batching import print_plan
from core.geometry import encode
from core.print_output import write_face_pdf
from core.print_reframe import (batch_frame, match_student_sheets, project_point,
                                scan_edges, student_projection)
from core.scan_alignment import prepare_submission
from core.scan_size import measurement


PAPER = [195, 270]


def project(*crops):
    """90% A4 centred on 16K, before cutting any of the image edges."""
    template = dict(encode(np.full((297, 210, 3), 255, np.uint8)), pdf_mm=[210, 297])
    p = dict(blank=[template], revision=1, settings=dict(paper=PAPER), card_mode=True,
             batches=[dict(id='b', name='test')], submissions=[], runs=[])
    for i, (left, top, right, bottom) in enumerate(crops):
        width, height = 195-left-right, 270-top-bottom
        sw, sh = round(width*300/25.4), round(height*300/25.4)
        page = dict(encode(np.full((sh, sw, 3), 255, np.uint8)), **measurement([sw, sh], PAPER))
        p['submissions'].append(dict(id=str(i), name='test', mapping=[1], pages=[page], batch_id='b'))
        reg = dict(accepted=True, alignment_checked=True, mode='clean_affine',
                   source_size=[210, 297], target_size=[sw, sh], scan_mm=page['scan_mm'][:],
                   matrix=[[.9*sw/width, 0, (3-left)*sw/width], [0, .9*sh/height, (1.35-top)*sh/height]])
        rows = [dict(id='q', page=1, reviewed=True, verdict='incorrect', manual_mark=True,
                     mark_box=[.08, .49, .12, .51])]
        p['runs'].append(dict(submission=i, revision=1, coordinate_space='template', results=rows,
                              registrations={'1':reg}, review_pages={'1':template}))
    return p


class ScanEdgeTests(unittest.TestCase):
    def test_fixed_origin_varied_extents(self):
        p = project((1,0,2,-3), (1,0,0,-1))
        match_student_sheets(p,'b',1,PAPER,crop_mm=[1,0],fixed_origin=True)
        for i, expected in enumerate(([1,0,2,-3], [1,0,0,-1])):
            frame = p['batch_print_frames']['b']['1'][str(i)]
            np.testing.assert_allclose(frame['crop_mm'],expected,atol=.05)
            self.check_points(frame['homography'])
        for size in (None, [180,270]):
            with self.assertRaises(ValueError):
                scan_edges(dict(pdf_mm=size), {}, PAPER,[0,0],fixed_origin=True)

    def check_points(self, matrix):
        for x in (.1, .5, .9):
            for y in (.1, .5, .9):
                actual = np.array(project_point(x, y, matrix))*PAPER
                np.testing.assert_allclose(actual, [3+189*x, 1.35+267.3*y], atol=.5)

    def test_physical_origin_must_be_known_even_when_pdf_size_and_registration_pass(self):
        for crop in ([0,0,0,0], [3,0,0,0], [0,0,3,0], [1.5,0,1.5,0], [5,0,0,0],
                     [0,3,0,0], [0,0,0,3], [0,-2,0,0]):
            with self.subTest(crop=crop):
                p = project(crop)
                self.assertEqual(p['submissions'][0]['pages'][0]['pdf_mm'], PAPER)
                if any(crop):
                    with self.assertRaisesRegex(ValueError, '原纸 001.*裁边补偿'):
                        print_plan(p, 'b', 1, require_calibration=False)
                    with self.assertRaisesRegex(ValueError, '裁边补偿'):
                        batch_frame(p, 'b', 1, PAPER)
                    match_student_sheets(p, 'b', 1, PAPER, crop_mm=crop)
                self.check_points(print_plan(p, 'b', 1, require_calibration=False)[0]['projection'])

    def test_left_three_mm_real_registration_and_pdf(self):
        p = project([3,0,0,0])
        img = np.full((1485, 1050, 3), 255, np.uint8)
        for row in range(22):
            for col in range(3):
                x,y = 60+320*col, 75+62*row
                cv2.putText(img, f'{row*3+col+1}. {row+13}+{col+6} =', (x,y),
                            cv2.FONT_HERSHEY_SIMPLEX, .65, (0,0,0), 2, cv2.LINE_AA)
                cv2.line(img, (x+165,y), (x+265,y), (0,0,0), 2)
        p['blank'][0].update(encode(img), pdf_mm=[210,297])
        sub, run = p['submissions'][0], p['runs'][0]
        page = sub['pages'][0]
        k = 300/25.4
        raw = cv2.warpAffine(img, np.array([[.18*k,0,0],[0,.18*k,1.35*k]]),
                             tuple(page['scan_px']), borderValue=(255,255,255))
        page['image'] = encode(raw)['image']
        questions = [dict(id=str(i),page=1,write_box=[x,.48,x+.05,.52]) for i,x in enumerate((.1,.5,.85))]
        aligned, reg = prepare_submission(p['blank'], sub, questions)[1]
        run['review_pages']['1'], run['registrations']['1'] = aligned, reg
        with self.assertRaisesRegex(ValueError, '裁边补偿'):
            student_projection(run, sub, 1, PAPER)
        match_student_sheets(p, 'b', 1, PAPER, crop_mm=[3,0,0,0])
        plan = print_plan(p, 'b', 1, require_calibration=False)
        self.check_points(plan[0]['projection'])
        with tempfile.TemporaryDirectory() as folder:
            path, _, _ = write_face_pdf(plan, 1, PAPER, [1,0], folder, [2,0,2,0])
            with fitz.open(path) as doc:
                self.assertFalse(doc[0].get_images())
                box = doc[0].get_drawings()[0]['rect']
                self.assertAlmostEqual((box.x0+box.x1)*.5*25.4/72, 3+18.9+1-2, delta=.5)

    def test_corner_marked_duplex_opposite_trims_and_edge_annotations(self):
        p = project([3,0,0,0])
        sub, run = p['submissions'][0], p['runs'][0]
        p['batches'][0]['duplex'] = True
        p['blank'].append(p['blank'][0].copy())
        sub['mapping'] = [1,2]
        sub['pages'].append(project([0,0,2,1])['submissions'][0]['pages'][0])
        run['results'].append(dict(run['results'][0], id='back', page=2))
        questions = []
        for side, left in ((1,3),(2,0)):
            im = np.full((1485,1050,3),255,np.uint8)
            for x in (25,970):
                for y in (25,1435):
                    cv2.rectangle(im,(x,y),(x+48,y+17),(0,0,0),-1)
            for j in range(22):
                for i in range(3):
                    x,y = 60+320*i,75+62*j
                    cv2.putText(im, f'{side}.{3*j+i+1} {j+11}+{i+7} =', (x,y),
                                cv2.FONT_HERSHEY_SIMPLEX,.6,(0,0,0),2,cv2.LINE_AA)
                    cv2.line(im,(x+170,y),(x+270,y),(0,0,0),2)
            p['blank'][side-1].update(encode(im),pdf_mm=[210,297])
            scan = sub['pages'][side-1]
            k = 300/25.4
            raw = cv2.warpAffine(im,np.array([[.18*k,0,(3-left)*k],[0,.18*k,1.35*k]]),
                                 tuple(scan['scan_px']),borderValue=(255,255,255))
            scan.update(encode(raw))
            a = .05 if side == 1 else .95
            run['results'][side-1]['mark_box'] = [a-.02,.90,a+.02,.94]
            questions.append(dict(id=run['results'][side-1]['id'],page=side,write_box=[a-.02,.9,a+.02,.94]))
        for side,(aligned,reg) in prepare_submission(p['blank'],sub,questions).items():
            run['review_pages'][str(side)],run['registrations'][str(side)] = aligned,reg
        with tempfile.TemporaryDirectory() as folder:
            for side,crop,x in ((1,[3,0,0,0],.05),(2,[0,0,2,1],.95)):
                match_student_sheets(p,'b',side,PAPER,crop_mm=crop)
                plan = print_plan(p,'b',side,require_calibration=False)
                self.check_points(plan[0]['projection'])
                path,_,_ = write_face_pdf(plan,side,PAPER,[0,0],folder)
                with fitz.open(path) as pdf:
                    box = pdf[0].get_drawings()[0]['rect']
                    self.assertTrue(pdf[0].rect.contains(box))
                    self.assertAlmostEqual((box.x0+box.x1)*.5*25.4/72,3+189*x,delta=.5)
                    self.assertAlmostEqual((box.y0+box.y1)*.5*25.4/72,1.35+267.3*.92,delta=.5)

    def test_mixed_batch_atomic_partial_and_replaced_page(self):
        p = project([3,0,0,0], [0,0,0,0])
        before = copy.deepcopy(p)
        with self.assertRaisesRegex(ValueError, '原纸 002'):
            match_student_sheets(p, 'b', 1, PAPER, crop_mm=[3,0,0,0])
        self.assertEqual(p, before)
        match_student_sheets(p, 'b', 1, PAPER, numbers='1', crop_mm=[3,0,0,0])
        self.assertEqual(p['runs'], before['runs'])
        for item in print_plan(p, 'b', 1, require_calibration=False):
            self.check_points(item['projection'])
        p['submissions'][0]['pages'][0]['image'] = p['blank'][0]['image']
        with self.assertRaisesRegex(ValueError, '原卷已更换'):
            print_plan(p, 'b', 1, require_calibration=False)
        self.assertEqual(len(print_plan(p, 'b', 1, require_calibration=False, sheet_numbers='2')), 1)

    def test_no_default_or_old_frame_bypass(self):
        p = project([3,0,0,0])
        p['blank'][0]['pdf_mm'] = PAPER
        p['card_mode'] = False
        with self.assertRaisesRegex(ValueError, '裁边补偿'):
            print_plan(p, 'b', 1, require_calibration=False)
        match_student_sheets(p, 'b', 1, PAPER, crop_mm=[3,0,0,0])
        frame = p['batch_print_frames']['b']['1']['0']
        del frame['crop_mm']
        for by_scan in (True, False):
            frame['student_scan'] = by_scan
            with self.assertRaisesRegex(ValueError, '裁边补偿'):
                print_plan(p, 'b', 1, require_calibration=False)
        for edges in ([0]*4, [3,0], [float('nan'),0,0,0], [10,0,-7,0]):
            with self.assertRaises(ValueError):
                scan_edges({'pdf_mm': PAPER}, {'scan_mm':[192,270]}, PAPER, edges)
        reg = p['runs'][0]['registrations']['1']
        reg['matrix'] = [[-10,0,2200],[0,-10,3000]]
        with self.assertRaisesRegex(ValueError, '定位异常'):
            match_student_sheets(p, 'b', 1, PAPER, crop_mm=[3,0,0,0])

    def test_unknown_physical_size_requires_confirmation_and_matching_aspect(self):
        p = project([3,0,0,0])
        scan = p['submissions'][0]['pages'][0]
        reg = p['runs'][0]['registrations']['1']
        del scan['scan_mm'], scan['scan_dpi'], reg['scan_mm']
        with self.assertRaisesRegex(ValueError, '缺少实扫纸幅'):
            print_plan(p, 'b', 1, require_calibration=False)
        with self.assertRaisesRegex(ValueError, '比例不符'):
            match_student_sheets(p, 'b', 1, PAPER, crop_mm=[0,0,0,0])
        match_student_sheets(p, 'b', 1, PAPER, crop_mm=[3,0,0,0])
        self.check_points(print_plan(p, 'b', 1, require_calibration=False)[0]['projection'])

    def test_duplex_back_crop_blocks_spooling_then_survives_save(self):
        from core.project_store import load_project, write_project
        from server.session import WorkspaceSession
        from server.review_print_ops import paper_setup, run_duplex_pdf
        with tempfile.TemporaryDirectory() as folder:
            session = WorkspaceSession(folder)
            p = session.project
            p.update(project([0,0,0,0]))
            back = project([3,0,0,0])
            p['batches'][0]['duplex'] = True
            p['blank'].append(p['blank'][0].copy())
            sub, run = p['submissions'][0], p['runs'][0]
            sub['mapping'] = [2,1]
            sub['pages'].insert(0, back['submissions'][0]['pages'][0])
            run['registrations']['2'] = back['runs'][0]['registrations']['1']
            run['review_pages']['2'] = p['blank'][1]
            run['results'].append(dict(run['results'][0], id='back', page=2))
            with patch('server.review_print_ops.print_pdf') as printer, patch('core.paper_setup.combine') as combine:
                with self.assertRaisesRegex(ValueError, '裁边补偿'):
                    run_duplex_pdf(session, batch_id='b', action='print')
                combine.assert_not_called()
                printer.assert_not_called()
            with patch('server.review_print_ops._checkpoint'), patch.object(session, 'state_summary'):
                result = paper_setup(session, 'student', 2, None, 'b', crop_mm=[3,0,0,0], numbers='1')
            self.assertTrue(all(f['ready'] for f in result['print']['faces']))
            self.assertNotIn('1', p['batch_print_frames']['b'])
            path = Path(folder) / 'sample.gradedesk.json'
            write_project(path, p)
            self.check_points(print_plan(load_project(path), 'b', 2, require_calibration=False)[0]['projection'])

    def test_proof_uses_selected_scan_and_crop_without_printer_command_shift(self):
        from server.session import WorkspaceSession
        from server.review_print_ops import first_sheet_proof
        with tempfile.TemporaryDirectory() as folder:
            session = WorkspaceSession(folder)
            p = session.project = project([0,0,0,0], [3,0,0,0])
            match_student_sheets(p, 'b', 1, PAPER, numbers='2', crop_mm=[3,0,0,0])
            with patch('server.review_print_ops.saved_calibration', return_value=[2,3,2,3]), \
                    patch('server.review_print_ops.print_pdf') as printer:
                proof = first_sheet_proof(session, 'b', 1, '', True)
                printer.assert_not_called()
            self.assertEqual(proof['sheet_no'], 2)
            self.assertTrue(proof['calibrated'])
            self.assertEqual(proof['crop_mm'], [3,0,0,0])
            self.assertFalse(p.get('print_jobs'))
            rgb = cv2.imdecode(np.frombuffer(base64.b64decode(proof['image']), np.uint8), cv2.IMREAD_COLOR)
            ys,xs = np.where((rgb[:,:,2] > 220) & (rgb[:,:,1] < 80))
            self.assertAlmostEqual(xs.mean()/rgb.shape[1]*195, 3+18.9, delta=.5)
            self.assertAlmostEqual(ys.mean()/rgb.shape[0]*270, 135, delta=.5)

    def test_proof_checks_command_bounds_even_when_paper_position_is_inside(self):
        from core.print_output import proof_png
        p = project([0,0,0,0])
        item = print_plan(p,'b',1,require_calibration=False)[0]
        with self.assertRaisesRegex(ValueError,'超出纸面'):
            proof_png(item,1,PAPER,[0,0],[24,0,24,0],[0]*4)
