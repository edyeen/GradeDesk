"""经典版原题归档入口，仅使用现场生成的匿名试卷和模拟模型。"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
import tkinter as tk
from tkinter import ttk

import fitz
from PIL import Image

from core import dialog_ui, learning_source as src
from core.classrooms import ClassRegister
from core.learning_source_ui import SourceDialog
from core.project_store import load_project
from core.workflow import Workflow
from test_learning_source import exercise, model_result


def find(win, text):
    for child in win.winfo_children():
        if isinstance(child, ttk.Button) and child['text'] == text:
            return child
        if found := find(child, text):
            return found


class ClassicSourceTests(TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.skipTest('Requires Tk display')
        self.addCleanup(self.root.destroy)
        self.root.attributes('-alpha', 0)
        self.root.geometry('250x180+0+0')
        dialog_ui.install(self.root)
        self.root.update()
        self.errors = []
        self.root.report_callback_exception = lambda kind, exc, tb: self.errors.append(exc)
        self.error = self.enterContext(patch('tkinter.messagebox.showerror'))
        self.enterContext(patch('tkinter.messagebox.showinfo'))
        self.yes = self.enterContext(patch('tkinter.messagebox.askyesno', return_value=True))
        self.model = self.enterContext(patch('core.engine.call_model', side_effect=AssertionError('禁止真实请求')))
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.paper = folder / 'test.pdf'
        with fitz.open() as doc:
            doc.new_page().insert_text((40, 60), '1. Which is larger? A. 3/4  B. 2/5')
            doc.save(self.paper)
        self.pick = self.enterContext(patch('tkinter.filedialog.askopenfilenames', return_value=(str(self.paper),)))
        self.db = ClassRegister(folder / 'db.sqlite')
        self.cid = self.db.save_name('模拟班级')
        self.db.replace_students(self.db.list()[0], [dict(id='student', name='甲', number='01')])
        self.batch = dict(id='batch', name='合成练习', classroom=self.db.list()[0])
        self.p = exercise()
        self.p.pop('project_id')
        self.p['batches'] = [self.batch]
        self.p['questions'][0]['group'] = ''
        self.app = app = SimpleNamespace(root=self.root, project=self.p, class_register=self.db, status=Mock(),
            locked=lambda: False, selected_batch=lambda: 'batch', path=folder/'test.gradedesk.json',
            sync_settings=Mock(), settings=lambda: {}, connection_fields=lambda: dict(
                url='https://example.invalid/v1', model='模拟模型', key='mock'))
        app.checkpoint = lambda: Workflow.checkpoint(app)
        app.learning_batch = lambda from_print: Workflow.learning_batch(app, from_print)

    def tearDown(self):
        if self.errors:
            raise self.errors[0]

    def open(self):
        Workflow.archive_learning(self.app)
        self.root.update()
        self.win = self.root.winfo_children()[-1]
        self.win.attributes('-alpha', 0)
        return self.win

    def click(self, win, label):
        button = find(win, label)
        self.assertIsNotNone(button, label)
        self.assertFalse(button.instate(['disabled']), label)
        button.invoke()
        self.root.update()
        if self.errors:
            raise self.errors.pop()

    def edit(self):
        self.click(self.win, '核对原题与能力')
        editor = next(c for c in self.win.winfo_children() if isinstance(c, SourceDialog))
        editor.attributes('-alpha', 0)
        return editor

    def confirm(self, editor):
        editor.ready.set(True)
        self.click(editor, '确认原题')

    def test_legacy_pdf_archive_reopen_once_preserves_pairing_and_teacher_marks(self):
        win = self.open()
        self.assertTrue(find(win, '确认归档').instate(['disabled']))
        editor = self.edit()
        self.assertTrue(editor.confirm.instate(['disabled']))
        self.click(editor, '补传完整试题')
        self.assertEqual(editor.page.get(), '1')
        self.assertIn('3/4', editor.prompt.get('1.0', 'end'))
        self.assertIsNotNone(editor.photo)
        editor.domain.set('数与运算')
        self.confirm(editor)
        self.assertIn('一起填写', self.error.call_args.args[1])
        editor.skill.set('分数大小比较')
        self.confirm(editor)
        self.assertNotIn('learning_source', self.p)
        self.assertFalse(self.db.learning_records(self.cid))
        self.click(win, '确认归档')
        self.model.assert_not_called()
        saved = load_project(self.app.path)
        self.assertEqual(src.confirmed_rows(saved)[0]['skill'], '分数大小比较')
        self.assertEqual(saved['runs'][0]['results'], exercise()['runs'][0]['results'])
        self.assertEqual(saved['submissions'][0]['student_id'], 'student')
        self.assertEqual(saved['questions'][0]['prompt'], '第1题（A/B）')
        self.app.project = saved
        self.click(self.open(), '确认归档')
        records = self.db.learning_records(self.cid)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]['student_id'], 'student')
        self.assertEqual(records[0]['verdict'], 'incorrect')
        self.assertIn('3/4', records[0]['prompt'])
        self.assertEqual(len(self.db.atom_records(self.cid)), 1)

    def test_cancel_at_both_stages_leaves_legacy_project_untouched(self):
        before = deepcopy(self.p)
        win = self.open()
        editor = self.edit()
        self.click(editor, '补传完整试题')
        self.click(editor, '取消')
        self.assertTrue(find(win, '确认归档').instate(['disabled']))
        editor = self.edit()
        self.click(editor, '补传完整试题')
        self.confirm(editor)
        self.click(win, '取消')
        self.assertEqual(self.p, before)
        self.assertFalse(self.app.path.exists())
        self.assertFalse(self.db.learning_records(self.cid))

    def test_image_and_student_source_no_model_and_no_silent_page_defaults(self):
        self.p['context'] = [dict(self.p['blank'][0], card_paper='student')]
        self.open()
        editor = self.edit()
        self.assertEqual(editor.source, 'student')
        editor.clean.set(True)
        editor.suggest()
        self.assertTrue(editor.ai.instate(['disabled']))
        path = self.paper.with_suffix('.png')
        Image.new('RGB', (100, 160), 'white').save(path)
        self.pick.return_value = (str(path), str(path))
        self.click(editor, '补传完整试题')
        self.assertEqual(len(editor.pages), 2)
        self.assertFalse(editor.clean.get())
        self.confirm(editor)
        self.assertIn('所在页', self.error.call_args.args[1])
        editor.view.current(1)
        self.click(editor, '用预览页')
        self.confirm(editor)
        self.assertIn('题干', self.error.call_args.args[1])
        editor.prompt.insert('1.0', '选出较大的数。A. 2/3  B. 1/4')
        self.root.update()
        self.confirm(editor)
        self.click(self.win, '确认归档')
        self.assertEqual(src.confirmed_rows(self.p)[0]['page'], 2)
        self.model.assert_not_called()

    def test_ordinary_exercise_keeps_direct_archive(self):
        self.p['card_mode'] = False
        self.click(self.open(), '确认归档')
        self.assertEqual(len(self.db.learning_records(self.cid)), 1)
        self.assertNotIn('learning_source', self.p)
        self.model.assert_not_called()

    def test_step_one_paper_reusable_grouped_numbers_and_late_question_change(self):
        self.p['context'] = [dict(self.p['blank'][0], card_paper='blank')]
        q = self.p['questions'][0]
        q['group'] = '一'
        self.p['questions'].append(dict(q, id='q2', group='二'))
        self.open()
        editor = self.edit()
        self.assertEqual(editor.source, 'paper')
        self.assertIn('一 · 1', editor.picker.get())
        self.click(editor, '用预览页')
        editor.prompt.insert('1.0', '第一道题目 A. 甲 B. 乙')
        self.click(editor, '下题')
        self.assertIn('二 · 1', editor.picker.get())
        self.confirm(editor)
        self.assertIn('二 · 1', self.error.call_args.args[1])
        self.click(editor, '用预览页')
        editor.prompt.insert('1.0', '第二道题目 A. 甲 B. 乙')
        self.click(editor, '上题')
        self.assertIn('第一道', editor.prompt.get('1.0', 'end'))
        self.confirm(editor)
        self.p['questions'][0]['answer'] = 'B'
        self.click(self.win, '确认归档')
        self.assertIn('变化', self.error.call_args.args[1])
        self.assertFalse(self.db.learning_records(self.cid))
        self.assertNotIn('learning_source', self.p)
        self.model.assert_not_called()

    def ai_draft(self):
        self.open()
        editor = self.edit()
        self.click(editor, '补传完整试题')
        self.assertTrue(editor.ai.instate(['disabled']))
        editor.clean.set(True)
        editor.update_actions()
        self.yes.return_value = False
        self.click(editor, 'AI 匹配与标注')
        self.model.assert_not_called()
        self.yes.return_value = True
        self.model.side_effect = None
        self.model.return_value = model_result([dict(
            ref='T1', group='', label='1', page=1, prompt='建议题干 A. 三 B. 四', domain='数与运算', skill='分数大小比较')])
        return editor

    def start_ai(self, editor):
        # 只推进模拟模型线程，不靠睡眠等待回调。
        with patch('core.learning_source_ui.Thread') as thread, patch.object(editor, 'after') as after:
            editor.suggest()
            thread.call_args.kwargs['target']()
            self.assertTrue(editor.busy)
            editor.timer = None
            return after.call_args.args[1]

    def test_ai_mock_redo_only_clean_explicit_paper_protects_manual_fields(self):
        editor = self.ai_draft()
        editor.prompt.delete('1.0', 'end')
        editor.prompt.insert('1.0', '手填题干和选项 A.1 B.2')
        self.start_ai(editor)()
        config, prompt, images = self.model.call_args.args
        self.assertNotIn('_cache_write', config)
        self.assertNotIn('手填题干', prompt)
        self.assertNotIn('模拟班级', prompt)
        self.assertEqual(len(images), 1)
        self.assertEqual(images[0]['image'], editor.pages[0]['image'])
        self.assertIn('手填题干', editor.prompt.get('1.0', 'end'))
        self.assertEqual(editor.skill.get(), '分数大小比较')
        editor.skill.set('另一个考点')
        self.start_ai(editor)()
        self.assertEqual(editor.skill.get(), '另一个考点')
        self.assertFalse(editor.ready.get())
        self.model.side_effect = OSError('模拟请求失败')
        self.start_ai(editor)()
        self.assertIn('失败', self.error.call_args.args[1])
        self.assertEqual(editor.skill.get(), '另一个考点')
        self.click(editor, '补传完整试题')
        self.assertFalse(editor.clean.get())
        self.assertTrue(editor.ai.instate(['disabled']))
        self.assertFalse(editor.skill.get())
        self.assertNotIn('learning_source', self.p)

    def test_ai_late_answer_cannot_apply_to_other_project(self):
        editor = self.ai_draft()
        done = self.start_ai(editor)
        self.app.project = deepcopy(self.p)
        done()
        self.assertIn('变化', self.error.call_args.args[1])
        self.assertEqual(editor.skill.get(), '')
        self.assertNotIn('learning_source', self.app.project)
        self.assertNotIn('learning_source', self.p)

    def test_ai_cancel_returns_to_unchanged_archive_dialog(self):
        editor = self.ai_draft()
        with patch('core.learning_source_ui.Thread') as thread:
            editor.suggest()
            self.assertIsNotNone(editor.timer)
            self.click(editor, '取消')
            thread.call_args.kwargs['target']()
        self.assertTrue(find(self.win, '确认归档').instate(['disabled']))
        self.assertNotIn('learning_source', self.p)
        self.assertFalse(self.db.learning_records(self.cid))

    def test_reimport_known_student_page_no_ai(self):
        from server import learning_ops
        from server.session import WorkspaceSession
        pages, _ = src.import_pages([str(self.paper)])
        self.p['context'] = [dict(pages[0], card_paper='student')]
        win = self.open()
        editor = self.edit()
        self.click(editor, '补传完整试题')
        self.assertIn('本机', editor.note.get())
        self.assertTrue(editor.ai.instate(['disabled']))
        editor.clean.set(True)
        editor.suggest()
        self.confirm(editor)
        self.click(win, '确认归档')
        session = WorkspaceSession(self.paper.parent)
        session.project = load_project(self.app.path)
        view = learning_ops.prepare_source(session, 'batch')
        self.assertTrue(view['confirmed'])
        self.assertEqual(view['source'], 'student')
        with self.assertRaisesRegex(ValueError, '本机'):
            learning_ops.suggest_source(session, view['token'], True)
        self.model.assert_not_called()

    def test_disk_failure_then_changed_project_cannot_commit(self):
        win = self.open()
        editor = self.edit()
        self.click(editor, '补传完整试题')
        self.confirm(editor)
        with patch.object(self.app, 'checkpoint', side_effect=OSError('模拟存储失败')):
            self.click(win, '确认归档')
        self.assertIn('模拟存储失败', self.error.call_args.args[1])
        self.assertNotIn('project_id', self.p)
        self.assertNotIn('learning_source', self.p)
        self.app.project = deepcopy(self.p)
        self.click(win, '确认归档')
        self.assertIn('变化', self.error.call_args.args[1])
        self.assertNotIn('learning_source', self.app.project)
        self.assertFalse(self.db.learning_records(self.cid))

    def test_broken_old_source_can_be_replaced_without_discarding_on_bad_file(self):
        self.p['learning_source'] = dict(source='import', pages=[{}], signature='old')
        win = self.open()
        self.assertTrue(find(win, '确认归档').instate(['disabled']))
        editor = self.edit()
        self.assertFalse(editor.pages)
        self.click(editor, '补传完整试题')
        self.pick.return_value = (str(self.paper.with_name('not-present.pdf')),)
        self.click(editor, '补传完整试题')
        self.assertEqual(self.error.call_args.args[0], '补传失败')
        self.assertIn('3/4', editor.prompt.get('1.0', 'end'))
        self.confirm(editor)
        self.click(win, '确认归档')
        self.assertEqual(len(self.db.learning_records(self.cid)), 1)

    def test_changed_paper_or_batch_blocks_confirmation(self):
        self.p['context'] = [dict(self.p['blank'][0], card_paper='blank')]
        self.open()
        editor = self.edit()
        self.click(editor, '用预览页')
        editor.prompt.insert('1.0', '第一道题目 A. 甲 B. 乙')
        self.root.update()
        self.p['context'][0]['card_paper'] = 'student'
        self.confirm(editor)
        self.assertIn('变化', self.error.call_args.args[1])
        self.p['context'][0]['card_paper'] = 'blank'
        self.app.selected_batch = lambda: 'other'
        self.confirm(editor)
        self.assertIn('批次', self.error.call_args.args[1])
        self.assertNotIn('learning_source', self.p)
        self.model.assert_not_called()

    def test_small_screen_action_bar(self):
        for scale in (1.33, 2.67):
            self.root.tk.call('tk', 'scaling', scale)
            win = self.open()
            editor = self.edit()
            for window, action in [(win, '确认归档'), (editor, '确认原题')]:
                window.geometry('540x310')
                self.root.update()
                for label in ['取消', action]:
                    button = find(window, label)
                    self.assertTrue(button.winfo_viewable())
                    self.assertLessEqual(button.winfo_rooty()+button.winfo_height(), window.winfo_rooty()+310)
                    self.assertLessEqual(button.winfo_rootx()+button.winfo_width(), window.winfo_rootx()+540)
            editor.close()
            win.destroy()
