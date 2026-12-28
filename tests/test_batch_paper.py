"""纯合成纸幅、印刷变换与题区，不读取外部图像或设备。"""
from copy import deepcopy
import json
import unittest

import numpy as np

from core.batch_paper import batch_master, master_projection
from core.print_reframe import project_point, student_projection


PAPER = [195,270]
SOURCE = [2100,2970]


def add(project, size=PAPER, shift=(0,0), *, bid='a'):
    # 模板为 A4，印刷时缩为 90%，居中到 16K。shift 是印刷图相对扫描左上的偏移。
    index = len(project['submissions'])
    w,h = size
    sw,sh = round(w*10),round(h*10)
    reg = dict(alignment_checked=True, accepted=True, mode='clean_affine',
               source_size=SOURCE[:], target_size=[sw,sh], inliers=47, heldout_p95_px=1.,
               matrix=[[.09*sw/w,0,(3+shift[0])*sw/w],
                       [0,.09*sh/h,(1.35+shift[1])*sh/h]])
    sheet = dict(batch_id=bid,id=str(index),mapping=[1],pages=[dict(pdf_mm=list(size))])
    run = dict(submission=index, revision=2, coordinate_space='template',
               registrations={'1':reg}, review_pages={'1':{'image_ref':'synthetic'}},
               results=[dict(page=1,id='q',manual_mark=True,mark_box=[.2,.4,.3,.5])])
    project['submissions'].append(sheet)
    project['runs'].append(run)
    return run,sheet


def stack(count=5):
    project = dict(revision=2, submissions=[], runs=[],
                   questions=[dict(id='q',page=1,write_box=[.1,.13,.9,.92])])
    for _ in range(count):
        add(project)
    return project


def master(project):
    return batch_master(project,'a',1,PAPER)


