import copy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from core.app_state import history, remember_project
from core.geometry import decode, encode
from core.report_background import aligned_candidates, report_image
from server.review_print_ops import run_stat_report
from server.session import WorkspaceSession


def worksheet():
    def image(n):
        pixels = np.full((180, 120), 255, np.uint8)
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

    def test_export_reuses_reviewed_image_and_rejects_stale_preview(self):
        session = WorkspaceSession()
        session.project = worksheet()
        before = copy.deepcopy(session.project)
        with TemporaryDirectory() as folder, patch('server.review_print_ops.open_path'), \
                patch('server.review_print_ops.default_print_dir',return_value=Path(folder)):
            args = dict(batch_id='x', action='export', path=str(Path(folder)/'report.pdf'))
            with self.assertRaisesRegex(ValueError, '预览'):
                run_stat_report(session, **args)
            detail = run_stat_report(session, batch_id='x', action='preview')['detail']
            self.assertEqual('consensus', detail['background'])
            with patch('server.review_print_ops.report_templates', side_effect=AssertionError):
                run_stat_report(session, preview_id=detail['preview_id'], **args)
            self.assertTrue(Path(args['path']).is_file())
            self.assertEqual(before, session.project)
            session.project_generation += 1
            with self.assertRaisesRegex(ValueError, '预览'):
                run_stat_report(session, preview_id=detail['preview_id'], **args)

    def test_recent_includes_local_delivery_only_once(self):
        with TemporaryDirectory() as folder, patch.object(Path, 'home', return_value=Path(folder)):
            index = Path(folder)/'recent.json'
            path = Path.home()/'纸羽作业'/'单元'/'已核对.gradedesk.json'
            path.parent.mkdir(parents=True)
            path.write_text('{}', encoding='utf-8')
            resolved = str(path.resolve())
            self.assertEqual({str(Path(row['path']).resolve()) for row in history(index)}, {resolved})
            remember_project(index, path)
            self.assertEqual({str(Path(row['path']).resolve()) for row in history(index)}, {resolved})
