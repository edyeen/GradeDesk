"""同一文件等长改写、还原 mtime 后仍须保护教师批注，全部为临时合成记录。"""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MethodType, SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from app import App
from core import project_store as store
from core.workflow import Workflow
from server.session import ProjectConflictError, WorkspaceSession


class ReviewStoreConflicts(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / 'work.gradedesk.json'
        self.sidecar = store._review_path(self.path)
        if os.name != 'nt':
            # POSIX 的 ctime 随写入变化且无法用 utime 还原，只模拟 Windows 的创建时间语义。
            stamp = store._file_stamp
            self.enterContext(patch.object(store, '_file_stamp',
                lambda st: (*stamp(st)[:2], 123, st.st_ino)))
        self.project = store.new_project()
        self.row = dict(id='q', verdict='correct', transcription='old')
        self.run = dict(submission=0, revision=1, results=[self.row])
        self.project.update(project_id='test', revision=1, notes='old', runs=[self.run])
        self.base = store.write_project(self.path, self.project)
        self.row.update(verdict='incorrect', teacher_verdict=True)
        store.write_review_edits(self.path, self.project, self.run, [self.row], expected_base=self.base)
        self.journal = store.review_sidecar_signature(self.path)

    def rewrite(self, path):
        before = path.stat()
        original = path.read_bytes()
        changed = original.replace(b'"old"', b'"new"', 1)
        self.assertNotEqual(changed, original)
        with path.open('r+b') as stream:
            stream.write(changed)
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertEqual(store._file_stamp(path.stat()), store._file_stamp(before))
        self.assertEqual(path.read_bytes(), changed)
        return changed

    def test_same_stamp_project_not_restored_or_overwritten(self):
        desktop = WorkspaceSession(self.root / 'desktop')
        desktop.open_project(str(self.path))
        old = self.sidecar.read_bytes()
        new = self.rewrite(self.path)
        self.assertNotEqual(store.review_file_signature(self.path)['sha256'], self.base['sha256'])
        notices = []
        reopened = store.load_project(self.path, review_notice=notices.append)
        self.assertEqual(reopened['runs'][0]['results'][0]['verdict'], 'correct')
        self.assertTrue(notices)
        with self.assertRaises(OSError):
            store.write_review_edits(self.path, self.project, self.run, [self.row], expected_base=self.base)
        with self.assertRaises(ProjectConflictError) as conflict:
            desktop.checkpoint()
        self.assertEqual(conflict.exception.code, 'project_file_conflict')
        other = WorkspaceSession(self.root / 'reopen')
        self.assertTrue(other.open_project(str(self.path))['notices'])
        self.assertEqual(other.project['runs'][0]['results'][0]['verdict'], 'correct')
        with self.assertRaises(ProjectConflictError):
            other.save_project()
        self.assertEqual(self.path.read_bytes(), new)
        self.assertEqual(self.sidecar.read_bytes(), old)

    def test_same_stamp_external_journal_blocks_save_and_cleanup(self):
        desktop = WorkspaceSession(self.root / 'desktop')
        desktop.open_project(str(self.path))
        old = self.path.read_bytes()
        new = self.rewrite(self.sidecar)
        self.assertFalse(store.clear_review_edits_if_matches(self.path, self.journal))
        with self.assertRaisesRegex(OSError, '批注记录'):
            store.write_review_edits(self.path, self.project, self.run, [self.row],
                                     expected_base=self.base, expected_sidecar=self.journal)
        with self.assertRaises(ProjectConflictError) as conflict:
            desktop.save_project()
        self.assertEqual(conflict.exception.code, 'review_sidecar_conflict')
        self.assertEqual(self.path.read_bytes(), old)
        self.assertEqual(self.sidecar.read_bytes(), new)
        desktop.open_project(str(self.path), discard_unsaved=True)
        self.assertEqual(desktop.project['runs'][0]['results'][0]['transcription'], 'new')
        desktop.save_project()
        self.assertFalse(self.sidecar.exists())
        self.assertEqual(store.load_project(self.path)['runs'][0]['results'][0]['transcription'], 'new')

    def test_classic_checks_its_own_last_journal_on_incremental_and_full_save(self):
        app = SimpleNamespace(path=None, autosave_path=self.root / 'draft.json', locked=lambda: False,
                              save_before_replacing=lambda: True, status=Mock(), sync_settings=Mock(),
                              local_preferences=Mock(), reviewpane=Mock(), close_print_calibration=Mock(),
                              close_stat_sheet=Mock(), refresh_subject=Mock(), teacher_answers=Mock(),
                              restore_settings=Mock(), refresh=Mock(), shell=Mock())
        app.load_into_app = MethodType(App.load_into_app, app)
        with patch('app.messagebox.showerror') as notice:
            App.open_project(app, self.path)
            notice.assert_not_called()
        run = app.project['runs'][0]
        row = run['results'][0]
        row.update(reviewed=True)
        Workflow.checkpoint_review(app, run, [row])
        new = self.rewrite(self.sidecar)
        with self.assertRaises(OSError):
            Workflow.checkpoint_review(app, run, [row])
        with self.assertRaises(OSError):
            Workflow.checkpoint(app)
        with patch('app.messagebox.showerror') as notice:
            self.assertFalse(App.save_to(app, self.path))
            notice.assert_called_once()
        self.assertEqual(self.sidecar.read_bytes(), new)
        with patch('app.messagebox.showerror') as notice:
            App.open_project(app, self.path)
            self.assertTrue(App.save_to(app, self.path))
            notice.assert_not_called()
        self.assertFalse(self.sidecar.exists())
        self.assertEqual(store.load_project(self.path)['runs'][0]['results'][0]['transcription'], 'new')

    def test_change_before_atomic_replace_preserves_both_files(self):
        # 临时文件已写完但尚未替换，模拟另一个窗口在此时提交。
        old_main, old_journal = self.path.read_bytes(), self.sidecar.read_bytes()
        fsync = os.fsync
        for target in (self.path, self.sidecar):
            for incremental in (True, False):
                with self.subTest(target=target.name, incremental=incremental):
                    def sync(fd):
                        fsync(fd)
                        self.rewrite(target)
                    with patch.object(os, 'fsync', side_effect=sync), self.assertRaises(OSError):
                        if incremental:
                            store.write_review_edits(self.path, self.project, self.run, [self.row],
                                                     expected_base=self.base)
                        else:
                            store.write_project(self.path, self.project, expected_base=self.base,
                                                expected_sidecar=self.journal)
                    for path, raw in ((self.path,old_main), (self.sidecar,old_journal)):
                        expected = raw.replace(b'"old"', b'"new"', 1) if path == target else raw
                        self.assertEqual(path.read_bytes(), expected)
                    with target.open('r+b') as stream:
                        stream.write(old_main if target == self.path else old_journal)

    def test_save_as_rechecks_sidecar_after_comparing_rows(self):
        read = store._read_review_edits
        def change_after_read(*args, **kwargs):
            runs = read(*args, **kwargs)
            self.rewrite(self.sidecar)
            return runs
        with patch.object(store, '_read_review_edits', side_effect=change_after_read):
            store.clear_merged_review_edits(self.path, self.project, self.base)
        self.assertIn(b'"new"', self.sidecar.read_bytes())

    def test_desktop_retries_same_stamp_edit_during_open(self):
        desktop = WorkspaceSession(self.root / 'desktop')
        def change_after_load(*args, **kwargs):
            data = store.load_project(*args, **kwargs)
            if loader.call_count == 1:
                self.rewrite(self.sidecar)
            return data
        with patch('server.session.load_project', side_effect=change_after_load) as loader:
            desktop.open_project(str(self.path))
        self.assertEqual(loader.call_count, 2)
        self.assertEqual(desktop.project['runs'][0]['results'][0]['transcription'], 'new')

    def test_classic_does_not_pair_new_baseline_with_stale_data(self):
        for target in (self.path, self.sidecar):
            for phase in ('open', 'reopen', 'prompt', 'draft'):
                with self.subTest(target=target.name, phase=phase):
                    original = target.read_bytes()
                    current = store.new_project()
                    previous = self.path if phase == 'reopen' else None
                    app = SimpleNamespace(path=previous, project=current, _review_file_baseline=self.base,
                        autosave_path=self.path if phase == 'draft' else self.root / 'draft.json',
                        locked=lambda:False, load_into_app=Mock(), status=Mock())
                    def change_after_load(*args, **kwargs):
                        data = store.load_project(*args, **kwargs)
                        if phase == 'open' or (phase == 'reopen' and loader.call_count == 2):
                            self.rewrite(target)
                        return data
                    def accept(*args):
                        if phase in ('draft', 'prompt'):
                            self.rewrite(target)
                        return True
                    app.save_before_replacing = accept
                    with patch('app.load_project', side_effect=change_after_load) as loader, \
                            patch('app.messagebox.askyesno', side_effect=accept), \
                            patch('app.messagebox.showerror') as error:
                        if phase == 'draft':
                            App.recover_draft(app)
                        else:
                            App.open_project(app, self.path)
                    self.assertEqual(loader.call_count, 2 if phase == 'reopen' else 1)
                    error.assert_called_once()
                    self.assertIn('已变化', error.call_args.args[1])
                    app.load_into_app.assert_not_called()
                    self.assertIs(app.project, current)
                    self.assertIs(app._review_file_baseline, self.base)
                    self.assertEqual(app.path, previous)
                    self.assertIn(b'"new"', target.read_bytes())
                    target.write_bytes(original)

    def test_cleanup_keeps_assets_after_same_stamp_change_and_draft_with_journal(self):
        store.clear_draft(self.path, self.project)
        self.assertTrue(self.path.exists())
        self.assertTrue(self.sidecar.exists())
        root = store.asset_directory(self.path)
        root.mkdir(exist_ok=True)
        asset = root / '0123456789abcdef.png'
        asset.write_bytes(b'anonymous')
        cleanup = store.clean_assets
        def change_before_cleanup(*args, **kwargs):
            self.rewrite(self.path)
            cleanup(*args, **kwargs)
        with patch.object(store, 'clean_assets', side_effect=change_before_cleanup):
            store.write_project(self.path, self.project, expected_base=self.base, expected_sidecar=self.journal)
        self.assertTrue(asset.exists())

    def test_large_legacy_incremental_commit_streams_manifest_once(self):
        target = self.root / 'legacy.json'
        store.write_json_atomic(target,dict(self.project,version=1,records=[{'text':'x'*2_000_000}]))
        base = store.review_file_signature(target,self.project)
        with patch.object(store.hashlib, 'file_digest', wraps=store.hashlib.file_digest) as digest:
            store.write_review_edits(target,self.project,self.run,[self.row],expected_base=base)
        self.assertEqual([Path(c.args[0].name) for c in digest.call_args_list], [target.resolve()])
        self.assertEqual(store.review_file_signature(target,self.project),base)
