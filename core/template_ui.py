import copy
from core import dialog_ui
import tkinter as tk
from tkinter import ttk, messagebox
from PIL import Image, ImageTk
from core import theme
from core.geometry import decode
from core.grading_ui import maintenance_menu
from core.layout import _is_translation, translate_box_dependents
from core.marks import valid_box
from core.view_zoom import bind_navigation, bounded_zoom, page_raster_size, resize_centered, viewport
from core.regions import read_box, section, table_proposal

_DEPENDENT_FIELDS = ('read_region', 'choice_slot_box', 'slot_box', 'ink_row_y')


def drag_dependents(q):
    return {k: copy.deepcopy(q[k]) for k in _DEPENDENT_FIELDS if k in q}


def restore_dependents(q, saved):
    for k in _DEPENDENT_FIELDS:
        q.pop(k, None)
    if saved:
        q.update(copy.deepcopy(saved))


def set_manual_box(q, key, b, old_box=None):
    if (key == 'write_box' and valid_box(old_box) and valid_box(b)
            and _is_translation(old_box, b)):
        translate_box_dependents(q, old_box, b)
    else:
        q.pop('read_region', None)
        if key == 'write_box':
            for k in ('choice_slot_box', 'ink_row_y', 'slot_box'):
                q.pop(k, None)
            if valid_box(b):
                q['anchor'] = [(b[0] + b[2]) / 2, (b[1] + b[3]) / 2]
    q[key] = b
    q['layout_source'] = 'manual'
    q.pop('auto_layout_note', None)


