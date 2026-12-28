"""Anonymous regressions for scorecards, statistics and personal learning records."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock
from types import SimpleNamespace
import unittest

from core.classrooms import ClassRegister
from core.layout import output_issue
from core.learning import assignment_snapshot
from core.project_stats import attendance_summary, project_statistics
from core.project_store import load_project, new_project, write_project
from core.roster_matcher import apply_roster_results, switch_class
from core.scorecard import collect
from server.review_print_ops import archive_batch_to_learning


class RecordConsistency(unittest.TestCase):
    def setUp(self):
        self.room = dict(id='c', name='示例班', students=[dict(id='s', name='示例甲', number='01')])
        self.batch = dict(id='b', classroom=dict(id='c', name='示例班'))
        self.sub = dict(id='paper', batch_id='b', mapping=[1], student_id='s',
                        student_binding_locked=True, student_match_status='confirmed')
        self.q = dict(id='Q1', label='第1题', page=1, type='choice', answer='A', option_letters=['A','B'])
        self.r = dict(id='Q1', page=1, verdict='correct', transcription='A', reviewed=True)
        self.run = dict(submission=0, revision=0, results=[self.r])
        self.p = new_project()
        self.p.update(questions=[self.q], batches=[self.batch], submissions=[self.sub], runs=[self.run])

    def snapshot(self):
        return assignment_snapshot(self.p, self.batch, self.room, '示例作业', '2026-12-21')[1:]

    def assert_pending(self, message):
        with self.assertRaisesRegex(ValueError, message):
            collect(self.p, self.batch, self.room)
        rows, counts = self.snapshot()
        self.assertEqual((rows, counts['pending']), ([], 1))
        stats = project_statistics(self.p)
        self.assertEqual((stats['average'], stats['complete'], stats['pending']), (None, 0, 1))
        item, = stats['items']
        self.assertEqual((item['rate'], item['wrong'], sum(item['choice_counts'].values())), (None, 0, 0))

    def test_answer_change_blocks_old_credit_until_regraded(self):
        self.assertEqual(collect(self.p, self.batch, self.room)[2], [1])
        self.q.update(answer='B', region_version=1)
        self.r.update(answer_stale=True, region_stale=True, reviewed=False)
        self.assert_pending('示例班.*原纸 001.*第1题.*Q1.*参考答案.*单题重批')
        self.r.update(answer_stale=False, region_stale=False, region_version=1, reviewed=True, verdict='incorrect')
        self.assertEqual(collect(self.p, self.batch, self.room)[2], [0])
        self.assertEqual(project_statistics(self.p)['average'], 0)
        self.assertEqual(self.snapshot()[0][0]['verdict'], 'incorrect')

    def test_stale_manual_decision_is_preserved_but_needs_confirmation(self):
        self.r.update(teacher_verdict=True, verdict='partial', score_ratio=.5, answer_stale=True)
        original = deepcopy(self.r)
        self.assert_pending('教师改判.*确认是否沿用')
        self.assertEqual(original, self.r)
        self.r.pop('answer_stale')
        self.q['region_version'] = 1
        self.r.update(region_version=1, auto_approved=True)
        self.assert_pending('确认是否沿用')
        self.r.pop('auto_approved')
        self.assertEqual(collect(self.p, self.batch, self.room)[2], [.5])
        self.assertEqual(project_statistics(self.p)['average'], .5)
        self.assertEqual(self.snapshot()[0][0]['verdict'], 'partial')

    def test_reopen_preserves_unconfirmed_binding_and_detects_missing_new_version(self):
        self.q['region_version'] = 1
        self.sub.update(student_binding_locked=False, student_match_status='matched')
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'anonymous.json'
            write_project(path, self.p)
            self.p = load_project(path)
        self.assertEqual(self.snapshot()[1]['unconfirmed'], 1)
        self.p['submissions'][0].update(student_binding_locked=True, student_match_status='confirmed')
        self.assert_pending('版本已变更')

    def test_review_version_mapping_and_independent_holds(self):
        for change in (dict(region_stale=True), dict(region_version=1), dict(verdict_region_version=1),
                       dict(transcription_region_version=1), dict(reviewed=False), dict(page=2),
                       dict(incomplete_review_hold=True), dict(transcription_needs_verdict=True)):
            with self.subTest(change=change):
                self.run['results'] = [dict(self.r, **change)]
                self.assert_pending('示例班.*Q1')
        self.run['results'] = [self.r]
        self.sub['mapping'] = [2]
        self.assert_pending('页码')
        self.sub['mapping'] = [1]
        self.run.update(grading_mode='precise', dual_review={'items': {'Q1': {'state': 'missing'}}})
        self.assert_pending('独立复判')

    def test_position_only_does_not_clear_print_hold_or_lose_confirmed_score(self):
        self.r.update(position_pending=True, geometry_review=True, mark_box=None)
        for teacher in (False, True):
            self.r.update(teacher_verdict=teacher, reviewed=not teacher)
            self.assertEqual(collect(self.p, self.batch, self.room)[2], [1])
            self.assertEqual(project_statistics(self.p)['average'], 1)
            self.assertEqual(len(self.snapshot()[0]), 1)
            self.assertEqual(output_issue(self.r), '位置待确认')
        self.r.update(teacher_verdict=False)
        self.assert_pending('尚未复核')

    def test_automatic_pairing_anonymous_until_saved_and_legacy_ids_retained(self):
        self.sub.update(student_binding_locked=False, student_match_status='matched')
        self.assertIsNone(output_issue(self.r))
        rows, tail, rates = collect(self.p, self.batch, self.room)
        self.assertEqual((rows[0][2], tail, rates), ('卷001', [('示例甲', '待确认')], [1]))
        group, = attendance_summary(self.p, [self.room])['classes']
        self.assertEqual((group['submitted'], group['unpaired_papers'], group['absent']), (0, 1, []))
        self.assertEqual(self.snapshot(), ([], {'unbound': 1, 'unconfirmed': 1}))
        self.sub.pop('student_binding_locked')
        self.assertFalse(self.snapshot()[0])
        self.sub.pop('student_match_status')
        self.assertEqual(self.snapshot()[0][0]['student_id'], 's')
        self.assertEqual(collect(self.p, self.batch, self.room)[0][0][2], '示例甲')
        self.sub.update(student_binding_locked=False, student_match_status='confirmed')
        self.assertFalse(self.snapshot()[0])

    def test_late_same_name_match_rebind_and_class_switch(self):
        self.room['students'].append(dict(id='t', name='示例甲', number='02'))
        self.sub.update(late_submission=True, student_binding_locked=False)
        self.batch['absent_student_ids'] = ['t']
        apply_roster_results(self.p, self.batch, self.room, {0: dict(raw_name='示例甲', raw_student_no='02')},
                             refresh_unlocked=True)
        self.assertEqual(self.sub['student_id'], 't')
        self.assertFalse(self.snapshot()[0])
        self.sub.update(student_id='s', student_binding_locked=True, student_match_status='confirmed')
        self.assertEqual(self.snapshot()[0][0]['student_id'], 's')
        other = dict(self.room, id='other', name='另一班')
        switch_class(self.p, self.batch, other)
        with self.assertRaisesRegex(ValueError, '班级'):
            self.snapshot()
        self.assertFalse(assignment_snapshot(self.p, self.batch, other, '作业', '2026-12-21')[1])
        switch_class(self.p, self.batch, self.room)
        self.assertEqual(self.snapshot()[0][0]['student_id'], 's')

    def test_mixed_papers_duplicate_and_exclusion(self):
        other = dict(self.sub, id='second', student_binding_locked=False, student_match_status='matched')
        self.p['submissions'].append(other)
        self.p['runs'].append(dict(self.run, submission=1))
        rows, counts = self.snapshot()
        self.assertEqual((len(rows), counts['unbound']), (1, 1))
        other.update(student_binding_locked=True, student_match_status='confirmed')
        with self.assertRaisesRegex(ValueError, '多份卷'):
            self.snapshot()
        other['excluded'] = True
        self.assertEqual(len(self.snapshot()[0]), 1)

    def test_archive_api_requires_confirmation_and_replaces_rebound_record(self):
        with TemporaryDirectory() as folder:
            repo = ClassRegister(Path(folder) / 'anonymous.sqlite3')
            cid = repo.save_name('示例班')
            repo.replace_students(repo.list()[0], [*self.room['students'], dict(id='t', name='示例乙', number='02')])
            self.batch['classroom']['id'] = cid
            session = SimpleNamespace(project=self.p, class_register=repo, _lock=RLock())
            self.sub.update(student_binding_locked=False, student_match_status='matched')
            with self.assertRaisesRegex(ValueError, '尚未确认归属'):
                archive_batch_to_learning(session, batch_id='b')
            self.assertFalse(repo.learning_records(cid))
            self.sub.update(student_binding_locked=True, student_match_status='confirmed')
            for sid in ('s', 't'):
                self.sub['student_id'] = sid
                self.assertEqual(archive_batch_to_learning(session, batch_id='b')['saved_rows'], 1)
                row, = repo.learning_records(cid)
                self.assertEqual(row['student_id'], sid)
