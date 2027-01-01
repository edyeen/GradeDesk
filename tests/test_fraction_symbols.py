"""Synthetic fraction slots, with no teacher scans or network calls."""
import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

import cv2
import numpy as np
from core.geometry import encode
from core.fraction_symbols import SOURCE, is_comparison, slots, refine_layout
from core.pipeline import grade_template


def sheet(symbols):
    template = np.full((1000, 900, 3), 255, 'uint8')
    questions = []
    for i, symbol in enumerate(symbols):
        x, y = 160 + i%3*270, 200 + i//3*180
        cv2.circle(template, (x, y), 20, (0, 0, 0), 2)
        for u, n in ((x-45, 1), (x+45, 3)):
            cv2.line(template, (u-12, y), (u+12, y), (0, 0, 0), 1)
            for v, label in ((y-6, n), (y+18, 5)):
                cv2.putText(template, str(label), (u-6, v), cv2.FONT_HERSHEY_SIMPLEX, .55, (0, 0, 0), 1)
        box = [(x-2)/900, (y+2)/1000, (x+20)/900, (y+22)/1000]
        questions.append(dict(id=f'F{i}', label=str(i+1), page=1, type='填空题', group='分数比较',
                              prompt='1/5 ○ 3/5', answer='<', rubric='只看符号',
                              bbox=box, write_box=box[:], confirmed=True))
    scan = template.copy()
    for i, symbol in enumerate(symbols):
        x, y = 160 + i%3*270, 200 + i//3*180
        if symbol in ('>', '<'):
            s = 1 if symbol == '>' else -1
            for v in (-9, 9):
                cv2.line(scan, (x-9*s, y+v), (x+9*s, y), (0, 0, 0), 2)
        elif symbol == '=':
            for v in (-5, 5):
                cv2.line(scan, (x-10, y+v), (x+10, y+v), (0, 0, 0), 2)
        elif symbol == 'x':
            for v in (-10, 10):
                cv2.line(scan, (x-9, y+v), (x+9, y-v), (0, 0, 0), 2)
        elif symbol == '-':
            cv2.line(scan, (x-10, y), (x+10, y), (0, 0, 0), 2)
        elif symbol == 'faint':
            for v in (-8, 8):
                cv2.line(scan, (x-9, y+v), (x+9, y), (221, 221, 221), 2, cv2.LINE_AA)
        elif symbol == 'broken':
            for v in (-1, 1):
                cv2.line(scan, (x-9, y+8*v), (x+2, y+3*v), (40, 40, 40), 2)
    return template, scan, questions


def tight_pair(gap=70, block_bottom=False):
    template, scan, (first,) = sheet(['<'])
    template, scan = (cv2.copyMakeBorder(a, 0, 273, 0, 0, cv2.BORDER_CONSTANT,
                                       value=(255,255,255)) for a in (template, scan))
    for page in (template, scan):
        page[175+gap:226+gap] = page[175:226].copy()
    cv2.line(scan, (146, 165), (174, 165), (40,40,40), 2)
    if block_bottom:
        cv2.line(scan, (146, 235+gap), (174, 235+gap), (40,40,40), 2)
    for field in ('write_box', 'bbox'):
        first[field] = [v*1000/1273 if i%2 else v for i,v in enumerate(first[field])]
    box = [v+gap/1273 if i%2 else v for i,v in enumerate(first['write_box'])]
    return template, scan, [first, dict(first, id='F1', label='2', bbox=box, write_box=box)]


def readings(symbols):
    shape = {'>': 'right', '<': 'left', '=': 'parallel', 'blank': 'empty'}
    return [dict(id=f'S{i}', symbol=s, shape=shape[s], confidence='high')
            for i, s in enumerate(symbols, 1)]


