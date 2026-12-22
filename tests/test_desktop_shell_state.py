"""Headless tests for theme tokens and the desktop project state."""
import ctypes
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from core import theme
from core.app_state import DONE, NOT_STARTED, WORKING, compute_step_states, history, read_recent_projects, remember_project


class ThemeTests(unittest.TestCase):
    def test_palette_and_96_144_192_dpi(self):
        self.assertEqual((theme.BG,theme.PANEL,theme.BORDER,theme.BRAND,theme.ACCENT,theme.ACCENT_HOVER),
                         ('#F6F8FA','#FFFFFF','#E2E8F0','#0E232B','#0D9488','#0F766E'))
        self.assertEqual(theme.RADIUS,8)
        self.assertEqual([theme.dpi_pixels(188,dpi) for dpi in (96,144,192)],[188,282,376])
        self.assertEqual(theme.dpi_pixels(0,96),1)
        self.assertIn(theme.BUTTON_HEIGHT,range(34,39))

    def test_windows_dpi_and_legacy_fallback(self):
        old=Mock(return_value=True)
        modern=Mock(return_value=0)
        api=SimpleNamespace(shcore=SimpleNamespace(SetProcessDpiAwareness=modern),
                            user32=SimpleNamespace(SetProcessDPIAware=old))
        with patch.object(sys,'platform','win32'),patch.object(ctypes,'windll',api,create=True):
            self.assertTrue(theme.enable_windows_dpi())
            modern.assert_called_once_with(1);old.assert_not_called()
            modern.side_effect=OSError
            self.assertTrue(theme.enable_windows_dpi())
            old.assert_called_once_with()
        with patch.object(sys,'platform','linux'):
            self.assertFalse(theme.enable_windows_dpi())

    def test_optional_gui_library_fallback(self):
        with patch.dict(sys.modules,{'customtkinter':None}):
            self.assertIsNone(theme.custom_widgets())

    def test_windowed_import_can_report_a_font_fallback_without_stderr(self):
        import builtins
        real_import=builtins.__import__
        library=SimpleNamespace(deactivate_automatic_dpi_awareness=lambda:None,set_appearance_mode=lambda mode:None)
        def import_library(name,*args,**kwargs):
            if name=='customtkinter':
                sys.stderr.write('using compatible drawing')
                return library
            return real_import(name,*args,**kwargs)
        with patch.object(sys,'stderr',None),patch.object(builtins,'__import__',side_effect=import_library):
            self.assertIs(theme.custom_widgets(),library)
            self.assertIsNone(sys.stderr)


