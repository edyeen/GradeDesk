import unittest
import tkinter as tk
from tkinter import ttk
from types import SimpleNamespace
from unittest.mock import patch
from core import dialog_ui
from core.classroom_ui import ClassroomWindow
from app import App


def children(parent):
    for child in parent.winfo_children():
        yield child
        yield from children(child)


class DialogTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root=tk.Tk()
        except tk.TclError:
            self.skipTest('Requires Tk display')
        self.addCleanup(self.root.destroy)
        self.root.geometry('240x160+0+0')
        self.root.attributes('-alpha',0)
        dialog_ui.install(self.root)
        self.root.update()
        self.root.app=SimpleNamespace(tree=lambda *a:App.tree(None,*a))

    def test_import(self):
        for scale in (1.33,2.0,2.67):
            self.root.tk.call('tk','scaling',scale)
            ClassroomWindow.preview_import(self.root,dict(name='Test',students=[]),
                                           {'Sheet1':[['学号','姓名'],['01','示例']]})
            self.root.update()
            win=self.root.winfo_children()[-1]
            win.geometry('540x310')
            self.root.update()
            button=next(c for c in children(win) if isinstance(c,ttk.Button) and c['text']=='确认导入')
            self.assertTrue(button.winfo_viewable())
            self.assertLessEqual(button.winfo_rooty()+button.winfo_height(),win.winfo_rooty()+310)
            self.assertFalse(button.instate(['disabled']))
            win.destroy()

    def test_batch_import_preview_keeps_action_bar_visible(self):
        plan = [
            {
                'sheet_name': f'五年级{i}班',
                'class_name': f'五年级{i}班',
                'status': 'ready',
                'action': 'create',
                'count': 2,
                'samples': [{'number': '01', 'name': '示例甲'}, {'number': '02', 'name': '示例乙'}],
                'conflicts': [],
                'reason': None,
            }
            for i in range(1, 5)
        ]
        for scale in (1.33, 2.0, 2.67):
            self.root.tk.call('tk', 'scaling', scale)
            ClassroomWindow.preview_batch_import(self.root, plan)
            self.root.update()
            win = self.root.winfo_children()[-1]
            win.geometry('540x310')
            self.root.update()
            button = next(c for c in children(win) if isinstance(c, ttk.Button) and c['text'] == '确认批量导入')
            self.assertTrue(button.winfo_viewable())
            self.assertLessEqual(button.winfo_rooty() + button.winfo_height(), win.winfo_rooty() + 310)
            self.assertFalse(button.instate(['disabled']))
            win.destroy()

    def test_batch_confirm_rejects_changed_source_and_new_class_in_another_window(self):
        import tempfile
        from pathlib import Path
        from core.classrooms import ClassRegister, plan_batch_class_import

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        register = self.root.app.class_register = ClassRegister(root / 'classes.db')
        other = ClassRegister(register.path)
        sheets = {'新班': [['姓名'], ['示例甲']], '目标班': [['姓名'], ['示例乙']]}
        plan = plan_batch_class_import(sheets, register.list(include_archived=True))
        ClassroomWindow.preview_batch_import(self.root, plan, source=('anonymous.xlsx', sheets))
        self.root.update()
        win = self.root.winfo_children()[-1]
        button = next(c for c in children(win) if isinstance(c, ttk.Button) and c['text'] == '确认批量导入')
        with (patch('core.classroom_ui.read_roster', side_effect=[{}, sheets]),
              patch('core.classroom_ui.messagebox.showerror') as error):
            button.invoke()
            self.assertIn('名单文件', error.call_args.args[1])
            self.assertEqual(register.list(), [])
            other.save_name('目标班')
            button.invoke()
            self.assertEqual(error.call_count, 2)
            self.assertIn('重新预览', error.call_args.args[1])
            self.assertEqual([c['name'] for c in other.list()], ['目标班'])
            self.assertEqual(other.list()[0]['students'], [])

    def test_oversized(self):
        with patch.object(dialog_ui,'bounds',return_value=(610,420)):
            win=tk.Toplevel(self.root)
            win.geometry('1300x980')
            body=dialog_ui.form(win)
            ttk.Frame(body,width=930,height=900).pack()
            bar=dialog_ui.action_bar(win)
            ttk.Button(bar,text='OK').pack()
            self.root.update()
            self.assertLessEqual(win.winfo_height(),420)
            self.assertLessEqual(win.winfo_width(),610)
            self.assertTrue(bar.winfo_viewable())
            self.assertLess(body.master.yview()[1],1)
            self.assertLess(body.master.xview()[1],1)
            body.master.yview_moveto(1)
            self.root.update()
            self.assertEqual(body.master.yview()[1],1)

    def test_growing_form(self):
        win=tk.Toplevel(self.root)
        win.geometry('450x300')
        body=dialog_ui.form(win)
        ttk.Label(body,text='Start').pack()
        self.root.update()
        self.assertEqual(body.master.yview()[1],1)
        ttk.Frame(body,height=550,width=100).pack()
        self.root.update()
        self.assertLess(body.master.yview()[1],1)