class FractionSymbols(unittest.TestCase):
    def grade(self, symbols, rows, *, change=None, only=None, review=None, obstacles=()):
        template, scan, questions = sheet(symbols)
        if change:
            change(questions)
        for dy in obstacles:
            cv2.line(scan, (146, 200+dy), (174, 200+dy), (40,40,40), 2)
        def read(config, prompt, images):
            self.assertNotIn('1/5', prompt)
            self.assertNotIn('3/5', prompt)
            self.assertNotIn('F0', prompt)
            for image in images:
                self.assertRegex(image['tag'], r'^S[1-8]$')
                self.assertEqual(image['name'], image['tag'])
            return json.dumps({'items': rows}), {'finish_reason': 'stop'}
        with patch('core.engine.call_model', side_effect=read) as call:
            run = grade_template({'model':'fake', '_grading_mode':'fast'}, questions,
                                 [encode(template)], {'mapping':[1]}, [210, 297], lambda _: None,
                                 prepared={1:(encode(scan), {'accepted':True})},
                                 only_ids=only, review_modes=review)
        self.calls = call.call_count
        return run['results']

    def test_failed_comparison_is_not_a_blank_or_illegible_symbol(self):
        template, scan, questions = sheet(['<','>','='])
        with patch('core.engine.call_model', return_value=('', {'http_status':403})) as call:
            run = grade_template({'model':'fake', '_grading_mode':'fast'}, questions,
                                 [encode(template)], {'mapping':[1]}, [210,297], lambda _:None,
                                 prepared={1:(encode(scan), {'accepted':True})})
        call.assert_called_once()
        self.assertEqual(len(run['results']), 3)
        for row in run['results']:
            self.assertEqual(row['verdict'], 'needs_review')
            self.assertFalse(row['is_blank'])
            self.assertTrue(row['model_request_failed'])
            self.assertIn('HTTP 403', row['reason'])

    def test_print_anchors_and_manual_exclusion(self):
        template, _, questions = sheet(['<', '>','='])
        questions[1].update(layout_source='manual')
        questions[2].update(layout_confirmed=True)
        before = copy.deepcopy(questions)
        refine_layout(questions, [encode(template)])
        self.assertEqual(questions[1:], before[1:])
        q = questions[0]
        self.assertEqual(q['layout_source'], SOURCE)
        self.assertAlmostEqual(q['anchor'][0]*900, 160, delta=1)
        self.assertAlmostEqual(q['anchor'][1]*1000, 200, delta=1)
        self.assertEqual(q['answer'], '<')
        self.assertFalse(is_comparison(dict(q, answer='1/5 < 3/5')))
        self.assertFalse(is_comparison(dict(q, prompt='选择运算符', group='运算')))
        self.assertFalse(is_comparison(dict(q, answer='B')))

    def test_integer_and_arithmetic_circles_stay_in_normal_grading(self):
        for prompt, answer in [('16○6+8', '>'), ('4+9○13', '='), ('9○3=6', '-')]:
            self.assertFalse(is_comparison(dict(prompt=prompt, group='在○里填符号', answer=answer)))

    def test_adjacent_blanks_and_collision(self):
        template, _, (q,) = sheet(['>'])
        left = dict(q, id='L', answer='1/5', write_box=[.09,.18,.15,.22])
        right = dict(q, id='R', answer='3/5', write_box=[.20,.18,.26,.22])
        self.assertEqual(slots(template, [q, dict(q, id='dup')]), {})
        refine_layout([left, q, right], [encode(template)])
        self.assertLess(left['write_box'][2], q['write_box'][0])
        self.assertLess(q['write_box'][2], right['write_box'][0])
        self.assertEqual([r['layout_source'] for r in (left, q, right)], [SOURCE]*3)

    def test_teacher_sheet_missing_direct_ids(self):
        from core.vision_layout import primary_layout
        from core.teacher_layout import validate_template_layout_before_batch
        template, filled, questions = sheet(['>', '<', '='])
        filled[np.any(filled != template, axis=2)] = (230,10,10)
        page = dict(encode(filled), teacher_layout='colour', clean_reference=encode(template))
        for i, q in enumerate(questions):
            q.update(id=f'P1:Q1-{i+1}-1', confirmed=False)
        with patch('core.auto_layout.ocr_rows', return_value=[]):
            out, report, _ = primary_layout(questions, [page], ({}, {1:(filled,{})}), lambda _:None, True)
        self.assertEqual(report[0]['local'], 3)
        self.assertEqual(validate_template_layout_before_batch({}, [page], out), [])
        self.assertEqual([q['answer'] for q in out], ['<']*3)

    def test_obscured_ring_is_not_blank(self):
        template, scan, questions = sheet(['blank'])
        scan[170:231,130:191] = 255
        with patch('core.engine.call_model', side_effect=AssertionError):
            run = grade_template({}, questions, [encode(template)], {'mapping':[1]}, [210,297],
                                 lambda _:None, prepared={1:(encode(scan), {})})
        row, = run['results']
        self.assertFalse(row['is_blank'])
        self.assertEqual(row['verdict'], 'needs_review')

    def test_light_pencil_or_broken_stroke_never_scored_as_blank(self):
        for s in ('faint', 'broken'):
            with self.subTest(ink=s):
                result, = self.grade([s], readings(['blank']))
                self.assertEqual(result['verdict'], 'needs_review')
                self.assertFalse(result['is_blank'])
                self.assertTrue(result['comparison_hold'])
                self.assertEqual(self.calls, 0)
        blank, = self.grade(['blank'], readings(['blank']))
        self.assertTrue(blank['is_blank'])
        self.assertEqual(blank['verdict'], 'incorrect')

    def test_actual_strokes_before_answer(self):
        def change(qs):
            qs[2].update(prompt='1/5 ○ 1/5', answer='＝')
        rows = self.grade(['<','>','=','blank','x','-'], readings(['<','>','=','blank']), change=change)
        self.assertEqual(self.calls, 1)
        self.assertEqual([r['verdict'] for r in rows],
                         ['correct','incorrect','correct','incorrect','needs_review','needs_review'])
        self.assertEqual([r['transcription'] for r in rows[:3]], ['<','>','='])
        self.assertTrue(rows[3]['is_blank'])
        self.assertFalse(any(r['is_blank'] for r in rows[4:]))
        for i, row in enumerate(rows[:4]):
            l, t, r, b = row['mark_box']
            self.assertAlmostEqual((l+r)*450, 160+i%3*270, delta=2)
            if row['verdict'] == 'correct':
                self.assertLess(b, row['read_box'][1])
                self.assertAlmostEqual((row['answer_bbox'][1]+row['answer_bbox'][3])*500, 200, delta=2)
            else:
                self.assertAlmostEqual((t+b)*500, 200+i//3*180, delta=2)

    def test_correct_tick_uses_only_nearby_clear_space(self):
        for obstacles in ((), (-30,), (-30, 30)):
            with self.subTest(obstacles=obstacles):
                row, = self.grade(['<'], readings(['<']), obstacles=obstacles)
                self.assertEqual(row['verdict'], 'correct')
                self.assertEqual(row['transcription'], '<')
                self.assertEqual(row['geometry_review'], len(obstacles)==2)
                if not obstacles:
                    self.assertLess(row['mark_box'][3], row['read_box'][1])
                elif len(obstacles)==1:
                    self.assertGreater(row['mark_box'][1], row['read_box'][3])
                else:
                    self.assertTrue(row['position_pending'])
                    self.assertIsNone(row['mark_box'])
        compact, = self.grade(['<'], readings(['<']), obstacles=(-38, 38))
        self.assertEqual(compact['check_mm'], 4)
        self.assertLess(compact['mark_box'][3], compact['read_box'][1])
        self.assertFalse(compact['geometry_review'])

    def test_tight_rows_do_not_share_a_tick_even_on_single_regrade(self):
        def grade(gap=70, blocked=False, reverse=False, only=None, scale=1):
            template, scan, qs = tight_pair(gap, blocked)
            if reverse:
                qs.reverse()
            frames = {1:dict(source_size=[900,1273],target_size=[900,1273],
                             matrix=[[scale,0,450*(1-scale)],[0,scale,636.5*(1-scale)]])} if scale!=1 else None
            with patch('core.engine.call_model', return_value=(
                    json.dumps({'items':readings(['<']*(1 if only else 2))}), {})):
                run = grade_template({'model':'fake'}, qs, [encode(template)], {'mapping':[1]},
                                     [210,297], lambda _:None, only_ids=only, paper_frames=frames,
                                     prepared={1:(encode(scan), {'accepted':True})})
            for row in run['results']:
                self.assertEqual(row['verdict'], 'correct')
                self.assertEqual(row['position_pending'], row['geometry_review'])
                self.assertEqual(row['position_pending'], row['mark_box'] is None)
            return {r['id']:r['mark_box'] for r in run['results']}

        boxes = grade()
        self.assertIsNone(boxes['F0'])
        self.assertGreater(boxes['F1'][1], 291/1273)
        self.assertEqual(grade(reverse=True), boxes)
        for key in boxes:
            self.assertEqual(grade(only={key}), {key: boxes[key]})
        self.assertEqual(grade(blocked=True), {'F0':None, 'F1':None})
        reduced = grade(gap=73, scale=.85)
        self.assertIsNone(reduced['F0'])
        self.assertIsNotNone(reduced['F1'])
        spacious = grade(gap=81, blocked=True)
        self.assertLess(spacious['F0'][3]+.4/297, 241/1273)
        self.assertGreater(spacious['F1'][1]-.4/297, 241/1273)

    def test_unknown_disagreement_or_invented_blank(self):
        for evidence in (readings(['<']), readings(['blank']), [],
                         [dict(readings(['>'])[0], confidence='low')],
                         [dict(readings(['>'])[0], shape='left')],
                         [dict(readings(['>'])[0], uncertain=True)],
                         readings(['>'])*2):
            result, = self.grade(['>'], evidence)
            self.assertEqual(result['verdict'], 'needs_review')
            self.assertFalse(result['is_blank'])

    def test_missing_location_never_guessed(self):
        def move(qs):
            qs[0].update(layout_source='manual', write_box=[.7,.8,.8,.85])
        result, = self.grade(['>'], [], change=move)
        self.assertEqual(self.calls, 0)
        self.assertEqual(result['verdict'], 'needs_review')
        self.assertTrue(result['position_pending'])

    def test_ambiguous_sign_cannot_be_solved_by_general_review(self):
        from core.auto_review import review_plan
        from core.dual_review import _merge, pending_ties
        from core.card_judge import judge_pending
        held, = self.grade(['>'], readings(['<']))
        clear, = self.grade(['>'], readings(['>']))
        questions = sheet(['>'])[2]
        self.assertEqual(review_plan([held], questions, scope='all'), {})
        row, state = _merge(clear, held, questions[0])
        self.assertEqual((state, row['verdict']), ('uncertain', 'needs_review'))
        # The precise-mode agreement path must not release a symbol hold, even
        # when both passes report the same inserted answer at the same place.
        agreed = dict(clear, revision_state='inserted', auto_approved=True)
        disputed = dict(agreed, comparison_hold=True)
        for first, second in ((disputed, agreed), (agreed, disputed)):
            pending, status = _merge(first, second, questions[0], precise=True)
            self.assertEqual((status, pending['verdict']), ('uncertain', 'needs_review'))
            self.assertTrue(pending['comparison_hold'])
            self.assertFalse(pending['reviewed'])
            self.assertNotIn('auto_approved', pending)
        breaker = dict(model='third')
        run = {'results':[row], 'dual_review':{'items':{'F0':{'state':state}}}}
        self.assertEqual(pending_ties(run, questions, breaker), {})
        with patch('core.card_judge.card', side_effect=AssertionError):
            judge_pending({'_tie_breaker':breaker}, run, questions, [210,297], lambda _:None, lambda _:None)
        self.assertEqual(run['results'][0]['verdict'], 'needs_review')

    def test_recheck_single_symbol_preserves_teacher(self):
        from core.regrade import merge_results
        from core.auto_review import review_plan
        rows = self.grade(['<','>'], readings(['>']), only={'F1'}, review={'F1':'line'})
        self.assertEqual(rows[0]['id'], 'F1')
        self.assertEqual(rows[0]['verdict'], 'incorrect')
        q = sheet(['<','>'])[2]
        saved = dict(rows[0], teacher_verdict=True, reviewed=True, teacher_transcription=True,
                     transcription='<', verdict='correct', reason='教师确认', manual_mark=True,
                     mark_box=[.44,.17,.50,.23])
        self.assertEqual(review_plan([saved], q, scope='all'), {})
        old = {'coordinate_space':'template', 'results':[saved], 'original_results':rows}
        new = {'coordinate_space':'template', 'results':copy.deepcopy(rows), 'original_results':rows,
               'auto_review_summary':{}}
        for ids in ({'F1'}, None):
            with self.subTest(ids=ids):
                merged = merge_results(copy.deepcopy(old), copy.deepcopy(new), ids, q, [210,297],
                                       preserve_teacher=True)
                row, = merged['results']
                self.assertEqual(row['verdict'], 'correct')
                self.assertEqual(row['reason'], '教师确认')
                self.assertEqual(row['transcription'], '<')
                self.assertEqual(row['mark_box'], saved['mark_box'])


class ClassicComparisonTicks(unittest.TestCase):
    paper = [210, 297]

    def project(self, *, scale=1, obstacles=(), reading='<'):
        from core.project_store import new_project
        template, scan, questions = sheet(['<'])
        for dy in obstacles:
            cv2.line(scan, (146, 200+dy), (174, 200+dy), (40,40,40), 2)
        blank = dict(encode(template), pdf_mm=self.paper)
        page = dict(encode(scan), pdf_mm=self.paper)
        refine_layout(questions, [blank])
        frames = {1:dict(paper_mm=self.paper, source_size=[900,1000], target_size=[900,1000],
                         matrix=[[scale,0,450*(1-scale)],[0,scale,500*(1-scale)]])} if scale != 1 else None
        reg = dict(accepted=True, alignment_checked=True, ink_status='available')
        with patch('core.engine.call_model', return_value=(json.dumps({'items':readings([reading])}), {})):
            run = grade_template({'model':'fake'}, questions, [blank], {'mapping':[1]}, self.paper,
                                 lambda _:None, prepared={1:(page,reg)}, paper_frames=frames)
        run.update(revision=1, submission=0)
        return dict(new_project(), revision=1, settings={'paper':self.paper}, blank=[blank],
                    questions=questions, runs=[run], submissions=[
                        dict(id='s', name='001', batch_id='b', mapping=[1], pages=[page])])

    def refresh(self, project, *, new=False):
        from app import App
        from core.review import ReviewPane
        app = MagicMock(project=project, grading_task=False)
        app.paper_size.return_value = self.paper
        run = project['runs'][0]
        pane = app.reviewpane = object.__new__(ReviewPane)
        pane.app, pane.run = app, run
        App.refresh_paper_picker(app, run if new else None)
        pane.load(run, draw=False)
        return pane

    def reopen(self, project, folder):
        from core.project_store import write_project, load_project
        from core.review_cleanup import repair_saved_review
        path = Path(folder)/'sample.json'
        write_project(path, project)
        project = load_project(path)
        repair_saved_review(project)
        self.refresh(project)
        return project

    def test_verified_tick_survives_refresh_reopen_and_paper_output(self):
        import fitz
        from core.batching import print_plan
        from core.digital import export
        from core.marks import review_symbol
        from core.print_output import write_face_pdf
        for scale, obstacles in ((1, ()), (.85, (-30,))):
            with self.subTest(scale=scale), TemporaryDirectory() as folder:
                p = self.project(scale=scale, obstacles=obstacles)
                original = p['runs'][0]['results'][0]['mark_box'][:]
                self.refresh(p, new=True)
                self.assertEqual(p['runs'][0]['results'][0]['mark_box'], original)
                p = self.reopen(p, folder)
                run, = p['runs']
                row, = run['results']
                preview = review_symbol(row, p['questions'][0], {}, self.paper, run=run)
                self.assertEqual(preview['box'], original)
                plan = print_plan(p, 'b', 1, require_calibration=False)
                self.assertEqual(plan[0]['rows'][0]['mark_box'], original)
                path, _, _ = write_face_pdf(plan, 1, self.paper, (0,0), folder)
                digital = Path(folder)/'marked.pdf'
                export(p, 'b', self.paper, digital)
                for pdf in (path, digital):
                    with fitz.open(pdf) as doc:
                        segments = doc[0].get_drawings()
                        points = [d['items'][0][1] for d in segments] + [segments[-1]['items'][-1][2]]
                        np.testing.assert_allclose(np.array([list(pt) for pt in points])*25.4/72,
                                                   preview['paths'][0], atol=.001)

    def test_frame_change_invalidates_tick_but_does_not_remap_migrated_results(self):
        from core.batching import corner_marks
        from core.print_geometry import physical_box
        p = self.project(scale=.85)
        run, = p['runs']
        row, = run['results']
        original = row['mark_box'][:]
        reg = run['registrations']['1']
        reg['print_frame']['matrix'][0][2] += 20
        reg['reframed_saved_results'] = True
        corner_marks(p, run)
        self.assertEqual(row['mark_box'], original)
        reg.pop('reframed_saved_results')
        corner_marks(p, run)
        mapped = physical_box(p['questions'][0]['write_box'], reg['print_frame'])
        self.assertEqual(row['mark_box'][2:], mapped[2:])
        self.assertNotIn('comparison_tick', row)

    def test_no_space_stays_pending_until_teacher_places_tick(self):
        from core.batching import print_plan
        with TemporaryDirectory() as folder:
            p = self.reopen(self.project(obstacles=(-30,30)), folder)
            pane = self.refresh(p)
            row, = pane.run['results']
            self.assertFalse(pane._auto_place_fallback(row))
            self.assertTrue(row['position_pending'] and row['geometry_review'])
            self.assertIsNone(row['mark_box'])
            with self.assertRaisesRegex(ValueError, '位置待确认'):
                print_plan(p, 'b', 1, require_calibration=False)
            pane._place_point_mark(row, .25, .15)
            placed = row['mark_box'][:]
            self.refresh(p)
            self.assertTrue(row['manual_mark'])
            self.assertEqual(print_plan(p, 'b', 1, require_calibration=False)[0]['rows'][0]['mark_box'], placed)

    def test_verdict_manual_and_changed_geometry_do_not_reuse_auto_tick(self):
        from core.batching import corner_marks
        p = self.project()
        pane = self.refresh(p)
        row, = pane.run['results']
        q, = p['questions']
        legacy = row.copy()
        legacy.pop('comparison_tick')
        corner_marks(p, pane.run, [legacy])
        self.assertEqual(legacy['mark_box'][2:], q['write_box'][2:])
        moved = dict(row, manual_mark=True, mark_box=[.11,.14,.14,.16])
        corner_marks(p, pane.run, [moved])
        self.assertEqual(moved['mark_box'], [.11,.14,.14,.16])
        for change in (dict(comparison_tick=True), dict(mark_box=[.1,.1,.2,.2]), dict(uncertain=True),
                       dict(transcription='>'), dict(region_stale=True), dict(is_blank=True)):
            sample = dict(row, **change)
            corner_marks(p, pane.run, [sample])
            self.assertEqual(sample['mark_box'][2:], q['write_box'][2:])
        for change in (dict(write_box=[.45,.45,.50,.50]), dict(region_version=1),
                       dict(prompt='普通题', group='填空', answer='1')):
            sample = row.copy()
            changed = dict(q, **change)
            corner_marks(dict(p, questions=[changed]), pane.run, [sample])
            self.assertEqual(sample['mark_box'][2:], changed['write_box'][2:])
        pane._apply_verdict(row, 'incorrect', '>', False)
        self.assertEqual(row['mark_box'], q['write_box'])
        self.assertTrue(row['teacher_verdict'])
        self.assertNotIn('comparison_tick', row)
        pane._place_point_mark(row, .25, .15)
        placed = row['mark_box'][:]
        self.refresh(p)
        self.assertEqual(row['mark_box'], placed)

    def test_manual_position_survives_verdict_round_trip_and_refresh(self):
        for refresh in (False, True):
            p = self.project()
            pane = self.refresh(p)
            row, = pane.run['results']
            pane._place_point_mark(row, .25, .15)
            placed = row['mark_box'][:]
            if refresh:
                pane = self.refresh(p)
            for verdict in ('incorrect', 'correct'):
                pane._apply_verdict(row, verdict, '<', False)
                self.refresh(p)
                self.assertTrue(row.get('manual_mark'))
                self.assertEqual(row['mark_box'], placed)

    def test_fast_card_uses_selected_sheet_not_current_preview(self):
        p = self.project()
        pane = self.refresh(p)
        for obstacles in ((), (-30,30)):
            other, = self.project(reading='>', obstacles=obstacles)['runs']
            row, = other['results']
            with patch('core.review.commit_review_edit', return_value=True):
                pane.review_card(other, row, 'correct')
            self.assertTrue(row['teacher_verdict'])
            self.assertFalse(row.get('manual_mark'))
            if obstacles:
                self.assertIsNone(row['mark_box'])
                self.assertTrue(row['position_pending'])
            else:
                self.assertLess(row['mark_box'][3], row['answer_bbox'][1])


class ComparisonReviewTests(unittest.TestCase):
    def setUp(self):
        from server.session import WorkspaceSession
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = temp.name
        self.session = WorkspaceSession(data_dir=Path(temp.name))
        self.session.mark_options = {}
        for mock in (patch('server.review_print_ops._checkpoint'),
                     patch.object(self.session, 'state_summary', return_value={})):
            mock.start()
            self.addCleanup(mock.stop)

    def prepare(self, **options):
        self.session.project = ClassicComparisonTicks().project(**options)
        self.run_data, = self.session.project['runs']
        self.row, = self.run_data['results']
        return self.row

    def edit(self, **payload):
        from server.review_print_ops import update_review_item
        return update_review_item(self.session, 0, 'F0', payload)

    def red_pixels(self):
        import fitz
        from core.batching import offset_for
        from core.print_output import write_face_pdf
        from server.review_print_ops import _face_plan_for_batch
        plan = _face_plan_for_batch(self.session, 'b', 1)
        offset = offset_for(self.session.project, 'b', 1)
        path, _, _ = write_face_pdf(plan, 1, [210,297], offset, self.folder)
        with fitz.open(path) as doc:
            page = doc[0]
            scale = fitz.Matrix(900/page.rect.width, 1000/page.rect.height)
            pix = page.get_pixmap(matrix=scale)
            rgb = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3)
            return np.where((rgb[:,:,0] > 180) & (rgb[:,:,1] < 110))

    def test_confirmed_disagreement_uses_clear_tick_in_output(self):
        row = self.prepare(reading='>')
        self.assertEqual(row['verdict'], 'needs_review')
        self.edit(verdict='correct', transcription='<')
        self.assertTrue(row['reviewed'] and row['teacher_verdict'])
        y, x = self.red_pixels()
        self.assertLess(y.max(), 179)
        self.assertLess(x.min(), 160)
        self.assertGreater(x.max(), 160)
        saved = row['mark_box'][:]
        self.session.project['settings'].update(printer_offset=[.5,0], batch_offsets={'b':{'1':[1.5,0]}})
        _, shifted = self.red_pixels()
        self.assertAlmostEqual(shifted.min()-x.min(), 2*900/210, delta=1)
        self.assertEqual(row['mark_box'], saved)

    def test_wrong_mark_wraps_ring_instead_of_empty_tick_location(self):
        row = self.prepare()
        self.edit(verdict='incorrect')
        y, x = self.red_pixels()
        self.assertLess(y.min(), 180)
        self.assertGreater(y.max(), 220)
        self.assertLess(x.min(), 140)
        self.assertGreater(x.max(), 180)
        self.assertNotIn('comparison_tick', row)

    def test_scaled_review_partial_and_reopen_keep_teacher_tick(self):
        from core.marks import review_symbol
        row = self.prepare(scale=.85, reading='>')
        original = row['read_box'][:]
        self.edit(verdict='partial')
        self.assertEqual(row['score_ratio'], .5)
        self.assertEqual(row['read_box'], original)
        self.assertTrue(row['reviewed'])
        placed = row['mark_box'][:]
        self.assertLess(placed[3], row['answer_bbox'][1])
        self.assertAlmostEqual(sum(placed[::2]), sum(row['answer_bbox'][::2]))
        q, = self.session.project['questions']
        self.assertEqual(review_symbol(row, q, {}, [210,297])['box'], placed)
        saved = ClassicComparisonTicks().reopen(self.session.project, self.folder)
        self.assertEqual(saved['runs'][0]['results'][0]['mark_box'], placed)

    def test_wrong_to_correct_checks_other_side_and_no_room_needs_position_only(self):
        for obstacles in ((-30,), (-30,30)):
            row = self.prepare(obstacles=obstacles, reading='>')
            self.edit(verdict='incorrect')
            self.edit(verdict='correct')
            self.assertTrue(row['teacher_verdict'])
            if len(obstacles) == 1:
                self.assertGreater(row['mark_box'][1], row['answer_bbox'][3])
                continue
            self.assertIsNone(row['mark_box'])
            self.assertTrue(row['position_pending'] and row['geometry_review'])
            self.assertFalse(row['reviewed'])
            with self.assertRaisesRegex(ValueError, '位置待确认'):
                self.red_pixels()
            with self.assertRaises(ValueError):
                self.edit(confirm_position=True)
            manual = [.24,.14,.26,.16]
            self.edit(mark_box=manual)
            for verdict in ('partial','incorrect','correct'):
                self.edit(verdict=verdict)
                self.assertEqual(row['mark_box'], manual)
                self.assertTrue(row['reviewed'] and row['manual_mark'])

    def test_unsafe_paper_or_missing_ring_never_reuses_placeholder(self):
        for change in ('warning', 'missing', 'changed', 'unregistered'):
            row = self.prepare(reading='>')
            reg = self.run_data['registrations']['1']
            if change == 'warning':
                reg['paper_frame_warning'] = '尺寸不符'
            elif change == 'missing':
                self.run_data['review_pages'].clear()
            elif change == 'changed':
                self.run_data['review_pages']['1'] = encode(np.full((1000,900,3),255,'uint8'))
            else:
                reg['accepted'] = False
            self.edit(verdict='partial')
            self.assertIsNone(row['mark_box'])
            self.assertTrue(row['teacher_verdict'] and row['position_pending'])
            pane = ClassicComparisonTicks().refresh(self.session.project)
            self.assertFalse(pane._auto_place_fallback(row))
            self.assertIsNone(row['mark_box'])

    def test_accept_existing_tick_and_regrade_do_not_drop_evidence(self):
        from core.batching import corner_marks
        from core.regrade import merge_results
        row = self.prepare()
        tick = row['mark_box'][:]
        self.edit(verdict='correct')
        saved = self.session.project
        corner_marks(saved, self.run_data)
        self.assertEqual(row['mark_box'], tick)
        pending = ClassicComparisonTicks().project(reading='>')['runs'][0]
        pending['auto_review_summary'] = {}
        merged = merge_results(self.run_data, pending, {'F0'}, saved['questions'], [210,297],
                               preserve_teacher=True)
        corner_marks(saved, merged)
        after, = merged['results']
        self.assertTrue(after['teacher_verdict'] and after['reviewed'])
        self.assertEqual(after['mark_box'], tick)

    def test_no_room_for_check_does_not_prevent_correcting_to_wrong(self):
        row = self.prepare(obstacles=(-30,30))
        self.assertTrue(row['position_pending'])
        self.edit(verdict='incorrect')
        self.assertTrue(row['reviewed'])
        self.assertLess(row['mark_box'][1], row['answer_bbox'][1])
        self.assertGreater(row['mark_box'][3], row['answer_bbox'][3])

    def test_tight_pair_checks_neighbour_even_in_single_item_run(self):
        template, scan, qs = tight_pair()
        refine_layout(qs, [encode(template)])
        self.prepare()
        p = self.session.project
        p['questions'], p['blank'] = qs, [encode(template)]
        p['submissions'][0]['pages'] = [encode(scan)]
        with patch('core.engine.call_model', return_value=(json.dumps({'items':readings(['>'])}), {})):
            run = grade_template({'model':'fake'}, qs, p['blank'], {'mapping':[1]}, [210,297],
                                 lambda _:None, only_ids={'F0'},
                                 prepared={1:(encode(scan), dict(accepted=True, alignment_checked=True))})
        run.update(revision=1, submission=0)
        p['runs'] = [run]
        row, = run['results']
        self.edit(verdict='correct')
        self.assertTrue(row['position_pending'])
        self.assertIsNone(row['mark_box'])

    def test_synchronised_redraw_or_batch_move_never_restores_old_circle(self):
        from server.question_batch import _adjust, _translate, synced_row
        for move in (False, True):
            row = self.prepare(reading='>')
            p = self.session.project
            q, = p['questions']
            new = _translate(q, .2, 0) if move else _adjust(q, 'write_box', [.54,.31,.59,.35])
            p['questions'] = [new]
            row.update(synced_row(p, self.run_data, row, new))
            self.edit(verdict='incorrect')
            self.assertEqual(row['mark_box'], new['write_box'])
            self.edit(verdict='correct')
            self.assertIsNone(row['mark_box'])
            self.assertTrue(row['teacher_verdict'] and row['position_pending'])
