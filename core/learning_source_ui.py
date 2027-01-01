"""经典版归档前的原题核对。编辑、补传和模型建议都只作用于窗口草稿。"""
from queue import Empty, Queue
from threading import Thread
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk

from core import dialog_ui, learning_source as src
from core.image_store import image_base64, image_base64_hash, image_pil


def _title(row):
    return ' · '.join(filter(None, (row['group'], row['label'])))


def _allowed(project, source, pages):
    if source not in ('paper', 'import') or not pages:
        return False
    from core.reference_pair import STUDENT_REFERENCE

    def private(page):
        return (page.get('teacher_demo') or page.get('student_card_template') or
                page.get('card_paper') == 'student' or page.get('answer_mode') == 'student' or
                page.get('reference_kind') == STUDENT_REFERENCE)

    # 将第 1 步标明的学生卷重新选作补传文件，也不能放开同一页的外发。
    try:
        blocked = {image_base64_hash(p) for key in ('context', 'blank') for p in project.get(key, ()) if private(p)}
        return all(not private(p) and image_base64_hash(p) not in blocked for p in pages)
    except (ValueError, OSError):
        return False


class SourceDialog(tk.Toplevel):
    def __init__(self, parent, app, current, accept, class_id):
        project = current()
        original = src.original_rows(project)
        self.card = src.is_card(project)
        self.subject = src.subject_name(project)
        self.vocabulary = app.class_register.learning_vocabulary(class_id, self.subject)
        self.app, self.current, self.accept = app, current, accept
        source, pages = src.source_pages(project, project.get('learning_source'))
        notice = '请逐题核对题干、必要选项和材料。能力与考点可同时留空。'
        if project.get('learning_source'):
            try:
                original = src.confirmed_rows(project)
            except (ValueError, OSError):
                notice = '原题关联已失效，请重新核对。'
        if self.card and not pages:
            notice = '请补传同版完整试题 PDF 或按页序选择图片，不能使用答题卡或答案表。'
        super().__init__(parent)
        self.title('核对原题与能力')
        self.transient(parent)
        width, height = dialog_ui.bounds(self)
        self.geometry(f'{min(1060 if self.card else 560, width)}x{min(700, height)}')
        self.protocol('WM_DELETE_WINDOW', self.close)
        self.note = tk.StringVar(self)
        self.ready = tk.BooleanVar(self)
        self.clean = tk.BooleanVar(self)
        self.timer = None
        self.loading = True
        self.index = 0
        self.photo = None
        self.busy = False
        foot = dialog_ui.action_bar(self, padding=(10, 6))
        ttk.Checkbutton(foot, variable=self.ready, text=(
            '已核实整卷齐全、题号对应原题' if self.card else '已逐题核对原题和能力标注')
            ).pack(anchor='w')
        ttk.Button(foot, text='取消', command=self.close).pack(side='left')
        self.confirm = ttk.Button(foot, text='确认原题', command=self.finish, style='Primary.TButton')
        self.confirm.pack(side='right')
        body = dialog_ui.form(self, 10, request=False)
        if self.card:
            tools = ttk.Frame(body)
            tools.pack(fill='x')
            self.origin = ttk.Label(tools)
            self.origin.pack(side='left', padx=(0, 6))
            self.replace_button = ttk.Button(tools, text='补传完整试题', command=self.replace)
            self.replace_button.pack(side='left')
            self.reuse_button = None
            if src.source_pages(project)[1]:
                self.reuse_button = ttk.Button(tools, text='复用第 1 步', command=self.reuse)
                self.reuse_button.pack(side='left', padx=4)
            privacy = ttk.Frame(body)
            privacy.pack(fill='x', pady=(4, 0))
            self.privacy = ttk.Checkbutton(privacy, variable=self.clean, text='已核对原卷无学生作答及个人信息',
                                            command=self.update_actions)
            self.privacy.pack(side='left')
            self.ai = ttk.Button(privacy, text='AI 匹配与标注', command=self.suggest)
            self.ai.pack(side='left', padx=6)
        ttk.Label(body, textvariable=self.note, wraplength=610).pack(anchor='w', pady=4)
        panes = ttk.Frame(body)
        panes.pack(fill='both', expand=True)
        if self.card:
            self.build_preview(panes)
        self.build_editor(panes)
        try:
            self.load(source, pages, original, notice)
        except (ValueError, OSError):
            if not pages:
                self.destroy()
                raise
            # 旧关联的图片资源丢失，仍要允许教师补卷。
            self.load('none', [], src.original_rows(project), '旧原卷已不可用，请补传完整试题 PDF 或图片。')
        self.grab_set()

    def close(self):
        if self.timer:
            self.after_cancel(self.timer)
        self.destroy()
        if self.master.winfo_exists():
            self.master.grab_set()

    def build_preview(self, panes):
        frame = ttk.Frame(panes)
        frame.pack(side='left', expand=True, fill='both', padx=(0, 10))
        bar = ttk.Frame(frame)
        bar.pack(fill='x', pady=(0, 5))
        ttk.Label(bar, text='预览页').pack(side='left')
        self.view = ttk.Combobox(bar, state='readonly', width=4)
        self.view.pack(side='left', padx=4)
        self.view.bind('<<ComboboxSelected>>', lambda _: self.show_page())
        for text, factor in (('−', 0.8), ('＋', 1.25)):
            ttk.Button(bar, text=text, width=3, command=lambda f=factor: self.draw(f)).pack(side='left')
        box = ttk.Frame(frame)
        box.pack(fill='both', expand=True)
        box.columnconfigure(0, weight=1)
        box.rowconfigure(0, weight=1)
        canvas = self.canvas = tk.Canvas(box, width=222, height=165, background='#e4e8eb', highlightthickness=0)
        canvas.grid(row=0, column=0, sticky='nsew')
        x = ttk.Scrollbar(box, orient='horizontal', command=canvas.xview)
        y = ttk.Scrollbar(box, command=canvas.yview)
        x.grid(row=1, column=0, sticky='ew')
        y.grid(row=0, column=1, sticky='ns')
        canvas.configure(xscrollcommand=x.set, yscrollcommand=y.set)
        canvas.bind('<Configure>', lambda _: self.draw())
        canvas.bind('<MouseWheel>', lambda e: canvas.yview_scroll(-1 if e.delta > 0 else 1, 'units'))

    def show_page(self):
        self.zoom = 1
        self.canvas.yview_moveto(0)
        self.canvas.xview_moveto(0)
        self.draw()

    def draw(self, factor=1):
        index = self.view.current()
        if index < 0 or self.canvas.winfo_width() < 2:
            return
        self.canvas.delete('all')
        try:
            image = image_pil(self.pages[index])
            self.zoom = max(1, min(5, self.zoom * factor))
            scale = min(self.zoom*self.canvas.winfo_width()/image.width, 4200/max(image.size))
            size = tuple(max(1, round(v*scale)) for v in image.size)
            self.photo = ImageTk.PhotoImage(image.resize(size, Image.Resampling.BILINEAR), master=self)
            self.canvas.create_image(0, 0, anchor='nw', image=self.photo)
            self.canvas.configure(scrollregion=(0, 0, *size))
        except (ValueError, OSError) as exc:
            self.note.set('原卷预览失败，请重新补传。' + str(exc))

    def build_editor(self, panes):
        form = ttk.Frame(panes)
        form.pack(side='left', expand=True, fill='both')
        bar = ttk.Frame(form)
        bar.pack(fill='x')
        ttk.Button(bar, text='上题', width=5, command=lambda: self.select(self.index-1)).pack(side='left')
        ttk.Button(bar, text='下题', width=5, command=lambda: self.select(self.index+1)).pack(side='right')
        self.picker = ttk.Combobox(bar, state='readonly', width=15)
        self.picker.pack(fill='x', expand=True, padx=3)
        self.picker.bind('<<ComboboxSelected>>', lambda _: self.select(self.picker.current()))
        self.page = tk.StringVar(self)
        if self.card:
            row = ttk.Frame(form)
            row.pack(fill='x', pady=5)
            ttk.Label(row, text='本题页码').pack(side='left')
            self.page_box = ttk.Combobox(row, textvariable=self.page, width=4, state='readonly')
            self.page_box.pack(side='left', padx=4)
            self.page_box.bind('<<ComboboxSelected>>', lambda _: self.preview_row())
            ttk.Button(row, text='用预览页', command=lambda: self.page.set(self.view.get())).pack(side='left')
        ttk.Label(form, text='原题（含必要选项和材料）').pack(anchor='w')
        area = ttk.Frame(form)
        area.pack(fill='both', expand=True, pady=(2, 4))
        self.prompt = tk.Text(area, width=24, height=4, wrap='char', undo=True)
        scroll = ttk.Scrollbar(area, command=self.prompt.yview)
        self.prompt.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        self.prompt.pack(fill='both', expand=True)
        self.domain, self.skill = tk.StringVar(self), tk.StringVar(self)
        for name, var in [('能力领域', self.domain), ('具体考点', self.skill)]:
            line = ttk.Frame(form)
            line.pack(fill='x', pady=2)
            ttk.Label(line, text=name).pack(side='left')
            box = ttk.Combobox(line, textvariable=var, width=15)
            box.pack(fill='x', expand=True, padx=(4, 0))
            if var is self.domain:
                box.configure(values=list(dict.fromkeys(r['domain'] for r in self.vocabulary)))
            else:
                box.configure(postcommand=lambda: box.configure(values=[
                    r['skill'] for r in self.vocabulary if r['domain'] == self.domain.get().strip()]))
        for var in (self.page, self.domain, self.skill):
            var.trace_add('write', self.changed)
        self.prompt.bind('<<Modified>>', self.text_changed)

    def changed(self, *_):
        if not self.loading:
            self.ready.set(False)

    def text_changed(self, _):
        if self.prompt.edit_modified():
            self.prompt.edit_modified(False)
            self.changed()

    def flush(self):
        row = self.rows[self.index]
        fields = dict(prompt=self.prompt.get('1.0', 'end-1c'), domain=self.domain.get(), skill=self.skill.get())
        if self.card:
            fields['page'] = int(self.page.get() or 0)
        for key, value in fields.items():
            if row[key] != value:
                self.manual.add((row['id'], key))
                row[key] = value

    def preview_row(self):
        if self.card and self.page.get() and self.page.get() != self.view.get():
            self.view.set(self.page.get())
            self.show_page()

    def select(self, index, *, flush=True):
        if not 0 <= index < len(self.rows):
            return
        if flush:
            self.flush()
        self.loading = True
        self.index = index
        self.picker.current(index)
        row = self.rows[index]
        self.page.set(row['page'] or '')
        self.preview_row()
        self.prompt.delete('1.0', 'end')
        self.prompt.insert('1.0', row['prompt'])
        self.prompt.edit_reset()
        self.prompt.edit_modified(False)
        self.domain.set(row['domain'])
        self.skill.set(row['skill'])
        self.loading = False

    def update_actions(self):
        self.confirm.state(['disabled' if self.busy or (self.card and not self.pages) else '!disabled'])
        if self.card:
            self.replace_button.state(['disabled' if self.busy else '!disabled'])
            if self.reuse_button:
                self.reuse_button.state(['disabled' if self.busy else '!disabled'])
            self.privacy.state(['!disabled' if self.allowed and not self.busy else 'disabled'])
            self.ai.state(['!disabled' if self.allowed and self.clean.get() and not self.busy else 'disabled'])

    def load(self, source, pages, rows, notice):
        project = self.current()
        signature = src.fingerprint(project, source, pages)
        allowed = _allowed(project, source, pages)
        self.source, self.pages, self.rows = source, pages, rows
        self.signature, self.allowed = signature, allowed
        self.manual = set()
        self.ready.set(False)
        self.clean.set(False)
        self.picker.configure(values=[f"{i}/{len(rows)}  {_title(row)}  {row['kind']}" for i, row in enumerate(rows, 1)])
        if self.card:
            self.ai.configure(text='AI 匹配与标注')
            title = {'student':'学生已作答试题', 'paper':'第 1 步对应试题', 'import':'已补传试题', 'none':'缺少完整试题'}
            self.origin.configure(text=f'{title[source]} · {len(pages)} 页')
            numbers = list(range(1, len(pages)+1))
            self.view.configure(values=numbers)
            self.page_box.configure(values=numbers)
            if not pages:
                self.view.set('')
                self.canvas.delete('all')
            else:
                if not allowed:
                    notice = '学生试题仅在本机核对。使用 AI 请另提供无个人信息的空白原卷。'
                self.view.current(0)
                self.show_page()
        self.select(0, flush=False)
        self.note.set(notice)
        self.update_actions()

    def checked_project(self):
        project = self.current()
        source, pages = src.source_pages(project, dict(source=self.source, pages=self.pages))
        if self.signature != src.fingerprint(project, source, pages):
            raise ValueError('题目或试卷已变化，请关闭后重新核对。')
        return project

    def replace(self):
        if self.busy:
            return
        paths = filedialog.askopenfilenames(parent=self, title='选择完整试题 PDF 或按页序选择图片',
            filetypes=[('试题 PDF 或图片', '*.pdf *.png *.jpg *.jpeg *.bmp *.tif *.tiff *.webp *.heic *.heif')])
        if not paths or not self.discard():
            return
        try:
            pages, texts = src.import_pages(paths)
            rows = src.suggest_pdf_rows(src.original_rows(self.current()), texts)
            self.load('import', pages, rows, '请核对原卷页序，补全题干及选项。PDF 文本匹配仅供参考。')
        except (OSError, ValueError, RuntimeError) as exc:
            messagebox.showerror('补传失败', str(exc), parent=self)

    def discard(self):
        self.flush()
        return (not self.pages and not self.manual) or messagebox.askyesno(
            '更换原卷', '将重置本窗口的原题和能力标注，继续吗？', parent=self, default='no')

    def reuse(self):
        if self.busy or not self.discard():
            return
        try:
            project = self.current()
            source, pages = src.source_pages(project)
            if not pages:
                raise ValueError('第 1 步已无可复用的对应试题，请重新补传。')
            self.load(source, pages, src.original_rows(project), '请核对题号，补全题干及选项。')
        except (OSError, ValueError) as exc:
            messagebox.showerror('无法复用原卷', str(exc), parent=self)

    def finish(self):
        if self.busy:
            return
        try:
            self.flush()
            if not self.ready.get():
                raise ValueError('请先逐题核对并勾选确认。')
            link = src.make_link(self.checked_project(), self.source, self.pages, self.rows)
        except (ValueError, OSError) as exc:
            for i, row in enumerate(self.rows):
                if str(exc).startswith(_title(row) + ' '):
                    self.select(i)
                    break
            self.ready.set(False)
            messagebox.showerror('原题尚未确认', str(exc), parent=self)
            return
        self.accept(link)
        self.close()

    def suggest(self):
        from core import learning_assist
        from core.dual_review import validate_connection
        from core.privacy import optional_edge_mask

        if self.busy or not self.clean.get() or not self.allowed:
            return
        try:
            self.flush()
            project = self.checked_project()
            if not _allowed(project, self.source, self.pages):
                raise ValueError('学生试题只能在本机核对。')
            config = {**self.app.connection_fields(), **optional_edge_mask(self.app.settings())}
            validate_connection(config, '拆题模型')
            if not messagebox.askyesno('确认发送到模型',
                    f"将向 {config['model']} 发送本次原卷全部 {len(self.pages)} 页及学科、题号和题型，"
                    "不发送学生卷、名单和成绩。请确认没有学生作答、姓名或学号。\n"
                    "可能计费。建议会更新未手调的草稿，取消核对可放弃。确认发送吗？",
                    parent=self, default='no'):
                return
            if not self.clean.get() or not _allowed(self.checked_project(), self.source, self.pages):
                raise ValueError('试题来源已变化，请重新核对。')
            # 脱离可变的作业和磁盘引用，后台线程不接触 Tk、项目或响应缓存。
            pages = [dict(image=image_base64(p)) for p in self.pages]
            if src.fingerprint(project, self.source, pages) != self.signature:
                raise ValueError('原卷内容已变化，请重新核对。')
            rows = [dict(r) for r in self.rows]
            subject, source = self.subject, self.source
        except (OSError, ValueError) as exc:
            messagebox.showerror('无法发送', str(exc), parent=self)
            return

        result = Queue()

        def work():
            try:
                result.put(learning_assist.annotate(config, subject, source, pages, rows))
            except Exception as exc:
                result.put(str(exc) if isinstance(exc, ValueError) else '模型请求失败，请检查连接后重试。')

        def poll():
            try:
                answer = result.get_nowait()
            except Empty:
                self.timer = self.after(80, poll)
                return
            self.timer = None
            self.busy = False
            self.update_actions()
            try:
                self.checked_project()
                if isinstance(answer, str):
                    raise ValueError(answer)
                self.flush()
                if [r['id'] for r in answer] != [r['id'] for r in self.rows]:
                    raise ValueError('题号已变化，已忽略本次建议。')
                for row, proposed in zip(self.rows, answer):
                    for fields in (('page',), ('prompt',), ('domain', 'skill')):
                        if not any((row['id'], field) in self.manual for field in fields):
                            row.update({field: proposed[field] for field in fields})
                self.select(self.index, flush=False)
                self.ready.set(False)
                self.ai.configure(text='AI 重新匹配')
                self.note.set('已更新建议，保留手动修改。请逐题核对后再确认。')
            except (OSError, ValueError) as exc:
                self.note.set('本次建议未应用，可继续手动核对。')
                messagebox.showerror('无法应用建议', str(exc), parent=self)

        self.busy = True
        self.update_actions()
        self.note.set('正在匹配。取消会放弃建议，已发送的请求可能计费。')
        Thread(target=work, daemon=True).start()
        self.timer = self.after(80, poll)