class TemplateEditor(tk.Toplevel):
    """Whole-page interactive box editor: click any box to select, drag to move, drag corner to resize."""

    def __init__(self, app, questions=None):
        super().__init__(app.root)
        self.app = app
        self.title('批改前请确认所有页的题框 · 拖动调整位置，拖右下角调整大小 · 关闭窗口不代表确认')
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        self.geometry(f'{min(1180, max(760, sw - 48))}x{min(820, max(540, sh - 104))}')
        self.grab_set()
        self.qs = __import__('core.layout', fromlist=['seed_layout']).seed_layout(
            copy.deepcopy(app.project['questions'] if questions is None else questions)
        )
        self.undo_qs = None
        self.mode = tk.StringVar(value='书写区')
        self.page_no = 1
        self.pages = sorted({q.get('page', 1) for q in self.qs}) or [1]
        self.index = 0
        self.q = self.qs[0] if self.qs else {}
        self.drag_state = None
        self.zoom="page"; self._paper=None; self._raster=None

        bar = ttk.Frame(self, padding=(6, 4))
        bar.pack(fill='x')
        ttk.Button(bar, text='上一页', command=lambda: self.switch_page(-1)).pack(side='left')
        self.page_lbl = tk.StringVar()
        ttk.Label(bar, textvariable=self.page_lbl).pack(side='left', padx=6)
        ttk.Button(bar, text='下一页', command=lambda: self.switch_page(1)).pack(side='left')
        ttk.Label(bar, text='  当前题：').pack(side='left')
        self.pick = ttk.Combobox(
            bar, state='readonly', width=32,
            values=[f"P{q['page']} {q['label']} ({q.get('id','')})" for q in self.qs]
        )
        self.pick.pack(side='left', padx=4)
        if self.qs:
            self.pick.current(0)
        self.pick.bind('<<ComboboxSelected>>', lambda e: self.choose())
        for mode in ['书写区', '题号', '＋框选涂卡']:
            ttk.Radiobutton(bar, text=mode, value=mode, variable=self.mode, command=self.draw).pack(side='left', padx=3)
        ttk.Button(bar, text='＋新增非选择题', command=self.add_subjective_box).pack(side='left', padx=(4, 2))
        ttk.Button(bar, text='删除本题', command=self.delete_current_box).pack(side='left', padx=2)
        ttk.Button(bar, text='确认本题并下一题', command=self.next).pack(side='left', padx=6)

        ttk.Label(
            self,
            text='绿框=当前选中题（内部蓝格=本地色块识别的涂卡选项，无需发给大模型）；橙框=同页其他题。切到「＋框选涂卡」可在任意答题卡上一拖生成整块选择题框。',
            wraplength=1100
        ).pack(fill='x', padx=8)

        controls = ttk.Frame(self, padding=(6, 2))
        controls.pack(fill='x')
        self.padx=tk.StringVar(value='6')
        self.pady=tk.StringVar(value='7')
        ttk.Button(controls,text='适合整页',command=lambda:self.set_zoom('page')).pack(side='left')
        ttk.Button(controls,text='适合宽度',command=lambda:self.set_zoom('width')).pack(side='left',padx=4)
        ttk.Label(controls,text='Ctrl + 滚轮缩放 · 中键拖动卷面').pack(side='left',padx=7)
        ttk.Button(controls,text='确认全部题框并保存',style='Primary.TButton',command=self.save).pack(side='right',padx=6)
        options,_=maintenance_menu(controls,[
            ('按表格线校准本组（免费）',self.snap),('撤销最近校准',self.undo),
            ('只重识别本组（付费）',self.redetect_group),('应用本组识别范围…',self.padding_dialog),
            ('设置卷头姓名区',self.edit_header)])
        options.pack(side='right')

        frame = ttk.Frame(self)
        frame.pack(fill='both', expand=True)
        self.can = tk.Canvas(frame, bg=theme.CANVAS_BG, highlightthickness=0)
        sc = ttk.Scrollbar(frame, command=self.can.yview)
        xs=ttk.Scrollbar(frame,orient='horizontal',command=self.can.xview)
        xs.pack(side='bottom',fill='x')
        self.can.configure(yscrollcommand=sc.set,xscrollcommand=xs.set)
        sc.pack(side='right', fill='y')
        self.can.pack(fill='both', expand=True)
        self.can.bind('<Configure>', lambda e: self.draw())
        self.can.bind('<Button-1>', self.press)
        self.can.bind('<B1-Motion>', self.drag)
        self.can.bind('<ButtonRelease-1>', self.release)
        bind_navigation(self.can,self.wheel_zoom)
        if self.qs:
            self.choose()

    def edit_header(self):
        page=self.app.project['blank'][0]
        dialog=tk.Toplevel(self);dialog.title('设置卷头姓名与学号区域');dialog.transient(self)
        ttk.Label(dialog,text='在第 1 面拖框，圈住姓名与学号栏。').pack(side='top',anchor='w',padx=10,pady=6)
        buttons=ttk.Frame(dialog,padding=10);buttons.pack(side='bottom',fill='x')
        max_w=min(560,max(320,dialog.winfo_screenwidth()-120))
        max_h=min(560,max(260,dialog.winfo_screenheight()-230))
        image=Image.fromarray(decode(page))
        image.thumbnail((max_w,max_h))
        width,height=image.size
        photo=ImageTk.PhotoImage(image)
        canvas=tk.Canvas(dialog,width=width,height=height,highlightthickness=0)
        canvas.pack(padx=10,pady=4)
        canvas.create_image(0,0,anchor='nw',image=photo)
        canvas.image=photo
        entry=list(page.get('header_box') or [0,0,1,.14])
        rect=canvas.create_rectangle(entry[0]*width,entry[1]*height,entry[2]*width,entry[3]*height,
                                     outline=theme.ACCENT_HOVER,width=2)
        start=None
        def point(event):
            return min(width,max(0,event.x)),min(height,max(0,event.y))
        def begin(event):
            nonlocal start
            start=point(event)
        def drag(event):
            if start is None:return
            x,y=point(event)
            l,r=sorted((start[0],x));t,b=sorted((start[1],y))
            canvas.coords(rect,l,t,r,b)
            entry[:]=[l/width,t/height,r/width,b/height]
        def close():
            dialog.destroy()
            self.grab_set()
        def save(use_default=False):
            if not use_default and not valid_box(entry):
                messagebox.showinfo('需要框选','请拖出一个有效范围。',parent=dialog);return
            old=page.get('header_box')
            if use_default:page.pop('header_box',None)
            else:page['header_box']=entry[:]
            try:self.app.checkpoint()
            except OSError as exc:
                if old is None:page.pop('header_box',None)
                else:page['header_box']=old
                messagebox.showerror('无法保存卷头',str(exc),parent=dialog);return
            close()
        canvas.bind('<Button-1>',begin);canvas.bind('<B1-Motion>',drag);canvas.bind('<ButtonRelease-1>',drag)
        ttk.Button(buttons,text='恢复默认顶部 14%',command=lambda:save(True)).pack(side='left')
        ttk.Button(buttons,text='保存卷头区域',command=save,style='Primary.TButton').pack(side='right')
        dialog.protocol('WM_DELETE_WINDOW',close);dialog.grab_set()

    def switch_page(self, delta):
        if not self.pages:
            return
        cur = self.pages.index(self.page_no) if self.page_no in self.pages else 0
        nxt = max(0, min(len(self.pages) - 1, cur + delta))
        target_page = self.pages[nxt]
        idx = next((i for i, q in enumerate(self.qs) if q.get('page', 1) == target_page), 0)
        self.pick.current(idx)
        self.choose()

    def page_questions(self):
        return [q for q in self.qs if q.get('page', 1) == self.page_no]

    def choose(self):
        if not self.qs:
            return
        self.index = max(0, self.pick.current())
        self.q = self.qs[self.index]
        self.page_no = self.q.get('page', 1)
        self.page_lbl.set(f'第 {self.page_no}/{len(self.app.project["blank"])} 页')
        paper = self.app.project.get('settings', {}).get('paper', [195, 270])
        pad = self.q.get('read_padding', [.03, .025])
        self.padx.set(str(round(pad[0] * paper[0], 1)))
        self.pady.set(str(round(pad[1] * paper[1], 1)))
        page=self.app.project['blank'][self.page_no-1]
        if self._paper is not page:
            self.im=Image.fromarray(decode(page));self._paper=page;self._raster=None
        self.draw()
        b = self.q.get('write_box') or self.q.get('bbox')
        if valid_box(b):
            self.can.yview_moveto(max(0, b[1] - .15))

    def set_zoom(self,zoom):
        self.zoom=zoom;self.draw()
        self.can.xview_moveto(0);self.can.yview_moveto(0)

    def wheel_zoom(self,factor,point):
        if self._raster is None or self.drag_state:return
        target=bounded_zoom(self.w/viewport(self.can)[0],factor)
        if self.zoom==target:return
        self.zoom=target
        resize_centered(self.can,lambda:(self.w,self.h),self.draw,point)

    def draw(self):
        if not hasattr(self, 'im'):
            return
        self.w,self.h=page_raster_size(self.im.size,viewport(self.can),self.zoom,relative=True)
        if self._raster!=(self.w,self.h):
            self.photo=ImageTk.PhotoImage(self.im.resize((self.w,self.h),Image.Resampling.BILINEAR))
            self._raster=self.w,self.h
        self.can.delete('all')
        self.can.create_image(0, 0, anchor='nw', image=self.photo)
        self.can.configure(scrollregion=(0, 0, self.w, self.h))

        key = 'number_bbox' if self.mode.get() == '题号' else 'write_box'
        # Draw all other questions on this page first
        for q in self.page_questions():
            if q is self.q:
                continue
            b = q.get(key) or q.get('bbox')
            if valid_box(b):
                col = theme.ACCENT if q.get('layout_confirmed') else theme.INK_PENDING
                self.can.create_rectangle(b[0] * self.w, b[1] * self.h, b[2] * self.w, b[3] * self.h, outline=col, width=1.5, dash=(3, 2))
                for cell in (q.get('omr_boxes') or () if key == 'write_box' else ()):
                    if valid_box(cell):
                        self.can.create_rectangle(cell[0] * self.w, cell[1] * self.h, cell[2] * self.w, cell[3] * self.h, outline='#3b82f6', width=1)
                self.can.create_text(b[0] * self.w + 2, max(8, b[1] * self.h - 8), text=str(q.get('label', '')), anchor='w', fill=col, font=('', 8, 'bold'))

        # Draw selected question prominently
        if self.q:
            for k, col in [('write_box', theme.ACCENT_HOVER), ('number_bbox', theme.GOLD)]:
                b = self.q.get(k)
                if valid_box(b):
                    w = 2.5 if k == key else 1.5
                    self.can.create_rectangle(b[0] * self.w, b[1] * self.h, b[2] * self.w, b[3] * self.h, outline=col, width=w)
                    if k == 'write_box' and self.q.get('omr_boxes'):
                        letters = 'ABCDEFGH'
                        for ci, cell in enumerate(self.q['omr_boxes']):
                            if valid_box(cell):
                                self.can.create_rectangle(cell[0] * self.w, cell[1] * self.h, cell[2] * self.w, cell[3] * self.h, outline='#2563eb', width=1.5)
                                if ci < len(letters):
                                    self.can.create_text((cell[0] + cell[2]) / 2 * self.w, max(8, cell[1] * self.h - 7), text=letters[ci], fill='#2563eb', font=('', 7, 'bold'))
                    if k == key:
                        x2, y2 = b[2] * self.w, b[3] * self.h
                        self.can.create_rectangle(x2 - 5, y2 - 5, x2 + 5, y2 + 5, fill=theme.SELECTION, outline='white')
                        self.can.create_text(b[0] * self.w, max(10, b[1] * self.h - 10), text=f"{self.q.get('label','')} ({self.q.get('type', self.q.get('id',''))})", anchor='w', fill=theme.SELECTION, font=('', 9, 'bold'))
            if valid_box(self.q.get('write_box')) and not self.q.get('omr_boxes'):
                from core.answer_location import reading_window
                b = reading_window(self.q,{},self.page_questions(),search=True)
                self.can.create_rectangle(b[0] * self.w, b[1] * self.h, b[2] * self.w, b[3] * self.h, outline=theme.READ_REGION, dash=(5, 4), width=1.5)

    def redetect_group(self):
        ids = [q['id'] for q in self.qs if section(q) == section(self.q)]
        if self.app.redetect_layout(ids=ids, working_questions=self.qs):
            self.destroy()

    def snap(self):
        try:
            proposal, count = table_proposal(self.qs, self.q, self.app.project['blank'][self.page_no - 1])
        except ValueError as exc:
            messagebox.showinfo('保持原框', str(exc), parent=self)
            return
        self.undo_qs = copy.deepcopy(self.qs)
        self.qs = proposal
        self.choose()
        messagebox.showinfo('已生成预览', f'本组{count}题已按真实表格线校准。请切换查看末行；可撤销，保存后才应用。无API调用。', parent=self)

    def undo(self):
        if self.undo_qs is not None:
            self.qs = self.undo_qs
            self.undo_qs = None
            self.choose()

    def padding_dialog(self):
        win=tk.Toplevel(self);win.title('应用本组识别范围');win.transient(self)
        self.grab_release();win.grab_set()
        foot=dialog_ui.action_bar(win)
        body=dialog_ui.form(win,14)
        def close():
            win.destroy()
            if self.winfo_exists():self.grab_set();self.lift()
        win.protocol('WM_DELETE_WINDOW',close)
        for title,var in (('向左右扩展（mm）',self.padx),('向上下扩展（mm）',self.pady)):
            row=ttk.Frame(body);row.pack(fill='x',pady=4)
            ttk.Label(row,text=title).pack(side='left',padx=(0,10))
            ttk.Entry(row,textvariable=var,width=8).pack(side='right')
        def apply():
            close()
            self.padding()
        ttk.Button(foot,text='取消',command=close).pack(side='left')
        ttk.Button(foot,text='应用',style='Primary.TButton',command=apply).pack(side='right')

    def add_subjective_box(self):
        nums = [int(str(q.get('label', '')).strip()) for q in self.qs if str(q.get('label', '')).strip().isdigit()]
        lbl = str(max(nums, default=0) + 1)
        pno = self.page_no
        qid = f'P{pno}:P{pno}-Q{lbl}'
        used = {q['id'] for q in self.qs}
        k = 2
        while qid in used:
            qid = f'P{pno}:P{pno}-Q{lbl}-{k}'; k += 1
        wb = [.15, .45, .75, .52]
        nq = dict(
            id=qid, page=pno, label=lbl, type='填空题', prompt=f'第 {lbl} 题',
            answer='', rubric='', confirmed=False, needs_context=True,
            context_note='请录入本题参考答案', bbox=wb[:], write_box=wb[:],
            anchor=[.45, .485], ink_row_y=.485, layout_source='manual', layout_confirmed=False,
        )
        self.undo_qs = copy.deepcopy(self.qs)
        self.qs.append(nq)
        self.pages = sorted({q.get('page', 1) for q in self.qs}) or [1]
        self.pick.configure(values=[f"P{q['page']} {q['label']} ({q.get('type', q.get('id',''))})" for q in self.qs])
        self.pick.current(len(self.qs) - 1)
        self.mode.set('书写区')
        self.choose()

    def delete_current_box(self):
        if not self.qs or not self.q:
            return
        if len(self.qs) == 1:
            messagebox.showinfo('保留至少一题', '至少需保留一道题目。', parent=self)
            return
        self.undo_qs = copy.deepcopy(self.qs)
        del self.qs[self.index]
        self.index = min(self.index, len(self.qs) - 1)
        self.pages = sorted({q.get('page', 1) for q in self.qs}) or [1]
        self.pick.configure(values=[f"P{q['page']} {q['label']} ({q.get('type', q.get('id',''))})" for q in self.qs])
        self.pick.current(self.index)
        self.choose()

    def padding(self):
        try:
            x, y = float(self.padx.get()), float(self.pady.get())
            if not (0 <= x <= 30 and 0 <= y <= 30):
                raise ValueError()
        except ValueError:
            messagebox.showinfo('请输入范围', '扩展距离应为0到30毫米。', parent=self)
            return
        paper = self.app.project.get('settings', {}).get('paper', [195, 270])
        for q in self.qs:
            if section(q) == section(self.q):
                q['read_padding'] = [x / paper[0], y / paper[1]]
                q.pop('read_region', None)
        self.draw()

    def point(self, e):
        return [min(1, max(0, self.can.canvasx(e.x) / self.w)), min(1, max(0, self.can.canvasy(e.y) / self.h))]

    @staticmethod
    def _transform_omr_cells(cells, old_wb, new_wb):
        if not cells or not valid_box(old_wb) or not valid_box(new_wb):
            return cells
        ow = max(1e-6, old_wb[2] - old_wb[0])
        oh = max(1e-6, old_wb[3] - old_wb[1])
        nw = new_wb[2] - new_wb[0]
        nh = new_wb[3] - new_wb[1]
        out = []
        for cx0, cy0, cx1, cy1 in cells:
            out.append([
                round(new_wb[0] + (cx0 - old_wb[0]) / ow * nw, 6),
                round(new_wb[1] + (cy0 - old_wb[1]) / oh * nh, 6),
                round(new_wb[0] + (cx1 - old_wb[0]) / ow * nw, 6),
                round(new_wb[1] + (cy1 - old_wb[1]) / oh * nh, 6),
            ])
        return out

    def press(self, e):
        p = self.point(e)
        if self.mode.get() == '＋框选涂卡':
            self.drag_state = ('omr_grid', p, None)
            return
        if not self.qs:
            return
        key = 'write_box' if self.mode.get() == '书写区' else 'number_bbox'
        cur_box = self.q.get(key)
        # 1) Check corner resize handle on selected question
        if valid_box(cur_box):
            if abs(p[0] - cur_box[2]) * self.w < 12 and abs(p[1] - cur_box[3]) * self.h < 12:
                self.drag_state = ('resize', p, cur_box[:], copy.deepcopy(self.q.get('omr_boxes')), drag_dependents(self.q))
                return
        # 2) Check if user clicked inside any question's box on this page
        hits = []
        for i, q in enumerate(self.qs):
            if q.get('page', 1) != self.page_no:
                continue
            b = q.get(key) or q.get('bbox')
            if valid_box(b) and b[0] - .005 <= p[0] <= b[2] + .005 and b[1] - .005 <= p[1] <= b[3] + .005:
                area = (b[2] - b[0]) * (b[3] - b[1])
                hits.append((0 if q is self.q else 1, area, i, q, b))
        if hits:
            hits.sort(key=lambda t: (t[0], t[1]))
            _, _, idx, q, b = hits[0]
            if q is not self.q:
                self.index = idx
                self.q = q
                self.pick.current(idx)
                self.draw()
            self.drag_state = ('move', p, b[:], copy.deepcopy(self.q.get('omr_boxes')), drag_dependents(self.q))
            return
        # 3) Otherwise start drawing a new box for the currently selected question
        self.drag_state = ('draw', p, None, None)

    def drag(self, e):
        if not self.drag_state:
            return
        kind, start_p, orig_b, *rest = self.drag_state
        orig_omr = rest[0] if rest else None
        if kind in ('move', 'resize'):
            restore_dependents(self.q, rest[1] if len(rest) > 1 else None)
        p = self.point(e)
        key = 'write_box' if self.mode.get() == '书写区' else 'number_bbox'
        if kind in ('draw', 'omr_grid'):
            self.can.delete('draft')
            col = '#0ca678' if kind == 'omr_grid' else 'blue'
            self.can.create_rectangle(start_p[0] * self.w, start_p[1] * self.h, p[0] * self.w, p[1] * self.h, outline=col, width=2, dash=(4, 2) if kind == 'omr_grid' else (), tags='draft')
        elif kind == 'move':
            dx = max(-orig_b[0], min(1 - orig_b[2], p[0] - start_p[0]))
            dy = max(-orig_b[1], min(1 - orig_b[3], p[1] - start_p[1]))
            b = [orig_b[0] + dx, orig_b[1] + dy, orig_b[2] + dx, orig_b[3] + dy]
            if key == 'write_box' and orig_omr:
                cells = self._transform_omr_cells(orig_omr, orig_b, b)
                self.q['omr_boxes'] = cells
                from core.omr import rect as omr_rect
                b = omr_rect(cells)
            set_manual_box(self.q, key, b, orig_b)
            self.draw()
        elif kind == 'resize':
            b = [orig_b[0], orig_b[1], min(1, max(orig_b[0] + .01, p[0])), min(1, max(orig_b[1] + .008, p[1]))]
            if key == 'write_box' and orig_omr:
                cells = self._transform_omr_cells(orig_omr, orig_b, b)
                self.q['omr_boxes'] = cells
                from core.omr import rect as omr_rect
                b = omr_rect(cells)
            set_manual_box(self.q, key, b, orig_b)
            self.draw()

    def release(self, e):
        if not self.drag_state:
            return
        kind, start_p, *_ = self.drag_state
        self.drag_state = None
        if kind == 'omr_grid':
            p = self.point(e)
            b = [min(start_p[0], p[0]), min(start_p[1], p[1]), max(start_p[0], p[0]), max(start_p[1], p[1])]
            self.can.delete('draft')
            if not valid_box(b) or (b[2] - b[0]) * self.w < 12 or (b[3] - b[1]) * self.h < 8:
                self.draw()
                return
            self.mode.set('书写区')
            from core.omr_ui import create_bubble_grid_dialog
            create_bubble_grid_dialog(self, b)
            return
        if kind == 'draw':
            p = self.point(e)
            b = [min(start_p[0], p[0]), min(start_p[1], p[1]), max(start_p[0], p[0]), max(start_p[1], p[1])]
            if not valid_box(b) or (b[2] - b[0]) * self.w < 5:
                self.draw()
                return
            key = 'write_box' if self.mode.get() == '书写区' else 'number_bbox'
            if key == 'write_box' and self.q.get('omr_boxes'):
                cells = self._transform_omr_cells(self.q['omr_boxes'], self.q.get('write_box') or b, b)
                self.q['omr_boxes'] = cells
                from core.omr import rect as omr_rect
                b = omr_rect(cells)
            set_manual_box(self.q, key, b, self.q.get(key))
        if self.q:
            self.q['layout_confirmed'] = False
        self.draw()

    def next(self):
        q = self.q
        b = q.get('write_box')
        a = q.get('anchor')
        if not valid_box(b) or not a or not (b[0] <= a[0] <= b[2] and b[1] <= a[1] <= b[3]):
            messagebox.showinfo('还需设置', '请调整这一题的书写区；题号可由AI识别，无需手工框选。', parent=self)
            return
        q['layout_confirmed'] = True
        if not q.get('native_multi_review') and not q.get('native_binding_conflict'):
            q.pop('auto_layout_note', None)
        if self.index < len(self.qs) - 1:
            self.pick.current(self.index + 1)
            self.choose()
        else:
            messagebox.showinfo('完成', '所有题已浏览，请保存模板。', parent=self)

    def save(self):
        project=self.app.project
        from core.layout_approval import approve
        if not self.qs or any(not valid_box(q.get('write_box')) for q in self.qs):
            messagebox.showinfo('题框不完整','请先为缺少书写区的题目补画题框。',parent=self)
            return
        for q in self.qs:
            q['layout_confirmed']=True
            if not q.get('native_multi_review') and not q.get('native_binding_conflict'):
                q.pop('auto_layout_note',None)
        if geometry_only(project['questions'], self.qs):
            from core.batching import corner_marks,review_entries
            moved=any(a.get('write_box')!=b.get('write_box') or a.get('number_bbox')!=b.get('number_bbox')
                      for a,b in zip(project['questions'],self.qs))
            project['questions']=self.qs
            for i,_ in (review_entries(project) if moved else ()):
                corner_marks(project,project['runs'][i])
            self.app.shell.set_dirty(True)
            self.app.status.set('已保留原判分并更新批注位置。若原来读错了答题区，请核对相关题目。')
        else:
            project['questions']=self.qs
            self.app.invalidate()
        approve(project)
        self.app.refresh()
        self.app.checkpoint()
        self.app.status.set('已确认全部题框，可核对参考答案或继续批改。')
        self.destroy()


def geometry_only(previous, current):
    # A move or resize affects presentation, not the recorded grade.
    spatial={'write_box','number_bbox','anchor','read_region','layout_source',
             'layout_confirmed','auto_layout_note','choice_slot_box','ink_row_y'}
    def content(q):
        return {k:v for k,v in q.items() if k not in spatial}
    return len(previous)==len(current) and all(
        content(a)==content(b) and
        (a.get('write_box')==b.get('write_box') or valid_box(b.get('write_box')))
        for a,b in zip(previous,current))