class BatchPaper(unittest.TestCase):
    def check_print(self, matrix, shift=(0,0), tolerance=.001):
        self.assertIsNotNone(matrix)
        for x,y in ((.1,.12),(.5,.5),(.88,.92)):
            expected = np.array([3+189*x,1.35+267.3*y])+shift
            actual = np.asarray(project_point(x,y,matrix))*PAPER
            np.testing.assert_allclose(actual, expected, atol=tolerance)

    def test_old_stack_pdf_and_shortened_second_scan(self):
        p = stack(1)
        run,sheet = add(p,[193.865,270.446],[-1.135,.25])
        for _ in range(4):
            add(p)
        before = deepcopy(p)
        with self.assertRaises(ValueError):
            student_projection(run,sheet,1,PAPER)
        m = json.loads(json.dumps(master(p)))
        self.assertEqual(m['count'],5)
        self.assertEqual(m['paper_mm'],PAPER)
        self.assertEqual(m['mean_mm'],PAPER)
        self.check_print(master_projection(m,run,sheet,1,PAPER))
        self.assertEqual(p,before)
        self.assertNotIn('image_ref',str(m))

    def test_nearest_ten_in_mm_before_normalizing(self):
        p = stack(0)
        for d in reversed(range(13)):
            add(p,[195+d*.04,270-d*.03],[d*.05,-d*.02])
        m = master(p)
        self.assertEqual(m['count'],10)
        np.testing.assert_allclose(m['mean_mm'],[195.18,269.865])
        for x,y in ((0,0),(.75,.82)):
            actual = project_point(x,y,m['projection'])
            np.testing.assert_allclose(np.array(actual)*m['mean_mm'],[3.225+189*x,1.26+267.3*y],atol=.001)

    def test_same_size_wrong_print_does_not_bias_consensus(self):
        p = stack()
        run,sheet = add(p,shift=(8,0))
        m = master(p)
        self.assertEqual(m['count'],5)
        self.check_print(m['projection'])
        self.assertIsNone(master_projection(m,run,sheet,1,PAPER))
        for _ in range(4):
            add(p,shift=(8,0))
        self.assertIsNone(master(p))
        p = stack()
        for _ in range(5):
            add(p,shift=(3,0))
        self.assertIsNone(master(p))

    def test_registered_synthetic_sheets(self):
        import cv2
        from core.geometry import encode
        from core.scan_alignment import prepare_submission

        image = np.full((1485,1050,3),255,np.uint8)
        for row in range(22):
            for col in range(3):
                x,y = 60+320*col,75+62*row
                cv2.putText(image,f'{row*3+col+1}. {row+13}+{col+6} =',(x,y),
                            0,.65,(0,0,0),2,cv2.LINE_AA)
                cv2.line(image,(x+165,y),(x+265,y),(0,0,0),2)
        p = stack(0)
        p['blank'] = [dict(encode(image),pdf_mm=[210,297])]
        for w,h,left in [(195,270,0),(193.865,270.446,1.135),(194.9,270,.1),
                         (195,270.1,0),(194.8,269.9,.2),(195,269.9,0),(183,270,12)]:
            run,sheet = add(p,[w,h])
            # 模板每毫米 5 像素，扫描每毫米 6 像素。独立合成各张原图，再跑实际配准。
            raw = cv2.warpAffine(image,np.array([[1.08,0,(3-left)*6],[0,1.08,1.35*6]]),
                                 (round(w*6),round(h*6)),borderValue=(255,255,255))
            sheet['pages'][0] = dict(encode(raw),pdf_mm=[w,h])
            aligned,reg = prepare_submission(p['blank'],sheet,p['questions'])[1]
            run['registrations']['1'] = reg
            run['review_pages']['1'] = aligned
        m = master(p)
        self.assertEqual(m['count'],5)
        np.testing.assert_allclose(m['mean_mm'],[194.94,269.98])
        for run,sheet in zip(p['runs'],p['submissions']):
            self.check_print(master_projection(m,run,sheet,1,PAPER),tolerance=.25)

    def test_only_current_students_in_this_batch(self):
        p = stack(4)
        add(p,bid='b')
        add(p)[1]['excluded'] = True
        add(p)[1]['teacher_scored'] = True
        add(p)[0]['revision'] = 1
        add(p)[0]['comparison_only'] = True
        run,sheet = add(p)
        p['runs'].append(dict(run,review_pages={}))
        self.assertIsNone(master(p))
        add(p)
        self.assertEqual(master(p)['count'],5)

    def test_reverse_mapping_and_coordinate_spaces(self):
        p = stack()
        for run,sheet in zip(p['runs'],p['submissions']):
            sheet['mapping'] = [2,1]
            sheet['pages'].insert(0,dict(pdf_mm=PAPER[:]))
            run['review_pages']['2'] = dict(image_ref='back')
            back = deepcopy(run['registrations']['1'])
            back['matrix'][0][2] += 8
            run['registrations']['2'] = back
        self.check_print(master(p)['projection'])
        m = batch_master(p,'a',2,PAPER)
        self.check_print(master_projection(m,run,sheet,2,PAPER),(.8,0))
        self.assertIsNone(master_projection(m,run,sheet,1,PAPER))
        self.assertIsNone(master_projection(m,run,sheet,2,[210,297]))
        self.assertIsNone(master_projection(m,run,dict(sheet,batch_id='b'),2,PAPER))
        self.assertIsNone(master_projection(m,dict(run,revision=1),sheet,2,PAPER))

    def test_explicit_crop_manual_frame_and_old_paper_space_take_priority(self):
        p = stack()
        for frame in (dict(student_scan=True,crop_mm=[1,0,0,0]),dict(homography=np.eye(3).tolist())):
            run,sheet = add(p)
            p.setdefault('batch_print_frames',{}).setdefault('a',{}).setdefault('1',{})[sheet['id']] = frame
            m = master(p)
            self.assertEqual(m['count'],5)
            self.assertIsNone(master_projection(m,run,sheet,1,PAPER))
        run,sheet = add(p)
        run['registrations']['1']['print_frame'] = {'paper_mm':PAPER}
        self.assertIsNone(master_projection(master(p),run,sheet,1,PAPER))

    def test_no_inference_on_bad_scan_or_no_measurement(self):
        p = stack()
        for change in (dict(suspect_feed=True),dict(scan_policy='verify'),dict(hanvon_paper_check=True),
                       dict(scan_px=[1950,2700],scan_policy='normal'),dict(scan_mm=[192,270]),
                       dict(pdf_mm=None),dict(scan_px=[1900,2700],scan_dpi=254),
                       dict(scan_mm=[195,270],scan_px=[1950,2700],scan_dpi=300)):
            with self.subTest(change=change):
                run,sheet = add(p)
                sheet['pages'][0].update(change)
                self.assertIsNone(master_projection(master(p),run,sheet,1,PAPER))
        for size in ([210,297],[195,410]):
            run,sheet = add(p,size)
            self.assertIsNone(master_projection(master(p),run,sheet,1,PAPER))
        self.assertEqual(master(p)['count'],5)

    def test_large_crop_needs_intact_question_areas_and_same_print_scale(self):
        p = stack()
        for shift in ((-12,0),(-5,-2),(0,0)):
            run,sheet = add(p,[183,264],shift)
            self.check_print(master_projection(master(p),run,sheet,1,PAPER))
        # 裁边卷不能参与母版均值。扫描图缩放到短画幅的异版也不能复用。
        self.assertEqual(master(p)['count'],5)
        run['registrations']['1']['matrix'][0][0] *= 183/195
        self.assertIsNone(master_projection(master(p),run,sheet,1,PAPER))
        run,sheet = add(p,[183,264],(-12,0))
        p['questions'][0]['number_bbox'] = [.02,.2,.04,.22]
        self.assertIsNone(master_projection(master(p),run,sheet,1,PAPER))

    def test_pdf_native_size_optional(self):
        p = stack()
        run,sheet = add(p,[193.865,270.446],(-1.,.1))
        sheet['pages'][0]['native_size'] = [193.865*72/25.4,270.446*72/25.4]
        self.check_print(master_projection(master(p),run,sheet,1,PAPER))

    def test_legacy_affine_and_feeder_measurement_have_priority_over_requested_canvas(self):
        p = stack()
        run,sheet = add(p,[193.9,270.4],[-1.1,.2])
        reg = run['registrations']['1']
        reg['template_size'] = reg.pop('source_size')
        reg['scan_size'] = reg.pop('target_size')
        sheet['pages'][0].update(scan_px=reg['scan_size'],scan_dpi=254,scan_policy='normal',pdf_mm=PAPER)
        self.check_print(master_projection(master(p),run,sheet,1,PAPER))
        reg['scan_mm'] = PAPER
        self.assertIsNone(master_projection(master(p),run,sheet,1,PAPER))

    def test_missing_questions_bad_or_absent_registration(self):
        p = stack()
        for bad in (dict(mode='ai_local'),dict(accepted=False),dict(alignment_checked=False),
                    dict(inliers=2),dict(heldout_p95_px=25),dict(verified_questions=[]),
                    dict(homography=[[1,0,0],[0,1,0],[-1,0,1]]),dict(matrix=[[np.nan,0,0],[0,1,0]]),
                    dict(matrix=[[.89,0,30],[0,.9,13.5]]),dict(source_size=[0,2970]),
                    dict(feed_bands=[[0,1],[[0,0],[1,1]]])):
            with self.subTest(bad=bad):
                run,sheet = add(p)
                run['registrations']['1'].update(bad)
                self.assertIsNone(master_projection(master(p),run,sheet,1,PAPER))
        for change in (dict(review_pages={}),dict(results=[]),dict(registrations={}),dict(coordinate_space='scan')):
            run,sheet = add(p)
            run.update(change)
            self.assertIsNone(master_projection(master(p),run,sheet,1,PAPER))
        self.assertEqual(master(p)['count'],5)

    def test_crop_that_loses_a_question_is_rejected(self):
        p = stack()
        p['questions'][0]['number_bbox'] = [.01,0,.07,.05]
        run,sheet = add(p,[195,268],(0,-2))
        self.assertIsNone(master_projection(master(p),run,sheet,1,PAPER))

    def test_feed_and_local_corrections_precede_homography(self):
        p = stack()
        for run in p['runs']:
            reg = run['registrations']['1']
            reg.update(homography=reg.pop('matrix')+[[0,0,1]],
                       print_offset_grid=[[[2,0]]*3]*3,
                       feed_bands=[[0,1],[[0,3,0,0]]*2])
        m = master(p)
        self.check_print(m['projection'],(.18,.27))
        run,sheet = add(p)
        run['registrations']['1']['feed_bands'] = [[0,.5,1],[[0,0,0,0],[0,100,0,0],[0,0,0,0]]]
        self.assertIsNone(master_projection(m,run,sheet,1,PAPER))
