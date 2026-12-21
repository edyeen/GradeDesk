import tempfile
import unittest
from threading import Event
from unittest.mock import patch

import numpy as np

from core.geometry import encode
from core.image_store import image_bytes
from core.roster_matcher import match_roster
from server import workflow_ops as wf
from server.session import ProjectConflictError, WorkspaceSession
from server.tasks import TaskManager


class PairingDuringGrading(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.session = WorkspaceSession(directory.name)
        self.students = [dict(id='a', name='测试甲', number='01'), dict(id='b', name='测试乙', number='02')]
        self.room = dict(id='r', name='模拟班', students=self.students)
        self.pages = [encode(np.full((400, 300, 3), value, np.uint8)) for value in (240, 160)]
        self.sub = dict(id='s', batch_id='batch', name='001', pages=self.pages, mapping=[1, 2])
        self.session.project.update(
            questions=[dict(id='q', page=1, confirmed=True, write_box=[.1, .2, .3, .4])],
            blank=self.pages, submissions=[self.sub],
            batches=[dict(id='batch', name='练习', duplex=True, classroom={'id': 'r'})],
        )
        for mock in (
            patch.object(self.session.class_register, 'list', return_value=[self.room]),
            patch.object(self.session, 'state_summary', return_value={}),
            patch.object(wf, 'layout_is_approved', return_value=True),
            patch.object(wf, '_checkpoint'),
        ):
            mock.start()
            self.addCleanup(mock.stop)

    def test_manual_pairing_persists_when_background_grade_finishes(self):
        tasks = TaskManager()
        self.addCleanup(tasks.shutdown)
        started, resume = Event(), Event()

        def grade(*args, **kwargs):
            started.set()
            if not resume.wait(5):
                raise TimeoutError()
            return dict(results=[dict(id='q', page=1, verdict='correct', transcription='a',
                                      mark_box=[.2, .2, .3, .3])], auto_review_summary={})

        cfg = dict(provider='mock', model='test', _grading_mode='fast', key='dummy',
                   parallel_limit=1, _meter={'calls': 0, 'tokens': 0})
        with (patch.object(wf, '_build_grade_connections', return_value=(cfg, None, 'issues')),
              patch.object(wf, 'grade_with_review', side_effect=grade)):
            task = wf.start_grade_task(self.session, tasks, 'batch')
            try:
                self.assertTrue(started.wait(3))
                for i, page in enumerate(self.pages):
                    self.assertEqual(wf.read_extra_media(self.session, 'submission', 0, i)[0], image_bytes(page))
                wf.save_batch_pairing(self.session, 'batch', assignments={'0': 'a'}, absent_student_ids=['b'])
                with self.assertRaises(ProjectConflictError):
                    wf.toggle_submission_excluded(self.session, 'batch', 0, True)
                with self.assertRaises(ProjectConflictError):
                    wf.set_batch_classroom(self.session, 'batch', '')
            finally:
                resume.set()
            for _ in tasks.iter_events(task['id']):
                pass
            self.assertEqual(tasks.get(task['id'])['status'], 'done')
        self.assertEqual(self.session.project['runs'][0]['results'][0]['verdict'], 'correct')
        self.assertEqual(self.sub['student_name'], '测试甲')
        self.assertTrue(wf.pairing_locked(self.sub))
        self.assertEqual(self.session.project['batches'][0]['absent_student_ids'], ['b'])

    def test_failed_save_rolls_back_and_rejects_missing_sheet(self):
        with patch.object(wf, '_checkpoint', side_effect=OSError('模拟保存失败')):
            with self.assertRaises(OSError):
                wf.save_batch_pairing(self.session, 'batch', assignments={'0': 'a'}, absent_student_ids=['b'])
        self.assertNotIn('student_id', self.sub)
        self.assertNotIn('absent_student_ids', self.session.project['batches'][0])
        with self.assertRaises(ValueError):
            wf.save_batch_pairing(self.session, 'batch', assignments={'9': 'b'}, absent_student_ids=[])

    def test_unique_high_confidence_name_wins_over_wrong_student_number(self):
        readings = {0: dict(raw_student_no='02', raw_name='测试甲', name_confidence='high')}
        self.assertEqual(match_roster(readings, self.students)[0]['student_id'], 'a')
