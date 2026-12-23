import base64
import copy
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import fitz
import numpy as np
from PIL import Image

from core.app_state import history, remember_project
from core.geometry import decode, encode
from core.report_background import aligned_candidates, report_image, report_templates, requires_review
from core.stat_sheet import base_image
from server.review_print_ops import run_stat_report
from server.session import WorkspaceSession


def worksheet():
    def image(n):
        pixels = np.full((180, 120), 255, np.uint8)
        pixels[11:14, 60:80] = 0  # Common header ink would survive a simple median.
        pixels[60:63, 10:110] = 0
        pixels[10:16, 8*n:8*n+4] = 0
        return encode(pixels)
    registrations = {'1': dict(accepted=True, alignment_checked=True)}
    runs = [dict(submission=n, revision=2, coordinate_space='template', registrations=registrations,
                 results=[dict(id='a', page=1, reviewed=True, verdict='correct')],
                 review_pages={'1': image(n)}) for n in range(5)]
    return dict(blank=[dict(image(9), answer_mode=True)], revision=2, runs=runs,
                questions=[dict(id='a', page=1, label='1', confirmed=True, answer='word',
                                write_box=[.2,.2,.6,.3])],
                submissions=[dict(batch_id='x') for _ in runs],
                settings={'paper': [195, 270]}, batches=[dict(id='x', name='示例')])


class ReportBackgroundTests(unittest.TestCase):
    def test_preserves_common_ink_without_individual_handwriting(self):
        project = worksheet()
        original = copy.deepcopy(project)
        candidates = aligned_candidates(project)['1']
        clean = report_image(project['blank'][0], candidates, 1)
        pixels = decode(clean)
        self.assertTrue((pixels[60:63, 10:110] == 0).all())
        self.assertTrue((pixels[10:16] == 255).all())
        self.assertEqual(original, project)

    def test_refuses_duplicates_and_unreliable_registrations(self):
        project = worksheet()
        runs = project['runs']
        runs.append(dict(runs[0], registrations={'1':dict(accepted=False)}))
        project['submissions'][1]['excluded'] = True
        runs[2]['revision'] = 1
        runs[3]['coordinate_space'] = 'physical'
        candidates = aligned_candidates(project)['1']
        self.assertEqual(1, len(candidates))
        with self.assertRaisesRegex(ValueError, '至少需要 5'):
            report_image(project['blank'][0], candidates*8, 1)

    def test_saved_student_and_teacher_consensus_mask_only_report_copies(self):
        page = worksheet()['blank'][0]
        student = dict(page, student_consensus=True, header_box=[.08, .30, .92, .36])
        teacher = dict(page, answer_mode=False, report_teacher_sheet=True, teacher_layout='consensus',
                       clean_reference=page, local_ocr={'rows': [dict(text='姓名', box=[.1, .05, .2, .08])]})
        originals = copy.deepcopy([student, teacher])
        for template in (student, teacher):
            self.assertTrue(requires_review(template))
            with self.assertRaisesRegex(ValueError, '预览'):
                base_image(template)
        first, second = report_templates([student, teacher], {})
        self.assertTrue((decode(first)[60:63] == 255).all())
        self.assertTrue((decode(second)[11:14] == 255).all())
        self.assertEqual(originals, [student, teacher])

    def test_recent_includes_local_delivery_only_once(self):
        with TemporaryDirectory() as folder, patch.object(Path, 'home', return_value=Path(folder)):
            index = Path(folder)/'recent.json'
            path = Path.home()/'纸羽作业'/'单元'/'已核对.gradedesk.json'
            path.parent.mkdir(parents=True)
            path.write_text('{}', encoding='utf-8')
            resolved = str(path.resolve())
            self.assertEqual([str(Path(row['path']).resolve()) for row in history(index)], [resolved])
            remember_project(index, path)
            self.assertEqual([str(Path(row['path']).resolve()) for row in history(index)], [resolved])


class ReportReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.target = self.folder / 'output.pdf'
        self.session = WorkspaceSession(self.folder)
        self.session.project = worksheet()
        for name in ('open_path', 'print_pdf', 'default_print_dir'):
            mock = patch('server.review_print_ops.' + name, return_value=self.folder)
            setattr(self, name, mock.start())
            self.addCleanup(mock.stop)

    def preview(self, **kwargs):
        result = run_stat_report(self.session, action='preview', batch_id='x', **kwargs)
        self.assertEqual('', result['path'])
        self.open_path.assert_not_called()
        self.default_print_dir.assert_not_called()
        return result['detail']

    def output(self, token=None, action='export', **kwargs):
        return run_stat_report(self.session, batch_id='x', action=action, path=str(self.target),
                               preview_id=token, **kwargs)

    def test_exact_pdf_only_after_explicit_confirmation_and_no_replay(self):
        project = self.session.project
        project['settings']['print_geometry'] = {'1': {'shifts': [1, 2, 3, 4, .01, .02]}}
        project['runs'][0]['results'][0].update(teacher_verdict=True, verdict='incorrect')
        before = copy.deepcopy(project)
        with self.assertRaisesRegex(ValueError, '预览'):
            self.output()
        with self.assertRaisesRegex(ValueError, '确认'):
            self.output(self.preview()['preview_id'])
        self.assertFalse(self.target.exists())
        detail = self.preview()
        self.assertEqual('consensus', detail['background'])
        token = 'confirmed:' + detail['preview_id']
        pdf = self.session._report_preview.pdf
        with patch('server.review_print_ops.report_templates', side_effect=AssertionError):
            self.output(token)
        self.assertEqual(before, project)
        self.assertEqual(pdf, self.target.read_bytes())
        with fitz.open(self.target) as doc:
            page = doc[0]
            scale = 2400 / max(page.rect.width, page.rect.height)
            rendered = page.get_pixmap(matrix=fitz.Matrix(scale, scale)).tobytes('png')
            self.assertEqual(rendered, base64.b64decode(detail['preview_image']))
            data = doc.extract_image(page.get_images()[0][0])['image']
            with Image.open(BytesIO(data)) as image:
                pixels = np.asarray(image)
                self.assertTrue((pixels[11:14, 60:80] == 255).all())
                self.assertTrue((pixels[60:63, 10:110] == 0).all())
        with self.assertRaisesRegex(ValueError, '预览'):
            self.output(token, 'print')
        self.print_pdf.assert_not_called()

    def test_duplex_review_and_print_require_new_confirmation_for_each_page(self):
        project = self.session.project
        project['blank'].append(dict(project['blank'][0], student_consensus=True))
        first = self.preview()
        self.assertEqual((1, 2), (first['preview_page'], first['pages']))
        with self.assertRaisesRegex(ValueError, '每一页'):
            self.output('confirmed:' + first['preview_id'], 'print')
        self.print_pdf.assert_not_called()
        first = self.preview()
        second = self.preview(preview_id='confirmed:' + first['preview_id'])
        self.assertEqual(2, second['preview_page'])
        self.assertNotEqual(first['preview_id'], second['preview_id'])
        self.assertNotEqual(first['preview_image'], second['preview_image'])
        pdf = self.session._report_preview.pdf
        self.output('confirmed:' + second['preview_id'], 'print')
        self.print_pdf.assert_called_once()
        self.assertEqual(pdf, self.print_pdf.call_args.args[2].read_bytes())

    def test_same_revision_changes_invalidate_preview(self):
        replacement = encode(np.full((180, 120), 230, np.uint8))
        for change in ('generation', 'template', 'header', 'scan', 'aligned', 'registration',
                       'student', 'other_batch', 'verdict', 'options', 'scope', 'paper', 'clean'):
            with self.subTest(change=change):
                project = self.session.project = worksheet()
                project['submissions'][0]['pages'] = [project['blank'][0]]
                token = 'confirmed:' + self.preview()['preview_id']
                run = project['runs'][0]
                kwargs = {}
                if change == 'generation':
                    self.session.project_generation += 1
                elif change == 'template':
                    project['blank'][0].update(replacement)
                elif change == 'header':
                    project['blank'][0]['header_box'] = [0, 0, 1, .3]
                elif change == 'scan':
                    project['submissions'][0]['pages'] = [replacement]
                elif change == 'aligned':
                    run['review_pages']['1'] = replacement
                elif change == 'registration':
                    run['registrations']['1']['accepted'] = False
                elif change == 'student':
                    project['submissions'][0]['student_id'] = 'anonymous'
                elif change == 'other_batch':
                    project['submissions'].append(dict(batch_id='y'))
                elif change == 'verdict':
                    run['results'][0]['verdict'] = 'incorrect'
                elif change == 'options':
                    kwargs['answers'] = False
                elif change == 'scope':
                    project['batches'].append(dict(id='y'))
                    kwargs['batch_ids'] = ['x', 'y']
                elif change == 'paper':
                    project['settings']['paper'] = [210, 297]
                else:
                    project['blank'][0].pop('answer_mode')
                with self.assertRaisesRegex(ValueError, '预览'):
                    self.output(token, **kwargs)
                self.assertFalse(self.target.exists())

    def test_separate_blank_rechecked_by_content_and_cannot_be_overwritten(self):
        source = self.folder / 'blank.png'
        project = self.session.project
        before = copy.deepcopy(project)
        original = base64.b64decode(project['blank'][0]['image'])
        source.write_bytes(original)
        args = dict(blank_path=str(source))
        detail = self.preview(**args)
        self.assertEqual('file', detail['background'])
        source.write_bytes(original + b'changed')
        with self.assertRaisesRegex(ValueError, '预览'):
            self.output('confirmed:' + detail['preview_id'], **args)
        source.write_bytes(original)
        token = 'confirmed:' + self.preview(**args)['preview_id']
        with self.assertRaisesRegex(ValueError, '覆盖'):
            run_stat_report(self.session, action='export', path=str(source), batch_id='x', preview_id=token, **args)
        self.output('confirmed:' + self.preview(**args)['preview_id'], **args)
        self.assertEqual(original, source.read_bytes())
        self.assertEqual(before, project)

    def test_clean_original_retains_direct_export_and_preview(self):
        page = self.session.project['blank'][0]
        page.pop('answer_mode')
        page['reference_kind'] = 'student_sheet_pdf'
        self.assertFalse(requires_review(page))
        self.assertIs(base_image(page), page)
        self.assertEqual('original', self.output()['detail']['background'])
        self.assertTrue(self.target.is_file())
        run_stat_report(self.session, action='preview', batch_id='x')
        self.open_path.assert_called_once()

    def test_changed_scan_during_render_discards_review(self):
        def change_source(templates, samples):
            self.session.project['runs'][0]['review_pages']['1'] = templates[0]
            return report_templates(templates, samples)

        with patch('server.review_print_ops.report_templates', side_effect=change_source):
            with self.assertRaisesRegex(ValueError, '重新预览'):
                self.preview()
        with self.assertRaisesRegex(ValueError, '预览'):
            self.output()
        self.assertFalse(self.target.exists())

    def test_multi_select_counts_and_card_keys_survive_all_five_report_options(self):
        boxes = [[x, .42, x + .06, .46] for x in (.2, .4, .6, .8)]
        for card in (False, True):
            with self.subTest(card=card):
                project = self.session.project = worksheet()
                q = project['questions'][0]
                q.update(type='多选题', answer='AC', option_letters=list('ABCD'))
                if card:
                    q['omr_boxes'] = boxes
                else:
                    q['option_boxes'] = dict(zip('ABCD', boxes))
                for run, choice in zip(project['runs'], ('AC', 'AC', 'AC', 'B', 'A')):
                    run['results'][0].update(transcription=choice)
                detail = self.preview(choices=True, attendance=True)
                self.assertEqual(0, detail['choice_fallback'])
                self.output('confirmed:' + detail['preview_id'], choices=True, attendance=True)
                with fitz.open(self.target) as doc:
                    text = ''.join(doc[0].get_text().split())
                    self.assertIn('4人1人3人0人', text)
                    if card:
                        self.assertEqual(2, len([d for d in doc[0].get_drawings() if d['fill']]))
                    else:
                        self.assertIn('AC', text)
