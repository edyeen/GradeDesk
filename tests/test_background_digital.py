import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch

import fitz
import numpy as np

from core.geometry import encode
from server import review_print_ops as ops
from server.session import ProjectConflictError, WorkspaceSession
from server.tasks import TaskManager


class BackgroundDigital(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.target = Path(folder.name) / '作业.pdf'
        self.tasks = TaskManager()
        self.addCleanup(self.tasks.shutdown)
        self.session = WorkspaceSession(Path(folder.name) / 'data')
        pages = [encode(np.full((500, 340, 3), c, np.uint8)) for c in (250, 150)]
        rows = [dict(id=str(i), page=i, verdict='incorrect', reviewed=True, mark_box=[.2, .2, .3, .3])
                for i in (1, 2)]
        self.session.project.update(
            submissions=[dict(batch_id='other'), dict(batch_id='b', excluded=True),
                         dict(batch_id='b', mapping=[1, 2], pages=pages)],
            runs=[dict(submission=2, coordinate_space='template', revision=0,
                       review_pages={'1': pages[0], '2': pages[1]}, results=rows)],
        )

    def export(self, **kwargs):
        return ops.run_export_digital(self.session, batch_id='b', path=str(self.target), numbers='2', **kwargs)

    def finish(self, task):
        for _ in self.tasks.iter_events(task['id']):
            pass
        return self.tasks.get(task['id'])

    def test_export_annotated_and_legacy_unannotated(self):
        result = self.finish(self.export(tasks=self.tasks))
        self.assertEqual(result['status'], 'done', result)
        self.assertEqual(result['result']['path'], str(self.target))
        with fitz.open(self.target) as doc:
            self.assertEqual(len(doc), 2)
            self.assertTrue(all(page.get_images() and page.get_drawings() for page in doc))
        self.assertEqual(self.export(annotated=False)['path'], str(self.target))
        with fitz.open(self.target) as doc:
            self.assertEqual(len(doc), 2)
            self.assertTrue(all(page.get_images() and not page.get_drawings() for page in doc))

    def test_cancel_and_stale_project_keep_previous_file(self):
        for cancel in (True, False):
            started, release = Event(), Event()
            self.target.write_bytes(b'previous')

            def write(project, bid, paper, path, **options):
                options['progress']('模拟正在输出')
                path.write_bytes(b'pending')
                started.set()
                release.wait(5)

            with patch.object(ops, 'export_digital_pdf', side_effect=write), patch.object(ops, 'open_path') as opened:
                task = self.export(tasks=self.tasks, open_after=True)
                try:
                    self.assertTrue(started.wait(3))
                    self.assertEqual(self.tasks.get(task['id'])['message'], '模拟正在输出')
                    with self.assertRaises(ProjectConflictError):
                        self.session.new_assignment()
                    if cancel:
                        self.tasks.cancel(task['id'])
                    else:
                        self.session.project_generation += 1
                finally:
                    release.set()
                result = self.finish(task)
                self.assertEqual(result['status'], 'cancelled' if cancel else 'error')
                opened.assert_not_called()
            self.assertEqual(self.target.read_bytes(), b'previous')
            self.assertFalse(list(self.target.parent.glob('.gradedesk-*')))
