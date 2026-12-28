"""合成已批结果。只检查定位、快刷和本地 PDF 笔画，不访问设备和模型。"""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import fitz
import numpy as np

from core.auto_review import grade_with_review
from core.geometry import encode
from core.layout import output_issue, place_mark
from core.marks import output_rows, review_symbol
from core.print_output import write_face_pdf
from core.project_store import load_project
from core.review_position import restore_reliable_positions
from server.question_batch import synced_row
from server.review_print_ops import (_face_plan_for_batch, get_review_run, get_review_state,
                                     restore_review_item, update_review_item)
from server.session import WorkspaceSession

PAPER = [195,270]


def center(box):
    return (np.array(box[:2])+box[2:])/2


class MarkCenter(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory()))
        self.session = WorkspaceSession(self.path)
        self.enterContext(patch('server.review_print_ops._checkpoint'))
        self.enterContext(patch.object(self.session,'state_summary',return_value={}))
        self.q = dict(id='q',page=1,label='1',type='填空',answer='12',confirmed=True,
                      layout_confirmed=True,write_box=[.2,.2,.6,.4],bbox=[.1,.1,.85,.55])
        self.row = dict(id='q',page=1,verdict='incorrect',transcription='13',uncertain=False,
                        reviewed=False,position_pending=True,geometry_review=True,mark_box=None)
        self.reg = dict(accepted=True,alignment_checked=True)
        page = dict(encode(np.full((270,195,3),255,np.uint8)),pdf_mm=PAPER)
        self.run_data = dict(submission=0,revision=1,coordinate_space='template',
                             registrations={'1':self.reg},review_pages={'1':page},results=[self.row],
                             auto_review_summary={'remaining':1})
        self.session.project.update(revision=1,settings=dict(paper=PAPER),questions=[self.q],
            blank=[page],batches=[dict(id='b',name='test')],runs=[self.run_data],
            submissions=[dict(batch_id='b',id='s',name='001',mapping=[1],pages=[page])])

    def restore(self):
        restore_reliable_positions(self.run_data,[self.q],PAPER)

    def test_legacy_project_uses_calibrated_physical_size_for_center(self):
        for size in ([210,297], [297,210], [176,250], [215.9,279.4], [195,270]):
            with self.subTest(paper=size):
                run = deepcopy(self.run_data)
                run['registrations']['1']['print_frame'] = dict(
                    matrix=[[1,0,0],[0,1,0]], source_size=[500,700], target_size=[500,700],
                    paper_mm=size)
                restore_reliable_positions(run, [self.q])
                x, y, u, v = run['results'][0]['mark_box']
                np.testing.assert_allclose([(u-x)*size[0], (v-y)*size[1]], [5.6,5.5])
                np.testing.assert_allclose([(x+u)/2, (y+v)/2], [.4,.3])

    def test_unusable_calibration_size_does_not_clear_position_review(self):
        for size in ([210], [0,297], ['210',297], None, [210,float('nan')]):
            run = deepcopy(self.run_data)
            run['registrations']['1']['print_frame'] = dict(
                matrix=[[1,0,0],[0,1,0]], source_size=[500,700], target_size=[500,700],
                paper_mm=size)
            restore_reliable_positions(run, [self.q])
            self.assertIsNone(run['results'][0]['mark_box'])
            self.assertTrue(run['results'][0]['position_pending'])

    def test_wide_and_choice_use_write_center_only_when_position_is_uncertain(self):
        for verdict in ('incorrect','correct','partial'):
            q = dict(self.q,choice_slot_box=[.21,.24,.28,.29])
            row = dict(self.row,verdict=verdict)
            place_mark(row,q,PAPER)
            self.assertIsNone(output_issue(row))
            np.testing.assert_allclose(center(row['mark_box']),[.4,.3])
            for opts in ({},dict(wrong='cross',wrong_pct=180,check_pct=125),dict(sizing='fixed')):
                symbol = review_symbol(row,q,opts,PAPER)
                out, = output_rows([row],dict(questions=[q]),opts,PAPER)
                self.assertEqual(out['_display_box'],symbol['box'])
                np.testing.assert_allclose(center(symbol['box']),[.4,.3])
        self.row.update(ink_bbox=[.21,.22,.26,.25],mark_box=[.215,.226,.255,.244])
        before = self.row['mark_box'][:]
        self.restore()
        self.assertEqual(before,self.row['mark_box'])
        self.assertIsNone(output_issue(self.row))

    def test_open_grade_and_sync_apply_frame_once(self):
        self.reg['print_frame'] = dict(source_size=[1000,1000],target_size=[1000,1000],
            matrix=[[.8,0,50],[0,.8,50]],paper_mm=PAPER)
        for old in ({}, dict(template_mark_fallback=True,geometry_review=False,position_pending=False,
                             mark_box=[.44,.27,.47,.31])):
            self.row.update(old)
            path = self.path/'synthetic.json'
            path.write_text(json.dumps(dict(self.session.project,version=1)),encoding='utf8')
            saved = path.read_bytes()
            reopened = load_project(path)['runs'][0]
            self.assertEqual(saved,path.read_bytes())
            with patch('core.auto_review._grade_run',return_value=deepcopy(self.run_data)):
                new = grade_with_review({},[self.q],[],{},PAPER,None)
            for run in (new,reopened):
                item, = run['results']
                self.assertIsNone(output_issue(item))
                self.assertFalse(item['reviewed'])
                self.assertEqual(run['auto_review_summary']['remaining'],0)
                np.testing.assert_allclose(center(item['mark_box']),[.37,.29])
                before = deepcopy(item)
                restore_reliable_positions(run,[self.q],PAPER)
                self.assertEqual(before,item)
                moved = dict(self.q,write_box=[.4,.5,.8,.6],region_version=1)
                project = dict(self.session.project,questions=[moved])
                synced = synced_row(project,run,item,moved)
                np.testing.assert_allclose(center(synced['mark_box']),[.53,.49])

    def test_fast_grade_and_undo_for_handwritten_card(self):
        self.session.project['card_mode'] = True
        self.row.update(verdict='needs_review',uncertain=True,transcription='',review_sample='synthetic')
        before = deepcopy(self.row)
        for verdict in ('correct','partial','incorrect'):
            pending, = get_review_state(self.session)['issues']
            result = update_review_item(self.session,0,'q',dict(verdict=verdict,reviewed=True,
                is_blank=False,review_token=pending['review_token']))
            self.assertTrue(self.row['reviewed'])
            self.assertFalse(self.row.get('manual_mark'))
            self.assertEqual(result['review']['total_issues'],0)
            np.testing.assert_allclose(center(result['run']['items'][0]['symbol']['box']),[.4,.3])
            restore_review_item(self.session,0,'q',result['before'])
            self.assertEqual(self.row,before)
        manual = [.26,.26,.31,.30]
        update_review_item(self.session,0,'q',dict(verdict='correct',mark_box=manual))
        update_review_item(self.session,0,'q',dict(verdict='incorrect'))
        self.restore()
        self.assertEqual(self.row['mark_box'],manual)

    def test_same_cross_in_preview_and_pdf(self):
        self.restore()
        self.session.mark_options = dict(wrong='cross',wrong_pct=155)
        item = get_review_run(self.session,0)['items'][0]
        plan = _face_plan_for_batch(self.session,'b',1)
        self.assertEqual(plan[0]['rows'][0]['_display_box'],item['symbol']['box'])
        path,_,_ = write_face_pdf(plan,1,PAPER,[0,0],self.path)
        with fitz.open(path) as doc:
            lines = [d['items'][0] for d in doc[0].get_drawings()]
            self.assertEqual(len(lines),2)
            for line,expected in zip(lines,item['symbol']['paths']):
                points = np.array([list(line[1]),list(line[2])])*25.4/72
                np.testing.assert_allclose(points,expected,atol=.001)
                np.testing.assert_allclose(points.mean(axis=0)/PAPER,[.4,.3],atol=1e-5)

    def test_teacher_verdict_without_ink_displaces_unverified_placeholder(self):
        self.row.update(verdict='needs_review',mark_box=[.22,.24,.24,.26],position_pending=False,
                        geometry_review=False,uncertain=True,auto_review='conflict')
        update_review_item(self.session,0,'q',dict(verdict='partial',is_blank=False))
        self.assertTrue(self.row['reviewed'])
        np.testing.assert_allclose(center(self.row['mark_box']),[.4,.3])

    def test_old_missing_box_without_flags_and_manual_override(self):
        for key in ('mark_box','geometry_review','position_pending'):
            del self.row[key]
        self.restore()
        np.testing.assert_allclose(center(self.row['mark_box']),[.4,.3])
        manual = [.24,.25,.29,.27]
        update_review_item(self.session,0,'q',dict(mark_box=manual,confirm_position=True))
        self.restore()
        self.assertNotIn('template_mark_fallback',self.row)
        self.assertEqual(self.row['mark_box'],manual)
        moved = dict(self.q,write_box=[.4,.5,.8,.6],region_version=1)
        project = dict(self.session.project,questions=[moved])
        self.assertEqual(synced_row(project,self.run_data,self.row,moved)['mark_box'],manual)

    def test_no_bypass_for_unsafe_pages_grade_holds_or_missing_boxes(self):
        for changes in (dict(accepted=False),dict(alignment_checked=False),dict(mode='ai_local'),
                        dict(paper_frame_warning='unsafe'),dict(print_frame={'matrix':[]})):
            run = dict(self.run_data,registrations={'1':dict(self.reg,**changes)})
            restore_reliable_positions(run,[self.q],PAPER)
            self.assertTrue(output_issue(self.row))
        for changes in (dict(write_box=None),dict(write_box=[0,0,0,0]),dict(page=2),
                        dict(native_multi_review=True),dict(needs_context=True),dict(card_number_pending=True),
                        dict(omr_boxes=[[.21,.31,.24,.34],[.25,.31,.28,.34]])):
            restore_reliable_positions(self.run_data,[dict(self.q,**changes)],PAPER)
            self.assertTrue(output_issue(self.row))
        for field in ('manual_mark','teacher_position','model_request_failed','crop_suspect','region_stale',
                      'answer_stale','incomplete_review_hold','source_location_conflict','uncertain',
                      'transcription_needs_verdict','comparison_hold'):
            row = dict(self.row,**{field:True})
            restore_reliable_positions(dict(self.run_data,results=[row]),[self.q],PAPER)
            self.assertTrue(output_issue(row),field)
        for state in ('missing','conflict','uncertain'):
            for initial in (False,True):
                row = dict(self.row)
                if initial:
                    place_mark(row,self.q,PAPER)
                run = dict(self.run_data,results=[row],dual_review=dict(items={'q':dict(state=state)}))
                restore_reliable_positions(run,[self.q],PAPER)
                self.assertTrue(output_issue(row),state)
