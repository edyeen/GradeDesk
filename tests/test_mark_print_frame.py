"""批注样式以各面复核图为基准，换印纸面时只应用剩余投影。"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import fitz
import numpy as np

from core.digital import export
from core.geometry import encode
from core.marks import output_rows, review_symbol
from core.print_output import write_face_pdf
from core.print_reframe import page_key
from server.review_print_ops import (_enrich_row, _face_plan_for_batch, get_review_run,
                                     restore_review_item, update_review_item)


PAPER = [195, 270]
STYLE = dict(placement='write_center', sizing='write')
WRITING = [.2, .2, .6, .4]
MAPPED = [.21, .21, .53, .37]


def frame(scale, shift):
    return dict(matrix=[[scale, 0, shift], [0, scale, shift]],
                source_size=[1000, 1000], target_size=[1000, 1000], paper_mm=PAPER)


class MarkPrintFrame(unittest.TestCase):
    def setUp(self):
        page = dict(encode(np.full((270, 195, 3), 255, np.uint8)), pdf_mm=PAPER)
        self.q = dict(id='A', page=1, write_box=WRITING, bbox=[.1, .1, .8, .5])
        self.row = dict(id='A', page=1, verdict='incorrect', reviewed=True,
                        mark_box=[.32, .44, .38, .48], check_style='轻快勾')
        self.run_data = dict(submission=0, revision=1, coordinate_space='template',
                             registrations={'1': dict(print_frame=frame(.8, 50)), '2': {}},
                             review_pages={'1': page, '2': page},
                             results=[self.row, dict(self.row, id='B', page=2)])
        self.project = dict(settings=dict(paper=PAPER), revision=1, blank=[page, page],
                            questions=[self.q, dict(self.q, id='B', page=2)], runs=[self.run_data],
                            submissions=[dict(batch_id='b', id='s', name='001', pages=[page, page], mapping=[2, 1])])
        self.session = SimpleNamespace(project=self.project, mark_options=STYLE)

    def check_boxes(self, expected, opts=STYLE):
        symbol = review_symbol(self.row, self.q, opts, PAPER, run=self.run_data)
        rows = output_rows([self.row], self.project, opts, PAPER, run=self.run_data)
        np.testing.assert_allclose(symbol['box'], expected)
        self.assertEqual(symbol['box'], rows[0]['_display_box'])
        again = output_rows(rows, self.project, opts, PAPER, run=self.run_data)
        self.assertEqual(again, rows)

    def test_review_output_and_sizes_use_same_paper(self):
        before = deepcopy(self.project)
        item = _enrich_row(self.session, self.run_data, self.row, self.q, None)
        np.testing.assert_allclose(item['target_box'], MAPPED)
        np.testing.assert_allclose(item['symbol']['box'], MAPPED)
        self.check_boxes(MAPPED)
        self.check_boxes([.13, .13, .69, .45], dict(placement='question_center', sizing='question'))
        self.check_boxes([.37, .29, .69, .45], dict(placement='question_br', sizing='write'))
        self.check_boxes([.53-6/195, .37-4.5/270, .53, .37], dict(placement='write_br', sizing='fixed'))
        self.assertEqual(self.project, before)

    def test_manual_positions_and_defaults_are_already_on_paper(self):
        self.check_boxes(self.row['mark_box'], {})
        for key in ('teacher_position', 'manual_mark'):
            self.row[key] = True
            self.check_boxes(self.row['mark_box'], dict(placement='question_br'))
            self.check_boxes([.19, .38, .51, .54])  # 手调中心不变，只匹配映射后的宽高
            self.row.pop(key)
        self.row['position_pending'] = True
        self.assertIsNone(review_symbol(self.row, self.q, STYLE, PAPER, run=self.run_data))

    def prepare_drag(self):
        self.session._lock = RLock()
        self.session.checkpoint = lambda: None
        self.session.state_summary = lambda: {}
        for name in ('record_journal', '_journal_summary'):
            mock = patch('server.review_print_ops.' + name, return_value=[])
            mock.start()
            self.addCleanup(mock.stop)

    def drag(self, dx, dy):
        item = get_review_run(self.session, 0)['items'][0]
        start = item['symbol']['box']
        target = [v+d for v,d in zip(start, (dx,dy,dx,dy))]
        response = update_review_item(self.session, 0, 'A', dict(
            action='drag', review_token=item['review_token'], confirm_position=True,
            drag_from=start, mark_box=target))
        saved = response['run']['items'][0]
        self.assertEqual(item['verdict'], saved['verdict'])
        np.testing.assert_allclose(saved['symbol']['box'], target, atol=1e-5)
        output = output_rows([self.row], self.project, self.session.mark_options, PAPER, run=self.run_data)
        self.assertEqual(output[0]['_display_box'], saved['symbol']['box'])
        return response

    def test_drag_styled_marks_twice_then_undo(self):
        self.prepare_drag()
        original = deepcopy(self.row)
        for verdict, options in [
            ('incorrect', dict(wrong='circle', wrong_pct=170, placement='write_center')),
            ('incorrect', dict(wrong='cross', wrong_pct=150, placement='question_br')),
            ('correct', dict(check_pct=75, placement='write_br')),
            ('partial', dict(check_pct=180, placement='question_center', sizing='fixed')),
            ('incorrect', dict(wrong='cross', wrong_pct=65, placement='write_center', sizing='write')),
            ('incorrect', dict(wrong='circle', wrong_pct=120, placement='write_br', sizing='question')),
            ('partial', dict(check_pct=140)),
        ]:
            with self.subTest(verdict=verdict, options=options):
                self.row.clear()
                self.row.update(original, verdict=verdict)
                self.session.mark_options = options
                first = self.drag(.047, .063)
                self.assertTrue(self.row['manual_mark'])
                second = self.drag(-.019, .024)
                undone = restore_review_item(self.session, 0, 'A', second['before'])
                self.assertEqual(undone['run']['items'][0]['symbol'], first['run']['items'][0]['symbol'])
                restore_review_item(self.session, 0, 'A', first['before'])
                self.assertNotIn('manual_mark', self.row)
                self.assertEqual(self.row['mark_box'], original['mark_box'])

    def test_fixed_circle_can_move_to_edge_even_when_old_answer_box_is_wide(self):
        self.prepare_drag()
        self.row['mark_box'] = [.1, .35, .9, .55]
        self.session.mark_options = dict(wrong='circle', sizing='fixed', placement='write_center')
        self.drag(-.33, .04)
        self.drag(.04, -.03)

    def test_manual_cross_keeps_custom_dimensions(self):
        self.prepare_drag()
        self.row.update(manual_cross_size=True, manual_mark=True)
        self.session.mark_options = dict(wrong='cross', placement='write_br', wrong_pct=175)
        self.drag(-.1, .05)
        np.testing.assert_allclose(self.row['mark_box'], [.22,.49,.28,.53])

    def test_saved_drag_matches_digital_page_and_print_overlay(self):
        self.prepare_drag()
        self.session.mark_options = dict(wrong='circle', sizing='write', wrong_pct=120, placement='write_br')
        self.drag(.09, .06)
        saved = self.drag(.03, -.02)['run']['items'][0]['symbol']['box']
        with TemporaryDirectory() as folder:
            dest = Path(folder)/'review.pdf'
            export(self.project, 'b', PAPER, dest, marks=self.session.mark_options)
            with fitz.open(dest) as doc:
                self.check_pdf(doc[1], saved)
            plan = _face_plan_for_batch(self.session, 'b', 1)
            path, _, _ = write_face_pdf(plan, 1, PAPER, [0,0], folder)
            with fitz.open(path) as doc:
                self.check_pdf(doc[0], saved)

    def test_drag_rejects_changed_style_and_preserves_legacy_coordinates(self):
        self.prepare_drag()
        item = get_review_run(self.session, 0)['items'][0]
        original = deepcopy(self.row)
        self.session.mark_options = dict(placement='question_br', wrong_pct=150)
        payload = dict(action='drag', confirm_position=True, mark_box=[.5,.4,.6,.5],
                       review_token=item['review_token'])
        with self.assertRaisesRegex(ValueError, '样式或位置已变化'):
            update_review_item(self.session, 0, 'A', dict(payload, drag_from=item['symbol']['box']))
        self.assertEqual(self.row, original)
        update_review_item(self.session, 0, 'A', payload)
        self.assertEqual(self.row['mark_box'], payload['mark_box'])

    def test_ink_fallback_and_revised_answer_are_mapped_once(self):
        self.q.pop('write_box')
        self.row['ink_bbox'] = WRITING
        self.check_boxes(MAPPED)
        self.row.update(ink_bbox=MAPPED, final_answer_bbox=MAPPED)
        self.check_boxes(MAPPED)

    def test_resolved_tf_ink_fallback_is_already_on_paper(self):
        from core.tf_reader import fuse_tf_readings
        self.q.pop('write_box')
        self.q.update(label='1', answer='F', type='判断题', choice_slot_box=[.34, .4, .49, .45])
        ink = dict(ink_state='ink', ink_bbox=[.38, .406, .433, .442])
        reading = dict(confidence='high', letter='T', horizontal_bar_count=1, bar_side='both_sides')
        self.row = fuse_tf_readings(self.q, ink, reading, {}, None, None, None, None, False,
                                    PAPER, frame=self.run_data['registrations']['1']['print_frame'])
        self.assertEqual(self.row['tf_status'], 'resolved')
        self.assertNotIn('final_answer_bbox', self.row)
        self.check_boxes([.354, .3748, .3964, .4036])
        self.q['write_box'] = WRITING
        self.check_boxes(MAPPED)

    def test_each_side_uses_its_own_frame_or_original_coordinates(self):
        rows = self.run_data['results']
        plain = output_rows(rows, self.project, STYLE, PAPER)
        mixed = output_rows(rows, self.project, STYLE, PAPER, run=self.run_data)
        np.testing.assert_allclose(plain[0]['_display_box'], WRITING)
        np.testing.assert_allclose(mixed[0]['_display_box'], MAPPED)
        self.assertEqual(mixed[1], plain[1])
        self.run_data['registrations']['2']['print_frame'] = frame(.6, 100)
        self.run_data['registrations']['2']['print_frame']['homography'] = [[.5,0,100],[0,.5,100],[0,0,1]]
        mixed = output_rows(rows, self.project, STYLE, PAPER, run=self.run_data)
        np.testing.assert_allclose(mixed[1]['_display_box'], [.2, .2, .4, .3])

    def test_reverse_print_order_keeps_each_submissions_frame(self):
        self.project['submissions'].append(dict(self.project['submissions'][0], id='s2', name='002'))
        other = dict(self.run_data, submission=1, registrations={'1': dict(print_frame=frame(.5, 100))})
        self.project['runs'].extend([other, dict(other, submission=0, comparison_only=True)])
        plan = _face_plan_for_batch(self.session, 'b', 1, reverse=True)
        self.assertEqual([item['submission'] for item in plan], [1, 0])
        np.testing.assert_allclose(plan[0]['rows'][0]['_display_box'], [.2, .2, .4, .3])
        np.testing.assert_allclose(plan[1]['rows'][0]['_display_box'], MAPPED)

    def test_regrade_uses_merged_registration_for_teacher_verdict(self):
        from core.regrade import merge_results
        old = deepcopy(self.run_data)
        old['results'][0].update(verdict='partial', teacher_verdict=True)
        new = dict(results=[deepcopy(self.row)], auto_review_summary={})
        result = merge_results(old, new, {'A'}, [self.q], PAPER, preserve_teacher=True)
        self.assertEqual(result['results'][0]['verdict'], 'partial')
        np.testing.assert_allclose(result['results'][0]['mark_box'][2:], MAPPED[2:])

    def test_transcription_fallback_uses_paper_write_center_or_ink_without_changing_evidence(self):
        from core.regrade import reconcile_teacher_transcription
        q = dict(self.q, type='选择题', confirmed=True, answer='A', choice_slot_box=[.3, .26, .36, .31])
        for ink, target in [(None, [.37, .29]), ([.313, .27, .329, .293], [.3068, .2752])]:
            row = dict(id='A', page=1, transcription='A', verdict='incorrect', coordinate_space='template')
            if ink:
                row['ink_bbox'] = ink[:]
            reconcile_teacher_transcription(row, q, PAPER, run=self.run_data)
            x, y, u, v = row['mark_box']
            np.testing.assert_allclose([(x+u)/2, (y+v)/2], target)
            self.assertEqual(row.get('ink_bbox'), ink)

    def test_wrong_circle_keeps_paper_center_and_sizes_from_mapped_ink(self):
        from core.regrade import reshape_mark_for_verdict
        row = dict(self.row, ink_bbox=[.3, .2, .4, .25])
        reshape_mark_for_verdict(row, 'correct', self.q, PAPER, run=self.run_data)
        np.testing.assert_allclose(row['mark_box'], [.306, .437, .394, .483])

    def check_pdf(self, page, expected):
        drawings = page.get_drawings()
        self.assertEqual(len(drawings), 1)
        rect = np.array(list(drawings[0]['rect']))
        np.testing.assert_allclose(rect / ([page.rect.width, page.rect.height]*2), expected, atol=.00001)

    def test_digital_and_reframed_print_pdf(self):
        with TemporaryDirectory() as folder:
            dest = Path(folder)/'review.pdf'
            export(self.project, 'b', PAPER, dest, marks=STYLE)
            with fitz.open(dest) as doc:
                self.check_pdf(doc[0], WRITING)
                self.check_pdf(doc[1], MAPPED)
            for replacement, expected in [(False, MAPPED), (True, [.28, .28, .64, .46])]:
                if replacement:
                    new = dict(frame(.9, 100), template_key=page_key(self.project['blank'][0]))
                    self.project['batch_print_frames'] = {'b': {'1': {'s': new}}}
                plan = _face_plan_for_batch(self.session, 'b', 1)
                np.testing.assert_allclose(plan[0]['rows'][0]['_display_box'], MAPPED)
                path, _, _ = write_face_pdf(plan, 1, PAPER, [0,0], folder)
                with fitz.open(path) as doc:
                    self.check_pdf(doc[0], expected)