class RecentProjectTests(unittest.TestCase):
    def test_reorder_dedupe_cap_and_timestamp(self):
        with TemporaryDirectory() as folder:
            root=Path(folder)
            index=root/'prefs'/'recent_projects.json'
            for n in range(7):
                p=root/f'作业 {n}.gradedesk.json'
                p.write_text('{}',encoding='utf8')
                remember_project(index,p)
            target=root/'作业 3.gradedesk.json'
            remember_project(index,root/'.'/target.name)
            items=read_recent_projects(index)
            self.assertEqual([r['name'] for r in items],['作业 3','作业 6','作业 5','作业 4','作业 2','作业 1','作业 0'])
            self.assertTrue(items[0]['saved_at'])
            self.assertEqual(items[0]['path'],str(target.resolve()))

    def test_damaged_json_and_missing_file_do_not_block_access(self):
        with TemporaryDirectory() as folder:
            root=Path(folder);index=root/'recent.json'
            index.write_text('{broken',encoding='utf8')
            self.assertEqual(read_recent_projects(index),[])
            p=root/'test.gradedesk.json';p.write_text('{}',encoding='utf8');remember_project(index,p)
            p.unlink()
            item=read_recent_projects(index)[0]
            self.assertEqual(item['name'],'test')
            index.write_text(json.dumps([None,{'path':'\0'},item,item]),encoding='utf8')
            self.assertEqual(read_recent_projects(index),[item])

    def test_history_preserves_distinct_projects_with_the_same_filename(self):
        # Exercise parent path normalization even without Windows symlink privileges.
        with TemporaryDirectory() as folder:
            root = Path(folder)
            index = root / 'recent.json'
            projects = [root / '纸羽作业' / unit / '练习.gradedesk.json' for unit in ('一', '二')]
            for project in projects:
                project.parent.mkdir(parents=True)
                project.write_text('{}', encoding='utf8')
            remember_project(index, projects[0])
            with patch.object(Path, 'home', return_value=root / '纸羽作业' / '..'):
                self.assertCountEqual([item['path'] for item in history(index)],
                                      [str(project.resolve()) for project in projects])

    def test_history_dedupes_and_normalizes_symlinked_parent_paths(self):
        with TemporaryDirectory() as folder:
            base=Path(folder)
            real_home=base/'real_home'
            alias_home=base/'alias_home'
            delivered_dir=real_home/'纸羽作业'/'单元'
            delivered_dir.mkdir(parents=True)
            project=delivered_dir/'已核对.gradedesk.json'
            project.write_text('{}',encoding='utf8')
            try:
                alias_home.symlink_to(real_home,target_is_directory=True)
                (real_home/'纸羽作业'/'快捷方式.gradedesk.json').symlink_to(project)
                (real_home/'作业').symlink_to(delivered_dir,target_is_directory=True)
            except (OSError,NotImplementedError):
                self.skipTest('symlink creation unavailable')
            resolved=str(project.resolve())
            index=alias_home/'recent.json'
            alias_project=alias_home/'纸羽作业'/'单元'/'已核对.gradedesk.json'
            with patch.object(Path,'home',return_value=alias_home):
                self.assertEqual([row['path'] for row in history(index)],[resolved])
                remember_project(index,alias_project)
                self.assertEqual([row['path'] for row in history(index)],[resolved])


class StepStateTests(unittest.TestCase):
    def test_empty_and_partial_project(self):
        self.assertEqual(compute_step_states({}),dict(states=(NOT_STARTED,)*5,pending_review=0))
        project=dict(blank=[{}],questions=[{'confirmed':False}],pending_scan={'fronts':[{}]})
        self.assertEqual(compute_step_states(project),
                         dict(states=(DONE,WORKING,WORKING,NOT_STARTED,NOT_STARTED),pending_review=0))

    def test_only_most_recent_current_official_results_and_wait_for_both_faces(self):
        item=dict(verdict='correct',mark_box=[.2,.2,.3,.3],reviewed=True)
        pending={**item,'verdict':'needs_review'}
        project=dict(blank=[{}],questions=[{'confirmed':True}],revision=4,
                     submissions=[dict(batch_id='a',mapping=[1,2]),dict(batch_id='a',excluded=True,mapping=[1])],
                     runs=[dict(submission=0,revision=4,results=[pending,pending]),
                           dict(submission=0,revision=4,results=[pending]),
                           dict(submission=0,revision=3,results=[pending,pending]),
                           dict(submission=0,revision=4,comparison_only=True,results=[pending,pending]),
                           dict(submission=1,revision=4,results=[pending])])
        self.assertEqual(compute_step_states(project),dict(states=(DONE,DONE,DONE,WORKING,NOT_STARTED),pending_review=1))
        project['runs'][1]['results']=[item]
        self.assertEqual(compute_step_states(project),dict(states=(DONE,DONE,DONE,DONE,WORKING),pending_review=0))
        job=dict(batch_id='a',side=1,revision=4,status='教师确认完成')
        project['print_jobs']=[job]
        self.assertEqual(compute_step_states(project)['states'][-1],WORKING)
        project['print_jobs'].append({**job,'side':2})
        self.assertEqual(compute_step_states(project)['states'][-1],DONE)
