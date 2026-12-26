"""Desktop windows for class management and roster import."""

from collections import Counter
import sqlite3
from core import dialog_ui
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
import zipfile

from core.classrooms import (
    plan_batch_class_import,
    read_roster,
    reconcile_students,
    roster_rows,
    write_roster_template,
)


def save_roster_template(parent):
    path = filedialog.asksaveasfilename(
        parent=parent, title='保存名单模板', initialfile='班级名单导入模板.xlsx',
        defaultextension='.xlsx', filetypes=[('Excel 工作簿', '*.xlsx')])
    if not path:
        return
    try:
        saved = write_roster_template(path)
        messagebox.showinfo(
            '模板已保存',
            f'已保存到 {saved}\n单班导入可直接填写「名单」页；多班批量导入可将工作表重命名为班级名并复制多个工作表后点击「批量导入班级」。',
            parent=parent,
        )
    except OSError as exc:
        messagebox.showerror('无法保存模板', str(exc), parent=parent)


class ClassroomWindow(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app.root)
        self.app = app
        self.title('班级管理')
        self.transient(app.root)
        self.minsize(700, 420)
        self.geometry('850x540')
        body = dialog_ui.form(self,16)
        header = ttk.Frame(body)
        header.pack(fill='x', pady=(0, 10))
        ttk.Label(header, text='班级管理', style='Title.TLabel').pack(side='left')
        ttk.Button(header, text='批量导入班级', style='Primary.TButton',
                   command=self.batch_import_classes).pack(side='right')
        ttk.Button(header, text='下载名单模板', command=lambda: save_roster_template(self)).pack(side='right', padx=(0, 6))
        self.archived = tk.BooleanVar(self)
        ttk.Checkbutton(header, text='显示已归档班级', variable=self.archived,
                        command=self.refresh).pack(side='right', padx=10)

        columns = ttk.Frame(body)
        columns.pack(fill='both', expand=True)
        classes = ttk.Frame(columns, padding=10, style='Card.TFrame')
        classes.pack(side='left', fill='y', padx=(0, 10))
        buttons = ttk.Frame(classes)
        buttons.pack(fill='x')
        ttk.Button(buttons, text='新建班级', command=self.save_name).pack(side='left')
        self.rename_button = ttk.Button(buttons, text='重命名', command=lambda: self.save_name(True))
        self.rename_button.pack(side='left', padx=5)
        self.class_list = tk.Listbox(classes, exportselection=False, width=23, activestyle='none',
                                     relief='flat', highlightthickness=0)
        self.class_list.pack(fill='both', expand=True, pady=8)
        self.class_list.bind('<<ListboxSelect>>', self.show_class)
        self.archive_button = ttk.Button(classes, text='归档班级', command=self.toggle_archive)
        self.archive_button.pack(side='bottom',fill='x',before=self.class_list)

        right = ttk.Frame(columns, padding=13, style='Card.TFrame')
        right.pack(side='left', fill='both', expand=True)
        self.heading = tk.StringVar(self)
        ttk.Label(right, textvariable=self.heading, style='CardTitle.TLabel').pack(anchor='w')
        self.class_list.configure(height=5)
        self.students = app.tree(right, ['number', 'name'], ['学号／序号', '姓名'], [125, 195])
        self.students.configure(height=5)
        footer = ttk.Frame(right)
        footer.pack(side='bottom',fill='x',before=right.pack_slaves()[0])
        self.import_button = ttk.Button(footer, text='导入名单', style='Primary.TButton', command=self.import_students)
        self.import_button.pack(side='right')
        self.roster_online=tk.BooleanVar(self,value=app.settings().get('roster_online',True))
        ttk.Checkbutton(footer,text='本项目默认联网识别卷头',variable=self.roster_online,
                        command=self.save_roster_route).pack(side='left')
        self.classes = []
        self.refresh()
        self.bind('<Escape>', lambda e: self.destroy())
        self.grab_set()

    def save_roster_route(self):
        settings=self.app.settings()
        previous=settings.get('roster_online',True)
        settings['roster_online']=self.roster_online.get()
        try:self.app.checkpoint()
        except OSError as exc:
            settings['roster_online']=previous
            self.roster_online.set(previous)
            messagebox.showerror('无法保存识别设置',str(exc),parent=self)

    def selected_class(self):
        selected = self.class_list.curselection()
        return self.classes[selected[0]] if selected else None

    def refresh(self, preferred_id=None):
        previous = self.selected_class()
        if preferred_id is None and previous:
            preferred_id = previous['id']
        try:
            self.classes = self.app.class_register.list(self.archived.get())
        except (OSError, sqlite3.Error, ValueError) as exc:
            messagebox.showerror('无法打开班级名单', str(exc), parent=self)
            return
        self.class_list.delete(0, 'end')
        for c in self.classes:
            self.class_list.insert('end', c['name'] + ('（已归档）' if c['archived'] else ''))
        if self.classes:
            index = next((i for i, c in enumerate(self.classes) if c['id'] == preferred_id), 0)
            self.class_list.selection_set(index)
            self.class_list.see(index)
        self.show_class()
        self.app.refresh_batch_class()
        self.app.shell.refresh_classes()

    def show_class(self, event=None):
        c = self.selected_class()
        self.students.delete(*self.students.get_children())
        if c:
            self.heading.set(f"{c['name']} · {len(c['students'])} 人")
            for student in c['students']:
                self.students.insert('', 'end', values=(student['number'], student['name']))
        else:
            self.heading.set('先新建班级，再导入名单')
        self.rename_button.configure(state='normal' if c else 'disabled')
        self.archive_button.configure(state='normal' if c else 'disabled',
                                      text='恢复班级' if c and c['archived'] else '归档班级')
        self.import_button.configure(state='normal' if c and not c['archived'] else 'disabled')

    def save_name(self, rename=False):
        c = self.selected_class() if rename else None
        new = simpledialog.askstring('重命名班级' if rename else '新建班级', '班级名称',
                                     initialvalue=c['name'] if c else '', parent=self)
        if new is not None:
            self.apply(lambda: self.app.class_register.save_name(new, c['id'] if c else None))

    def toggle_archive(self):
        c = self.selected_class()
        if c and (c['archived'] or messagebox.askyesno('归档班级', f"归档「{c['name']}」？可在已归档班级中恢复。", parent=self)):
            self.apply(lambda: self.app.class_register.archive(c['id'], not c['archived']))

    def apply(self, action):
        try:
            class_id = action()
        except (OSError, sqlite3.Error, ValueError) as exc:
            messagebox.showerror('无法保存班级', str(exc), parent=self)
            return False
        self.refresh(class_id)
        return True

    def import_students(self):
        c = self.selected_class()
        if not c or c['archived']:
            return
        path = filedialog.askopenfilename(parent=self, title='选择名单',
                                          filetypes=[('班级名单', '*.xlsx *.csv'), ('Excel 工作簿', '*.xlsx'), ('CSV', '*.csv')])
        if not path:
            return
        try:
            sheets = read_roster(path)
        except (OSError, ValueError, KeyError, zipfile.BadZipFile, ImportError) as exc:
            messagebox.showerror('无法读取名单', str(exc), parent=self)
            return
        if not sheets:
            messagebox.showerror('无法读取名单', '文件里没有可用的工作表。', parent=self)
            return
        self.preview_import(c, sheets)

    def preview_import(self, classroom, sheets):
        dialog = tk.Toplevel(self)
        dialog.title('导入名单预览')
        dialog.transient(self)
        dialog.geometry('620x505')
        body=dialog_ui.form(dialog,14)
        ttk.Label(body, text=f"导入到 {classroom['name']}", style='Title.TLabel').pack(anchor='w')
        row = ttk.Frame(body)
        row.pack(fill='x', pady=(8, 0))
        ttk.Label(row, text='工作表').pack(side='left')
        sheet = ttk.Combobox(row, values=list(sheets), state='readonly', width=29)
        sheet.current(0)
        sheet.pack(side='left', padx=8)
        note = tk.StringVar(dialog)
        ttk.Label(body, textvariable=note, wraplength=550, justify='left').pack(anchor='w', pady=(8, 0))
        if classroom['students']:
            ttk.Label(body, text=f"当前名单有 {len(classroom['students'])} 人。确认后会用预览中的名单更新全班。",
                      style='Muted.TLabel').pack(anchor='w', pady=(4, 0))
        preview = self.app.tree(body, ['number', 'name', 'state'], ['学号／序号', '姓名', '提示'], [125, 190, 120])
        preview.configure(height=5)
        footer = dialog_ui.action_bar(dialog)
        incoming = []

        def check_sheet(event=None):
            preview.delete(*preview.get_children())
            incoming.clear()
            try:
                incoming.extend(roster_rows(sheets[sheet.get()]))
            except ValueError as exc:
                note.set(str(exc))
                confirm.configure(state='disabled')
                return
            names = Counter(s['name'] for s in incoming)
            duplicates = sum(n for n in names.values() if n > 1)
            for s in incoming:
                preview.insert('', 'end', values=(s['number'], s['name'], '同名' if names[s['name']] > 1 else ''))
            note.set(f'找到 {len(incoming)} 人。' + (f'其中 {duplicates} 人有同名记录，请核对学号。' if duplicates else ''))
            confirm.configure(state='normal')

        def close():
            dialog.destroy()
            self.grab_set()

        def commit():
            if not incoming:
                return
            students = reconcile_students(classroom['students'], incoming)
            if self.apply(lambda: self.app.class_register.replace_students(classroom, students)):
                close()

        ttk.Button(footer, text='取消', command=close).pack(side='left')
        confirm = ttk.Button(footer, text='替换本班名单' if classroom['students'] else '确认导入',
                             style='Primary.TButton', command=commit)
        confirm.pack(side='right')
        sheet.bind('<<ComboboxSelected>>', check_sheet)
        dialog.protocol('WM_DELETE_WINDOW', close)
        dialog.bind('<Escape>', lambda e: close())
        check_sheet()
        dialog.grab_set()

    def batch_import_classes(self):
        path = filedialog.askopenfilename(
            parent=self,
            title='选择包含多个班级工作表的 Excel 文件',
            filetypes=[('Excel 工作簿', '*.xlsx')],
        )
        if not path:
            return
        try:
            sheets = read_roster(path)
        except (OSError, ValueError, KeyError, zipfile.BadZipFile, ImportError) as exc:
            messagebox.showerror('无法读取名单', str(exc), parent=self)
            return
        if not sheets:
            messagebox.showerror('无法读取名单', '文件里没有可用的工作表。', parent=self)
            return
        try:
            existing = self.app.class_register.list(include_archived=True)
        except (OSError, sqlite3.Error, ValueError) as exc:
            messagebox.showerror('无法读取现有班级', str(exc), parent=self)
            return
        plan = plan_batch_class_import(sheets, existing)
        self.preview_batch_import(plan, source=(path, sheets))

    def preview_batch_import(self, plan, *, source=None):
        dialog = tk.Toplevel(self)
        dialog.title('批量导入班级预览')
        dialog.transient(self)
        dialog.geometry('680x500')
        body = dialog_ui.form(dialog, 14)
        ttk.Label(body, text='按工作表名称批量创建班级并导入学生名单', style='Title.TLabel').pack(anchor='w')
        ready = [item for item in plan if item['status'] == 'ready']
        created = sum(1 for item in ready if item['action'] == 'create')
        updated = sum(1 for item in ready if item['action'] == 'update')
        conflicts = [item for item in ready if item['conflicts']]
        summary = (
            f'共识别 {len(plan)} 个工作表：可导入 {len(ready)} 个（新建 {created} 班、更新 {updated} 班），'
            f'共 {sum(item["count"] for item in ready)} 名学生。'
        )
        ttk.Label(body, text=summary, wraplength=620, justify='left').pack(anchor='w', pady=(6, 0))
        tree = self.app.tree(
            body,
            ['sheet', 'action', 'count', 'detail'],
            ['工作表 / 班级', '操作', '人数', '说明'],
            [150, 90, 60, 290],
        )
        tree.configure(height=6)
        action_labels = {'create': '新建班级', 'update': '更新已有', 'skip': '已忽略', 'error': '无法导入'}
        for item in plan:
            if item['reason']:
                detail = item['reason']
            elif item['conflicts']:
                detail = f'含 {len(item["conflicts"])} 处学号冲突'
            else:
                detail = '、'.join(
                    f'{s["number"]} {s["name"]}' if s['number'] else s['name']
                    for s in item['samples'][:4]
                )
            tree.insert('', 'end', values=(
                item['class_name'] or item['sheet_name'],
                action_labels.get(item['action'], item['action']),
                item['count'] if item['status'] == 'ready' else '-',
                detail,
            ))

        allow_conflicts = tk.BooleanVar(dialog, value=False)
        if conflicts:
            ttk.Checkbutton(
                body,
                text=f'已核对 {len(conflicts)} 个冲突班级的学号，确认按新名单覆盖',
                variable=allow_conflicts,
                command=lambda: update_button(),
            ).pack(anchor='w', pady=(8, 0))

        footer = dialog_ui.action_bar(dialog)

        def close():
            dialog.destroy()
            self.grab_set()

        def update_button():
            can_run = bool(ready) and (not conflicts or allow_conflicts.get())
            confirm.configure(state='normal' if can_run else 'disabled')

        def commit():
            if not ready:
                return
            try:
                if source is not None:
                    path, sheets = source
                    if read_roster(path) != sheets:
                        raise ValueError('名单文件在预览后发生变化，请重新预览。整批未导入。')
                results = self.app.class_register.batch_import_classes(
                    ready, allow_conflicts=allow_conflicts.get(),
                )
            except (OSError, sqlite3.Error, ValueError) as exc:
                messagebox.showerror('批量导入失败', str(exc), parent=dialog)
                return
            first_id = results[0]['id'] if results else None
            self.refresh(first_id)
            close()
            messagebox.showinfo(
                '批量导入完成',
                f'已导入 {len(results)} 个班级，共 {sum(r["count"] for r in results)} 名学生。',
                parent=self,
            )

        ttk.Button(footer, text='取消', command=close).pack(side='left')
        confirm = ttk.Button(footer, text='确认批量导入', style='Primary.TButton', command=commit)
        confirm.pack(side='right')
        dialog.protocol('WM_DELETE_WINDOW', close)
        dialog.bind('<Escape>', lambda e: close())
        update_button()
        dialog.grab_set()
