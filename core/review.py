import copy
from collections import deque
import math
import tkinter as tk
from tkinter import ttk, messagebox
from PIL import Image, ImageTk
from core import theme, number_adjust
from core.marks import *
from core.geometry import check_box
from core.fraction_symbols import is_comparison, place_review_mark
from core.image_store import cached_rgb
from core.layout import place_mark, review_issue, output_issue, approve_clear, choice_mark_box, needs_comparison_position
from core.batching import reanchor, offset_for, latest_runs, corner_marks
from core.view_zoom import bind_navigation, bounded_zoom, page_raster_size, resize_centered, viewport
from core.reposition import rebuild_printed_layout,relocate_pending,repair_run_preview
from core.review_position import confirm_final_position, hold_final_position


from core.marks import base_mark_box, display_mark_box, symbol_box

def display_marks(pane):
    return mark_options(getattr(getattr(pane,'app',None),'mark_options',None))


def issue_label(r):
    if r['verdict']=='needs_review':
        return '答案待判断' + ('、位置待确认' if r.get('geometry_review') or r.get('position_pending') else '')
    if r.get('position_pending'):return '已有判分 · 待定位'
    if r.get('geometry_review'):return '已有判分 · 位置待确认'
    return '已审核' if r.get('reviewed') else '未审核'


def review_raster_size(image_size,viewport,zoom):
    return page_raster_size(image_size,viewport,zoom,relative=True)


def review_mark_pixels(box,width,height,ox,oy):
    return [(box[0]+ox)*width,(box[1]+oy)*height,(box[2]+ox)*width,(box[3]+oy)*height]


def review_snapshot(pane,row):
    if not hasattr(pane,'history'):
        return None
    return copy.deepcopy(row),getattr(pane,'adjusted_position',None) is row


def commit_review_edit(pane,run,row,before,*,rollback=False):
    if before and row.get('teacher_verdict'):
        old=before[0]
        fields=('verdict','transcription','is_blank')
        if any(old.get(k)!=row.get(k) for k in fields):
            import time
            row.setdefault('correction_log',[]).append(dict(
                time=time.strftime('%Y-%m-%d %H:%M:%S'),
                before={k:old.get(k) for k in fields+('reason','crop_suspect','note')},
                after={k:row.get(k) for k in fields}))
    if run is getattr(pane,'run',None) or run is None:
        saved=pane.save_edits(row)
    else:
        saved=pane.save_run_edits(run,(row,))
    if before is not None and row!=before[0]:
        if rollback and not saved:
            row.clear();row.update(before[0])
        else:
            pane.history.append((pane.app.project,run,row,before))
        pane.update_review_tools()
    if saved and before and (before[0].get('review_sample') or review_issue(before[0])):
        from core.review_journal import record
        record(pane.app,run,[row],'teacher',before[0])
    return saved


class ReviewPane(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        self.page_index = 0
        self.selected = None
        self.drag = None
        self.drag_before = None
        self.history=deque(maxlen=40)
        self.run = None
        self.zoom = "page"
        self.image_page = None
        self.adjusted_position = None
        self.auto_next = tk.BooleanVar(value=True)
        self.style = tk.StringVar(value='随机')

        bar = ttk.Frame(self)
        bar.pack(fill='x',pady=(0,8))
        bar.columnconfigure(1,weight=1)
        navigation=ttk.Frame(bar)
        navigation.grid(row=0,column=0,sticky='w')
        actions=ttk.Frame(bar)
        actions.grid(row=0,column=1,sticky='e')
        def fit_toolbar(event):
            compact=event.width<navigation.winfo_reqwidth()+actions.winfo_reqwidth()+8
            actions.grid_configure(row=int(compact),column=0 if compact else 1,
                                   columnspan=2 if compact else 1,sticky='w' if compact else 'e',
                                   pady=(4,0) if compact else 0)
        bar.bind('<Configure>',fit_toolbar)
        self.nav_buttons=[]
        for label,delta in [('上一份',-1),('下一份',1)]:
            button=ttk.Button(navigation,text=label,style='Compact.TButton',command=lambda d=delta:self.adjacent_run(d))
            button.pack(side='left',padx=(0,5));self.nav_buttons.append(button)
        self.page_label = tk.StringVar(value='暂无批改结果')
        ttk.Label(navigation,textvariable=self.page_label,style='Muted.TLabel',width=17).pack(side='left',padx=(5,0))
        previous=ttk.Button(actions,text='上一个疑点',style='Compact.TButton',command=lambda:self.next_issue(direction=-1))
        previous.pack(side='left');self.nav_buttons.append(previous)
        jump=ttk.Button(actions,text='下一个疑点（空格）',style='Compact.TButton',command=self.next_issue)
        jump.pack(side='left',padx=5);self.nav_buttons.append(jump)
        self.fast_button=ttk.Button(actions,text='疑点快刷',style='Compact.Primary.TButton',command=self.open_fast_review)
        self.fast_button.pack(side='left',padx=(0,4))
        self.undo_button=ttk.Button(actions,text='撤销',style='Compact.TButton',command=self.undo)
        self.undo_button.pack(side='left',padx=(0,4))
        ttk.Button(actions,text='打印与讲评 →',style='Compact.TButton',command=lambda:app.tabs.select(4)).pack(side='left',padx=(0,4))
        from core.grading_ui import action_menu
        tools,menu=action_menu(actions,'更多工具',[
            ('本项目改判统计…',self.correction_summary),
            ('调整题号与错题批注…',lambda:number_adjust.show(self)),
            ('批改符号…',app.mark_settings),
            ('抽查本批改写与 T/F…',self.spot_check),
            ('查看原始扫描图',lambda:app.page_picker(self.sub()['pages']) if self.run else None),
            ('重新定位本份（本地）',self.relocate),('重算全批位置（本地）',lambda:self.relocate(True)),
            ('设定整批偏移（mm）',app.batch_offset),('确认首份此面打印位置',app.confirm_alignment),
            ('纸张尺寸与补偿…',app.paper_settings),
            ('导出本份 PDF · 原卷 + 批注',lambda:app.export_graded(self.run,True) if self.run else None),
            ('导出本份 PDF · 原卷（不带批注）',lambda:app.export_graded(self.run,False) if self.run else None),
            ('套印预览 PDF',lambda:app.export_pdf(True)),('仅批注 PDF（套印用）',lambda:app.export_pdf(False))])
        tools.pack(side='right')
        shift=tk.Menu(menu,tearoff=False);menu.add_cascade(label='微调整批当前面',menu=shift)
        for label,x,y in [('左移',-.002,0),('右移',.002,0),('上移',0,-.002),('下移',0,.002)]:
            shift.add_command(label=label,command=lambda dx=x,dy=y:self.shift_page(dx,dy))
        pen=tk.Menu(menu,tearoff=False);menu.add_cascade(label='当前份红勾笔形',menu=pen)
        for label in ['随机',*STYLES]:
            pen.add_radiobutton(label=label,variable=self.style,value=label,command=self.apply_style)
        def toggle_next():
            self.auto_next.set(not self.auto_next.get())
            menu.entryconfigure(next_index,label=next_label())
        def next_label():
            return ('■' if self.auto_next.get() else '□')+'  确认后自动跳到下一道待复核'
        menu.add_command(label=next_label(),command=toggle_next)
        next_index=menu.index('end')

        footer=ttk.Frame(self);footer.pack(side='bottom',fill='x',pady=(6,0))
        for label,action in [('上一页',lambda:self.page(-1)),('下一页',lambda:self.page(1)),
                             ('整页',lambda:self.set_zoom('page')),('适合宽度',lambda:self.set_zoom('width')),
                             ('−',lambda:self.change_zoom(1/1.2)),('+',lambda:self.change_zoom(1.2))]:
            ttk.Button(footer,text=label,style='Compact.TButton',command=action).pack(side='left',padx=(0,3))
        self.zoom_label=tk.StringVar(value='整页')
        ttk.Label(footer,textvariable=self.zoom_label,style='Muted.TLabel').pack(side='left',padx=5)
        app.runvar=tk.StringVar()
        app.runbox=ttk.Combobox(footer,textvariable=app.runvar,state='readonly',width=30)
        app.runbox.pack(side='right');app.runbox.bind('<<ComboboxSelected>>',lambda e:app.refresh_results())
        ttk.Label(footer,text='跳到纸张',style='Muted.TLabel').pack(side='right',padx=6)
        self.view_note=tk.StringVar()

        self.trial_run=None
        self.trial_panel=ttk.Frame(self,padding=(4,4))
        ttk.Label(self.trial_panel,text='试批完成，请检查题框与判分',style='Muted.TLabel').pack(side='left')
        self.resume_btn=ttk.Button(self.trial_panel,style='Compact.Primary.TButton',command=lambda:app.continue_trial(self.run))
        self.resume_btn.pack(side='right')
        ttk.Button(self.trial_panel,text='返回核对答案',command=lambda:app.tabs.select(1)).pack(side='right',padx=6)
        ttk.Button(self.trial_panel,text='逐题查看原图',command=lambda:self.spot_check(sheet=True)).pack(side='right')
        body = self.review_body = ttk.Frame(self)
        body.pack(fill='both', expand=True)

        right = ttk.Frame(body, width=theme.dpi_pixels(320,self.winfo_fpixels('1i')), padding=10,style='Card.TFrame')
        right.pack(side='right', fill='y',padx=(8,0))
        right.pack_propagate(False)

        self.info = tk.StringVar(value='点击卷面上的批注即可选中：\n• 直接拖动移动位置，拖右下角方块缩放\n• 拖好后直接点下方【正确】或【错误】即完成')
        ttk.Label(right,textvariable=self.info,wraplength=306,justify='left',style='CardTitle.TLabel').pack(anchor='w',pady=(0,6))

        # 1-click direct verdict + confirm buttons
        btn_row = ttk.Frame(right)
        btn_row.pack(fill='x', pady=4)
        self.btn_ok=ttk.Button(btn_row,text='✓ 正确 (1)',style='Primary.TButton',
                               command=lambda:self.quick_verdict('correct'))
        self.btn_ok.pack(side='left',fill='x',expand=True,padx=(0,3))
        self.btn_err=ttk.Button(btn_row,text=wrong_symbol(display_marks(self))+' 错误 (2)',style='Danger.TButton',
                                command=lambda:self.quick_verdict('incorrect'))
        self.btn_err.pack(side='left', fill='x', expand=True, padx=(3, 0))
        self.btn_position = ttk.Button(right, text='确认位置，保留判分', state='disabled', command=self.confirm_location)
        self.btn_position.pack(fill='x', pady=(0, 4))

        ttk.Label(right,text='拖动批注可移动，双击切换对错',style='Mode.TLabel').pack(anchor='w',pady=(0,6))

        self.btn_blank=ttk.Button(right,text='标记未作答 (3)',command=lambda:self.quick_verdict('incorrect',blank=True))
        self.btn_blank.pack(side='top',anchor='w')
        self.btn_partial=ttk.Button(btn_row,text='✓/ 半对 (4)',command=lambda:self.quick_verdict('partial'))
        self.btn_partial.pack(side='left',fill='x',expand=True,padx=(3,0))

        ttk.Label(right, text='学生作答（可改文字）').pack(anchor='w', pady=(6, 0))
        self.trans = tk.Text(right,height=3,width=28,undo=True)
        self.trans.pack(fill='x')

        z = ttk.Frame(right)
        z.pack(fill='x', pady=6)
        ttk.Button(z, text='放大', command=lambda: self.scale(1.15)).pack(side='left', fill='x', expand=True, padx=(0, 2))
        ttk.Button(z, text='缩小', command=lambda: self.scale(.87)).pack(side='left', fill='x', expand=True, padx=2)
        ttk.Button(z, text='重设批注', command=self.refit).pack(side='left', fill='x', expand=True, padx=(2, 0))

        ttk.Label(right,text='跳到指定题',style='Mode.TLabel').pack(anchor='w')
        self.pick = ttk.Combobox(right, state='readonly')
        self.pick.pack(fill='x', pady=2)
        self.pick.bind('<<ComboboxSelected>>', lambda e: self.select(self.rows()[self.pick.current()]))

        self.details = tk.StringVar()
        detail=ttk.Frame(right);detail.pack(fill='both',expand=True,pady=(6,0))
        reason=tk.Text(detail,wrap='word',height=3,state='disabled',relief='flat',padx=5,pady=4)
        reason_scroll=ttk.Scrollbar(detail,command=reason.yview)
        reason.configure(yscrollcommand=reason_scroll.set)
        reason_scroll.pack(side='right',fill='y');reason.pack(side='left',fill='both',expand=True)
        def show_details(*_):
            reason.configure(state='normal');reason.delete('1.0','end')
            reason.insert('1.0',self.details.get());reason.configure(state='disabled')
        self.details.trace_add('write',show_details)
        ttk.Label(right,textvariable=self.view_note,wraplength=306,style='Mode.TLabel').pack(anchor='w')

        frame = ttk.Frame(body)
        frame.pack(fill='both', expand=True)
        self.can = tk.Canvas(frame, bg=theme.CANVAS_BG, highlightthickness=0,takefocus=True)
        sc = ttk.Scrollbar(frame, command=self.can.yview)
        xs=ttk.Scrollbar(frame,orient='horizontal',command=self.can.xview)
        xs.pack(side='bottom',fill='x')
        self.can.configure(yscrollcommand=sc.set,xscrollcommand=xs.set)
        sc.pack(side='right', fill='y')
        self.can.pack(fill='both', expand=True)
        self.can.bind('<Button-1>', self.press)
        self.can.bind('<B1-Motion>', self.motion)
        self.can.bind('<ButtonRelease-1>', self.release)
        self.can.bind('<Double-Button-1>', self.double_click)
        self.can.bind('<Configure>', lambda e: self.draw())
        bind_navigation(self.can,self.change_zoom)

        # Keyboard shortcuts when canvas or pane has focus
        self.can.bind('1', lambda e: self.quick_verdict('correct'))
        self.can.bind('2', lambda e: self.quick_verdict('incorrect'))
        self.can.bind('3', lambda e: self.quick_verdict('incorrect',blank=True))
        self.can.bind('4', lambda e: self.quick_verdict('partial'))
        self.can.bind('<space>', lambda e: self.next_issue())
        from core.platform_utils import bind_undo
        bind_undo(self.can,self.undo_key)

    def undo_key(self,event=None):
        self.undo()
        return 'break'

    def update_review_tools(self):
        from core.review_fast import batch_issues
        count=len(batch_issues(self.app.project,self.run,getattr(self.app,'grading_pending',())))
        self.fast_button.configure(text=f'疑点快刷（剩余 {count} 题）',state='normal' if count else 'disabled')
        self.undo_button.configure(state='normal' if self.history else 'disabled')

    def undo(self,*,show=True):
        if getattr(self.app,'grading_task',False):
            if self.app.locked(allow_grading=True):return None
        elif self.app.locked():return None
        project=self.app.project
        while self.history:
            owner,run,row,before=self.history[-1]
            if run.get('submission') in getattr(self.app,'grading_pending',()):return None
            if (owner is project and run.get('revision')==project['revision'] and
                any(current is run for current in project['runs']) and any(item is row for item in run['results'])):
                break
            self.history.pop()
        else:
            self.update_review_tools()
            return None
        after=copy.deepcopy(row)
        row.clear();row.update(copy.deepcopy(before[0]))
        if not self.save_run_edits(run,(row,)):
            row.clear();row.update(after)
            return None
        self.history.pop()
        if after.get('review_sample'):
            from core.review_journal import record
            record(self.app,run,[row],'undo',after)
        if show:
            self.focus_issue(run,row,scroll=run is not self.run or self.page_index!=self.sub()['mapping'].index(row['page']))
            self.adjusted_position=row if before[1] else None
        elif row is self.adjusted_position:
            self.adjusted_position=row if before[1] else None
        self.update_review_tools()
        self.app.status.set(f"已撤销第 {row['label']} 题的上一次操作")
        return run,row

    def spot_check(self,*,sheet=False):
        from core.spot_check import show
        show(self,sheet=sheet)

    def show_trial(self,run):
        self.trial_run=run
        self.update_trial()

    def update_trial(self):
        from core.spot_check import trial_remaining
        self.trial_panel.pack_forget()
        if not self.run or self.run is not self.trial_run:return
        n=len(trial_remaining(self.app.project,self.run))
        self.resume_btn.configure(text=f'继续批剩余 {n} 份' if n else '本批无未批作业',state='normal' if n else 'disabled')
        self.trial_panel.pack(before=self.review_body,fill='x')

    def correction_summary(self):
        from collections import Counter
        counts=Counter()
        for run in self.app.project.get('runs',[]):
            for row in run.get('results',[]):
                for change in row.get('correction_log',[]):
                    pair=(change['before']['verdict'],change['after']['verdict'])
                    names={'correct':'正确','partial':'半对','incorrect':'错误','needs_review':'待复核'}
                    label=' → '.join(names.get(v,str(v)) for v in pair) if pair[0]!=pair[1] else '修正转录或空白状态'
                    counts[label]+=1
        messagebox.showinfo('本项目改判统计','\n'.join(f'{k}  {v} 次' for k,v in counts.most_common()) or '暂无教师改判记录。')

    def open_fast_review(self):
        if not self.allowed():return
        from core.review_fast import FastReviewWindow, batch_issues
        items=batch_issues(self.app.project,self.run,getattr(self.app,'grading_pending',()))
        if items:self.fast_window=FastReviewWindow(self,items)

    def focus_issue(self,run,row,*,scroll=True,index=None):
        if index is None:index=next(i for i,item in enumerate(self.app.project['runs']) if item is run)
        getattr(self.app,'select_run_index',self.app.runbox.current)(index)
        if run is not self.run:self.load(run,draw=False)
        self.page_index=self.sub()['mapping'].index(row['page'])
        self.select(row)
        self.can.focus_set()
        if scroll:
            from core.review_cleanup import single_slot
            q=next((q for q in self.app.project['questions'] if q['id']==row['id']),{})
            target=next((b for b in (row.get('mark_box'),row.get('all_ink_bbox'),single_slot(q),q.get('write_box')) if valid_box(b)),None)
            if target:
                self.can.xview_moveto(max(0,target[0]-.32*self.can.winfo_width()/max(1,self.w)))
                self.can.yview_moveto(max(0,target[1]-.32*self.can.winfo_height()/max(1,self.h)))

    def _auto_place_fallback(self,row):
        """Place a clean default mark in the best available anchor when position_pending."""
        if row.get('final_source_conflict'):return False
        project=getattr(self.app,'project',None) or {}
        q=next((item for item in project.get('questions',()) if item.get('id')==row.get('id')),{})
        if needs_comparison_position(row,q):
            return False
        anchor=next((box for box in (
            row.get('final_answer_bbox'),row.get('answer_bbox'),row.get('ink_bbox'),
            row.get('print_number_bbox') if row.get('is_blank') else None,
            q.get('choice_slot_box'),q.get('write_box'),q.get('number_bbox')
        ) if valid_box(box)),None)
        if anchor is None:return False
        cx,cy=(anchor[0]+anchor[2])/2,(anchor[1]+anchor[3])/2
        ReviewPane._place_point_mark(self,row,cx,cy)
        return True

    def review_card(self,run,row,verdict):
        before=review_snapshot(self,row)
        is_blank=verdict=='blank'
        target_verdict='incorrect' if is_blank else verdict
        if not is_blank and (row.get('position_pending') or not valid_box(row.get('mark_box'))):
            project=getattr(self.app,'project',None) or {}
            q=next((q for q in project.get('questions',()) if q['id']==row['id']),{})
            if not is_comparison(q):
                row['verdict']=target_verdict
                ReviewPane._auto_place_fallback(self,row)
        # 快刷卡片可能来自另一张学生卷，必须使用该卡对应的核对图。
        self._apply_verdict(row,target_verdict,'' if is_blank else row.get('transcription',''),is_blank,False,run)
        return commit_review_edit(self,run,row,before,rollback=True)

    def confirm_card_position(self,run,row):
        if row.get('verdict') not in DECIDED:return False
        before=review_snapshot(self,row)
        if row.get('position_pending') or not valid_box(row.get('mark_box')):
            if not ReviewPane._auto_place_fallback(self,row):
                return False
        row.update(reviewed=True,geometry_review=False,position_pending=False)
        confirm_final_position(row)
        return commit_review_edit(self,run,row,before,rollback=True)

    def place_card_position(self,run,row,x,y):
        if not (0<x<1 and 0<y<1):return False
        before=review_snapshot(self,row)
        ReviewPane._place_point_mark(self,row,x,y)
        return commit_review_edit(self,run,row,before,rollback=True)

    def set_zoom(self,zoom):
        self.zoom=zoom
        self.draw()
        if zoom in ('page','width'):
            self.can.xview_moveto(0)
            self.can.yview_moveto(0)

    def change_zoom(self,factor,point=None):
        if not self.run or self.drag or not getattr(self,'display_size',None):return
        target=bounded_zoom(self.relative_zoom,factor)
        if self.zoom==target:return
        self.zoom=target
        point=point or (self.can.winfo_width()/2,self.can.winfo_height()/2)
        resize_centered(self.can,lambda:(self.w,self.h),self.draw,point)

    def adjacent_run(self,delta):
        if not self.allowed():return
        bid=self.sub().get('batch_id')
        project=self.app.project
        if bid:
            family={i:r for i,r in latest_runs(project,bid).items() if i not in getattr(self.app,'grading_pending',())}
        else:
            family={r['submission']:r for r in project['runs'] if
                    r['revision']==project['revision'] and not r.get('comparison_only') and not project['submissions'][r['submission']].get('batch_id')
                    and not project['submissions'][r['submission']].get('excluded')}
        ordered=sorted(family)
        if self.run['submission'] not in family:return
        dest=ordered.index(self.run['submission'])+delta
        if not 0<=dest<len(ordered):
            self.app.status.set('当前批次已到'+('最后一份' if delta>0 else '第一份'));return
        run=family[ordered[dest]]
        index=next(i for i,r in enumerate(project['runs']) if r is run)
        getattr(self.app,'select_run_index',self.app.runbox.current)(index)
        self.load(run)
        self.can.xview_moveto(0);self.can.yview_moveto(0)

    def load(self, run,*,draw=True):
        if run is not self.run:
            self.drag=None
            self.page_index = number_adjust.retained_face(self.app.project,self.run,run,self.page_index)
            self.selected = None
            self.adjusted_position = None
        self.run = run
        if hasattr(self,'trial_panel'):self.update_trial()
        if run:
            qs = {q['id']: q for q in self.app.project['questions']}
            if run['revision']==self.app.project['revision']:
                repair_run_preview(run,qs.values(),self.app.paper_size())
                corner_marks(self.app.project,run)
            for r in run['results']:
                init_mark(r, qs.get(r['id']))
        if draw:self.draw()

    def allowed(self):
        try:
            is_locked=self.app.locked(allow_grading=True)
        except TypeError:
            is_locked=self.app.locked()
        if is_locked or not self.run:
            return False
        if self.run.get('submission') in getattr(self.app,'grading_pending',()):
            self.app.status.set('这份正在重批，请先核对其他已完成的试卷。')
            return False
        if self.run['revision'] != self.app.project['revision']:
            messagebox.showerror('答案已变化', '请重新批改后审核')
            return False
        return True

    def sub(self):
        return self.app.project['submissions'][self.run['submission']]

    def rows(self):
        if not self.run:
            return []
        p = self.sub()['mapping'][self.page_index]
        return [r for r in self.run['results'] if r['page'] == p]

    def page(self, delta):
        if not self.run:
            return
        self.drag=None
        self.page_index = max(0, min(len(self.sub()['pages']) - 1, self.page_index + delta))
        self.selected = None
        self.adjusted_position = None
        self.can.yview_moveto(0)
        self.draw()

    def rebuild_page(self):
        if not self.allowed():
            return
        if not messagebox.askyesno('重建本页', '将覆盖本页手动位置，按保存的学生作答范围重建；无范围的题需手动定位。继续？'):
            return
        byid={q['id']:q for q in self.app.project['questions']}
        for r in self.rows():
            if 'ink_state' in r:place_mark(r,byid.get(r['id'],{}),self.app.paper_size())
            else:init_mark(r, reset=True)
            r['reviewed'] = False
        self.draw()

    def shift_page(self, x, y):
        if not self.allowed():
            return
        bid = self.sub().get('batch_id')
        page = self.sub()['mapping'][self.page_index]
        if bid:
            w, h = self.app.paper_size()
            offsets = self.app.settings().setdefault('batch_offsets', {}).setdefault(bid, {})
            old = offsets.get(str(page), [0, 0])
            offsets[str(page)] = [old[0] + x * w, old[1] + y * h]
        else:
            for r in self.rows():
                if r.get('position_pending'):continue
                b = r['mark_box']
                r['mark_box'] = [b[0] + x, b[1] + y, b[2] + x, b[3] + y]
                if review_issue(r):
                    r['reviewed'] = False
        self.draw()
        self.app.checkpoint()

    def offset(self):
        try:
            w, h = self.app.paper_size()
            xy = offset_for(self.app.project, self.sub().get('batch_id'), self.sub()['mapping'][self.page_index])
            return xy[0] / w, xy[1] / h
        except (ValueError, AttributeError):
            return 0, 0

    def approve_batch(self):
        if not self.allowed():
            return
        bid = self.sub().get('batch_id')
        if not bid:
            return
        n = approve_clear(self.app.project, bid, require_calibration=False)
        self.app.status.set(f'已通过本批次 {n} 道无争议题；待判断或待定位的题仍保留')
        self.draw()
        self.app.checkpoint()

    def next_issue(self, batch_id=None, include_unapproved=False, *, direction=1):
        if batch_id is None and not self.allowed():
            return
        bid = batch_id or self.sub().get('batch_id')
        runs = latest_runs(self.app.project, bid) if bid else {self.run['submission']: self.run}
        candidates = []
        for index, run in enumerate(self.app.project['runs']):
            if run.get('submission') in getattr(self.app,'grading_pending',()):continue
            if not any(run is rr for rr in runs.values()):
                continue
            for r in run['results']:
                if review_issue(r) or (include_unapproved and output_issue(r)):
                    candidates.append((index, run, r))
        if not candidates:
            messagebox.showinfo('复核状态', '当前批次没有待核对的疑点，无争议题已自动通过，可直接到第 5 步打印或导出。')
            return
        candidates.sort(key=lambda item:(not review_issue(item[2]),item[1]['submission'],item[2]['page']))
        current = next((i for i, (_, run, r) in enumerate(candidates) if run is self.run and r is self.selected), -1 if direction==1 else 0)
        index, run, r = candidates[(current + direction) % len(candidates)]
        self.focus_issue(run,r,index=index)

    def relocate(self,whole=False):
        if not self.allowed():return
        run=self.run
        bid=self.sub().get('batch_id')
        runs=list(latest_runs(self.app.project,bid).values()) if whole and bid else [run]
        jobs=[{**r,'results':copy.deepcopy(r['results'])} for r in runs]
        qs=copy.deepcopy(self.app.project['questions'])
        pages=[dict(p) for p in self.app.project['blank']]
        paper=self.app.paper_size()
        def job():
            local=rebuild_printed_layout(qs,pages)
            count=cleared=0
            for i,r in enumerate(jobs,1):
                self.app.events.put(('progress',f'本地重算位置：第{i}/{len(jobs)}份（不调用模型）'))
                c,d=relocate_pending(r,local,pages,paper,rebuild=True,prepared=True)
                count+=c;cleared+=d
            return count,cleared
        def done(out):
            count,cleared=out
            if count:
                for target,updated in zip(runs,jobs):target['results']=updated['results']
                self.selected=None;self.draw()
                self.app.checkpoint()
            messagebox.showinfo('本地重新定位',f'已重算 {count} 处，{cleared} 处无需再核对位置。\n已审核批注保留。单字母选择题可按已转录选项消除笔形误报；原判空白却发现笔迹时仍需判断。' if count else
                                '没有可更新的位置。此功能只处理未审核题，且需要已对齐的学生卷和同面的 16K 空白扫描。')
        self.app.worker(job,done)
        self.app.task_phase='本地读取印刷题位（不调用模型）'
        self.app.status.set(self.app.task_phase)

    def draw(self,*,marks=None):
        if hasattr(self,'fast_button'):self.update_review_tools()
        r=self.selected
        for button in self.nav_buttons:button.configure(state='normal' if self.run else 'disabled')
        self.btn_position.configure(text=('仅确认位置' if r and r.get('geometry_review') else '通过此题，保留判分'),
            style='Primary.TButton' if r and r.get('geometry_review') else 'TButton',
            state='normal' if r and r['verdict'] in DECIDED and not r.get('position_pending') and valid_box(r.get('mark_box'))
            and (r.get('geometry_review') or not r.get('reviewed')) else 'disabled')
        for button in (self.btn_ok,self.btn_err,getattr(self,'btn_blank',None)):
            if button is not None:button.configure(state='normal' if r and not r.get('position_pending') else 'disabled')
        if r is None:
            self.info.set('点击卷面批注，或跳到下一道待复核。' if self.run else '批改完成后，在这里核对试卷。')
            self.details.set('')
        if not self.run:
            self.can.delete('all')
            self.paper_item=None
            self.page_label.set('暂无批改结果')
            self.pick.configure(values=());self.pick.set('')
            self.view_note.set('')
            return
        side = self.sub()['mapping'][self.page_index]
        pg = self.run.get('review_pages', {}).get(str(side), self.sub()['pages'][self.page_index])
        reg=self.run.get('registrations', {}).get(str(side), {})
        mode=reg.get('mode');ink=reg.get('ink_status')
        self.view_note.set(
            '学生原卷纸面 · 已换算原批注' if reg.get('reframed_saved_results')
            else '学生原卷纸面 · 按印刷内容对齐' if reg.get('reference_kind')=='student_sheet_pdf'
            else '实物空白纸面 · 本地墨迹定位' if ink=='available'
            else '实物空白纸面 · 未能差分，需核对批注位置' if ink=='unavailable'
            else
            '首份实际纸面 · 打印预览' if self.run.get('registrations', {}).get(str(side), {}).get('print_frame')
            else '校正后的学生卷 · 模板打印坐标' if mode in ('registered', 'clean_affine', 'clean_homography')
            else ('模板打印预览 · 原始学生卷请点左侧按钮' if mode == 'ai_local' else '旧版扫描坐标，建议重批')
        )
        changed_page=getattr(self,'image_page',None) is not pg
        if changed_page:
            self.image_page=pg
            self.page_image=cached_rgb(pg)
            self.display_size=None
        im=self.page_image
        vw,vh=viewport(self.can)
        zoom=getattr(self,'zoom','page')
        self.w,self.h=review_raster_size(im.size,(vw,vh),zoom)
        self.relative_zoom=self.w/vw
        if hasattr(self,'zoom_label'):
            self.zoom_label.set('整页' if zoom=='page' else ('适合宽度' if zoom=='width' else f'宽度 {self.relative_zoom:.0%}'))
        resized=self.display_size!=(self.w,self.h)
        if resized:
            self.photo=ImageTk.PhotoImage(im.resize((self.w,self.h)))
            self.display_size=(self.w,self.h)
        if getattr(self,'paper_item',None) is None:
            self.paper_item=self.can.create_image(0,0,anchor='nw',image=self.photo)
            resized=True
        elif resized:
            self.can.itemconfigure(self.paper_item,image=self.photo)
        if resized:
            self.can.configure(scrollregion=(0,0,self.w,self.h))
        if marks is None or changed_page or resized or getattr(self,'_drawn_run',None) is not self.run:
            self._drawn_run=self.run
            self.can.delete('review_mark')
            marks=self.rows()
        self.can.delete('unplaced')
        name=self.sub().get('name',f"{self.run['submission']+1:03d}").rsplit(' / ',1)[-1]
        if len(name)>10:name=name[:9]+'…'
        self.page_label.set(f'{name} · {self.page_index + 1}/{len(self.sub()["pages"])} 页')
        self.pick['values'] = [r['label']+' · '+issue_label(r) for r in self.rows()]
        self.pick.set('' if self.selected is None else self.selected['label']+' · '+issue_label(self.selected))
        ox, oy = self.offset()
        pending=[r for r in self.rows() if r.get('position_pending') or not valid_box(r.get('mark_box'))]
        if pending:
            r=self.selected if self.selected in pending else pending[0]
            note=f"{len(pending)} 题没有位置 · {r['label']}｜点击此提示选题，再在卷面点落点"
            self.can.create_rectangle(0,0,self.w,28,fill=theme.GOLD_BG,outline=theme.GOLD,tags='unplaced')
            self.can.create_text(8,14,text=note,anchor='w',fill=theme.GOLD_TEXT,font=('',10,'bold'),tags='unplaced')
            self.can.tag_bind('unplaced','<Button-1>',lambda e:self.pick_unplaced(r))
        for row in marks:
            if row is not None:
                self.draw_mark(row,ox,oy)

    def _visible_mark_boxes(self,r,options=None):
        opts=display_marks(self) if options is None else options
        app=getattr(self,'app',None)
        paper=app.paper_size() if hasattr(app,'paper_size') else (195,270)
        project=getattr(app,'project',None)
        questions=project.get('questions',()) if isinstance(project,dict) else ()
        q=next((q for q in questions if q.get('id')==r.get('id')),None)
        if q and q.get('omr_boxes'):
            from core.omr_marks import automatic, mark_boxes
            if automatic(r,q):
                cells=mark_boxes(r,q,paper,run=getattr(self,'run',None),questions=questions)
                if cells:
                    return [base_mark_box(b,r['verdict'],opts,paper) for b in cells]
        return [base_mark_box(r['mark_box'],r['verdict'],opts,paper,manual_size=bool(r.get('manual_cross_size')))]

    def draw_mark(self,r,ox,oy):
        tag=f'mark_{id(r)}'
        self.can.delete(tag)
        if r.get('position_pending') or not valid_box(r.get('mark_box')):
            return
        options=display_marks(self)
        boxes=ReviewPane._visible_mark_boxes(self,r,options)
        for i,box in enumerate(boxes):
            ReviewPane._draw_symbol(self,r,ox,oy,options,tag,box,i,len(boxes))

    def _draw_symbol(self,r,ox,oy,options,tag,norm_base,index,count):
        tags=('review_mark',tag)
        ink_tags=(*tags,tag+'_ink')
        norm_sym=symbol_box(norm_base,r['verdict'],options)
        base_box=review_mark_pixels(norm_base,self.w,self.h,ox,oy)
        box=review_mark_pixels(norm_sym,self.w,self.h,ox,oy)
        color=theme.INK_PENDING if review_issue(r) else theme.INK_RED
        if r['verdict']=='correct' and options['hide_correct'] and not review_issue(r):
            pass  # Allow selection and movement, suppress only completed ticks.
        elif r['verdict']=='incorrect' and options['wrong']=='cross':
            for i,(a,b) in enumerate(cross_lines(box)):
                self.can.create_line(*a,*b,fill=color,width=2.2,capstyle='round',tags=(*ink_tags,tag+f'_cross{i}'))
        elif r['verdict'] in CHECK_VERDICTS:
            style=options.get('tick') or r.get('check_style') or variant(r['id'])
            paths=[check_points(style,box)]
            if r['verdict']=='partial':paths.append(partial_slash_points(style,box))
            for pts in paths:
                for j,(a,b) in enumerate(zip(pts,pts[1:])):
                    self.can.create_line(*a,*b,fill=color,
                        width=1.4+1.1*math.sin(math.pi*j/max(1,len(pts)-2)),capstyle='round',tags=ink_tags)
        elif r['verdict']=='needs_review':
            self.can.create_oval(*box,outline=color,width=2.0,dash=(4,3),tags=ink_tags)
            self.can.create_text(box[2]+8,box[1],text='?',fill=color,font=('',10,'bold'),tags=(*tags,tag+'_question'))
        else:
            self.can.create_oval(*box,outline=color,width=2.2,tags=ink_tags)
        if r is self.selected:
            box=base_box
            self.can.create_rectangle(*box,outline=theme.SELECTION,dash=(3,2),width=1.5,tags=(*tags,tag+'_outline'))
            if index:return
            if count==1:
                x,y=box[2:]
                self.can.create_rectangle(x-5,y-5,x+5,y+5,fill=theme.SELECTION,outline='white',tags=(*tags,tag+'_handle'))
            symbol={'correct':'✓','partial':'✓/ 半对','needs_review':'?'}.get(r['verdict'],wrong_symbol(options))
            self.can.create_text(box[0],max(10,box[1]-10),text=f"{r['label']} [{symbol}]",
                                 anchor='w',fill=theme.SELECTION,font=('',9,'bold'),tags=(*tags,tag+'_label'))

    def resize_mark(self,row,previous,ox,oy):
        tag=f'mark_{id(row)}'
        opts=display_marks(self)
        app=getattr(self,'app',None)
        paper=app.paper_size() if hasattr(app,'paper_size') else (195,270)
        msize=bool(row.get('manual_cross_size'))
        norm_base=base_mark_box(row['mark_box'],row['verdict'],opts,paper,manual_size=msize)
        base_box=review_mark_pixels(norm_base,self.w,self.h,ox,oy)
        box=review_mark_pixels(symbol_box(norm_base,row['verdict'],opts),self.w,self.h,ox,oy)
        x,y,u,v=box
        if row['verdict'] in CHECK_VERDICTS:
            prev_base=base_mark_box(previous,row['verdict'],opts,paper,manual_size=msize)
            l,t,r,b=review_mark_pixels(symbol_box(prev_base,row['verdict'],opts),self.w,self.h,ox,oy)
            self.can.scale(tag+'_ink',l,t,(u-x)/(r-l),(v-y)/(b-t))
            self.can.move(tag+'_ink',x-l,y-t)
        elif row['verdict']=='incorrect' and display_marks(self)['wrong']=='cross':
            for i,(a,b) in enumerate(cross_lines(box)):
                self.can.coords(tag+f'_cross{i}',*a,*b)
        else:
            self.can.coords(tag+'_ink',*box)
            if row['verdict']=='needs_review':
                self.can.coords(tag+'_question',u+8,y)
        x,y,u,v=base_box
        self.can.coords(tag+'_outline',*base_box)
        self.can.coords(tag+'_handle',u-5,v-5,u+5,v+5)
        self.can.coords(tag+'_label',x,max(10,y-10))

    def save_edits(self,*rows):
        return ReviewPane.save_run_edits(self,getattr(self,'run',None),rows)

    def save_run_edits(self,run,rows):
        try:
            save=getattr(self.app,'checkpoint_review',None)
            if save:save(run,rows)
            else:self.app.checkpoint()
            return True
        except (OSError,ValueError) as exc:
            messagebox.showerror('批注自动保存失败',f'{exc}\n可尝试保存，或用「另存为」保留当前更改。')
            return False

    def select(self, r):
        previous=self.selected
        if r is not previous:self.adjusted_position=None
        self.selected = r
        self.trans.delete('1.0', 'end')
        self.trans.insert('1.0', r.get('transcription', ''))
        self.trans.edit_reset()
        ReviewPane.update_selection_info(self,r)
        self.draw(marks=(previous,r) if previous is not r else (r,))

    def update_selection_info(self,r):
        v_text = {'correct': '正确 ✓', 'partial': '半对 ✓/', 'incorrect': '错误 '+wrong_symbol(display_marks(self)), 'needs_review': '待复核 ?'}.get(r['verdict'], r['verdict'])
        hint='点「确认位置」或直接点正确/错误一步完成，可先拖动微调' if r.get('geometry_review') and r['verdict']!='needs_review' else '可直接拖动批注，点正确/错误一步完成'
        if r.get('position_pending'):
            hint='已有判分：在卷面点一下保留的答案即可一步完成' if r['verdict'] in DECIDED else '请在卷面点击这题的作答位置（或直接点「未作答」）'
        elif valid_box(r.get('mark_box')) and len(ReviewPane._visible_mark_boxes(self,r))>1:
            hint='本题按实涂选项逐个标注，点任一标记可选中整题，不能单独拖动'
        self.info.set(f"第 {r['label']} 题 · {v_text} · {issue_label(r)}\n{hint}")
        q = next((q for q in self.app.project['questions'] if q['id'] == r['id']), {})
        self.details.set(
            '参考答案：' + q.get('answer', '') +
            '\n判分理由：' + r.get('reason', '') +
            ('\n识别提示：' + r['note'] if r.get('note') and r['verdict']=='needs_review' else '') +
            ('\n定位提示：' + (r.get('mapping_note') or r.get('geometry_note') or '请确认落点') if (r.get('geometry_review') or r.get('position_pending') or r.get('template_mark_fallback')) else '') +
            ('\n教师痕迹：' + str(r.get('teacher_marks', '')) if r.get('teacher_marks') else '')
        )

    def pick_unplaced(self,r):
        if self.allowed():self.select(r)
        return 'break'

    def _place_point_mark(self,r,x,y):
        r['mark_box'] = [max(.003, x - .02), max(.003, y - .013), min(.997, x + .02), min(.997, y + .013)]
        confirm_final_position(r)
        r['position_pending'] = False
        r['geometry_review'] = False
        r['manual_mark'] = True
        if r['verdict'] in CHECK_VERDICTS:
            paper=self.app.paper_size()
            size=min(8,1.98*paper[0]*min(x,1-x),1.98*paper[1]*min(y,1-y)/.72)
            r['mark_box'] = check_box([x, y], paper,size)
        elif r.get('single_choice') or (hasattr(self,'_is_choice') and self._is_choice(r)):
            r['mark_box'] = choice_mark_box((x, y), self.app.paper_size(), r.get('ink_bbox'))
        init_mark(r)
        r['reviewed'] = r['verdict'] in DECIDED

    def press(self, e):
        self.can.focus_set()
        if not self.allowed():
            return
        if 'unplaced' in self.can.gettags('current'):return
        ox, oy = self.offset()
        x = self.can.canvasx(e.x) / self.w - ox
        y = self.can.canvasy(e.y) / self.h - oy
        if self.selected and (self.selected.get('position_pending') or not valid_box(self.selected.get('mark_box'))):
            r = self.selected
            if not (0<x<1 and 0<y<1):return
            before=review_snapshot(self,r)
            ReviewPane._place_point_mark(self,r,x,y)
            self.adjusted_position = None if r['reviewed'] else r
            if not commit_review_edit(self,getattr(self,'run',None),r,before):return
            self.select(r)
            if r['reviewed']:
                if hasattr(self.app,'status'):
                    self.app.status.set(f"第 {r['label']} 题已落点并确认")
                if hasattr(self,'advance_if_needed'):
                    self.advance_if_needed()
            return
        if self.selected and valid_box(self.selected.get('mark_box')):
            boxes = ReviewPane._visible_mark_boxes(self,self.selected)
            vb = boxes[0]
            if len(boxes)==1 and abs(x - vb[2]) * self.w < 12 and abs(y - vb[3]) * self.h < 12:
                self.drag_before=review_snapshot(self,self.selected)
                self.drag = ('resize', x, y, vb.copy())
                return
        opts=display_marks(self)
        hits = []
        for r in self.rows():
            if r.get('position_pending') or not valid_box(r.get('mark_box')):
                continue
            boxes=ReviewPane._visible_mark_boxes(self,r,opts)
            for vb in boxes:
                if vb[0] - .01 <= x <= vb[2] + .01 and vb[1] - .008 <= y <= vb[3] + .008:
                    hits.append((r, vb, len(boxes)))
        if hits:
            r, _, count = min(hits, key=lambda item: (item[1][2] - item[1][0]) * (item[1][3] - item[1][1]))
            self.select(r)
            # 多个自动标记共用一条成绩，不能把任意一格拖成全题唯一的手调框。
            if count>1:
                self.drag=None
                return
            self.drag_before=review_snapshot(self,r)
            self.drag = ('move', x, y, r['mark_box'].copy())

    def motion(self, e):
        if not self.drag or not self.selected:
            return
        kind, x, y, b = self.drag
        ox, oy = self.offset()
        nx = self.can.canvasx(e.x) / self.w - ox
        ny = self.can.canvasy(e.y) / self.h - oy
        if kind == 'resize':
            box = [b[0], b[1], min(.997, max(b[0] + .008, nx)), min(.997, max(b[1] + .006, ny))]
        else:
            dx = max(.003 - b[0], min(.997 - b[2], nx - x))
            dy = max(.003 - b[1], min(.997 - b[3], ny - y))
            box = [b[0] + dx, b[1] + dy, b[2] + dx, b[3] + dy]
        if kind == 'resize' and self.selected['verdict'] in CHECK_VERDICTS:
            mm = max(3, min(18, (box[2] - box[0]) * self.app.paper_size()[0]))
            box = check_box([(b[0] + b[2]) / 2, (b[1] + b[3]) / 2], self.app.paper_size(), mm)
        if min(box) < 0 or max(box) > 1:
            return
        row=self.selected
        previous=row['mark_box']
        if box==previous:
            return
        row['mark_box']=box
        row['manual_mark']=True
        if kind=='resize' and row['verdict']=='incorrect' and display_marks(self)['wrong']=='cross':
            row['manual_cross_size']=True
        row['reviewed']=False
        self.adjusted_position=row
        if kind=='move':
            self.can.move(f'mark_{id(row)}',(box[0]-previous[0])*self.w,(box[1]-previous[1])*self.h)
        else:
            self.resize_mark(row,previous,ox,oy)

    def release(self, e):
        row=self.selected
        drag=self.drag
        self.drag=None
        before=getattr(self,'drag_before',None)
        self.drag_before=None
        if drag and row:
            if row['mark_box']==drag[3]:
                if before is not None and row!=before[0]:
                    row.clear();row.update(before[0])
                    self.adjusted_position=row if before[1] else None
                    self.draw(marks=(row,))
                return
            confirm_final_position(row)
            self.draw(marks=(row,))
            commit_review_edit(self,getattr(self,'run',None),row,before)

    def double_click(self, e):
        if not self.allowed() or not self.selected:
            return
        nxt = 'incorrect' if self.selected['verdict'] in CHECK_VERDICTS else 'correct'
        self.quick_verdict(nxt, advance=False)

    def quick_verdict(self,verdict,advance=None,*,blank=False):
        """Confirm score and visible mark position in one click; never approve a missing mark."""
        if not self.allowed() or not self.selected:
            return
        r=self.selected
        if r.get('position_pending') and not blank:
            messagebox.showinfo('待定位','请先在卷面上点击该题的作答位置')
            return
        before=review_snapshot(self,r)
        is_blank=verdict!='correct' and blank
        text='' if is_blank else self.trans.get('1.0','end').strip()
        adjusted=advance is not False and getattr(self,'adjusted_position',None) is r
        location_pending=ReviewPane._apply_verdict(self,r,verdict,text,is_blank,adjusted)
        self.adjusted_position=None
        self.select(r)
        if not commit_review_edit(self,getattr(self,'run',None),r,before):return
        self.app.status.set(f"第 {r['label']} 题已确认判分"+('，请继续点击作答位置' if location_pending else '和位置'))
        if not location_pending:self.advance_if_needed(advance)

    def _apply_verdict(self,r,verdict,text,is_blank,adjusted=False,run=None):
        if run is None:run=getattr(self,'run',None)
        questions=(getattr(self.app,'project',None) or {}).get('questions',())
        q=next((item for item in questions if item['id']==r['id']),{})
        comparison=is_comparison(q)
        manual_circle=comparison and (r.get('manual_mark') or r.get('teacher_position')) and valid_box(r.get('mark_box'))
        was_blank=bool(r.get('is_blank'))
        r['is_blank']=is_blank
        old_verdict = r['verdict']
        r['verdict'] = verdict
        if verdict=='partial':r['score_ratio']=.5
        else:r.pop('score_ratio',None)
        r['transcription'] = text
        if 'student_choices' in r:
            from core.choice_stats import selected
            r['student_choices']=selected(q,r)
        r['teacher_verdict'] = True
        r.pop('auto_approved', None)
        r['reason'] = '教师已核对原卷并确认判分'
        if r.get('final_source_conflict'):
            hold_final_position(r)
            return True
        if was_blank and not is_blank and not adjusted and not manual_circle:
            # A number circle is not evidence for where an answer was written.
            answer=next((b for b in (r.get('final_answer_bbox'),r.get('ink_bbox'),r.get('answer_bbox'))
                         if valid_box(b) and b!=r.get('print_number_bbox') and b!=r.get('number_bbox')),None)
            if answer:
                r['mark_box']=padded(answer,.004,.003)
                r['position_pending']=False
            else:
                r['position_pending']=True
        if is_blank and not manual_circle and (not r.get('manual_mark') or r.get('position_pending') or not valid_box(r.get('mark_box'))):
            anchor=next((box for box in (r.get('print_number_bbox'),q.get('number_bbox'),q.get('write_box')) if valid_box(box)),None)
            if anchor is not None:
                cx,cy=(anchor[0]+anchor[2])/2,(anchor[1]+anchor[3])/2
                dx=min(.015,(anchor[2]-anchor[0])*.52);dy=min(.008,(anchor[3]-anchor[1])*.52)
                r['mark_box']=[max(.003,cx-dx),max(.003,cy-dy),min(.997,cx+dx),min(.997,cy+dy)]
                r['position_pending']=False
                init_mark(r)

        # Preserve dragged center when converting between ✓ and ○
        b = r.get('mark_box')
        short=r.get('single_choice') or self._is_choice(r)
        if manual_circle and old_verdict!=verdict:
            r.pop('corner_target',None)
        elif not is_blank and valid_box(b) and (old_verdict in CHECK_VERDICTS)!=(verdict in CHECK_VERDICTS) and not r.get('position_pending'):
            cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
            if verdict in CHECK_VERDICTS:
                mm = r.get('check_mm') or max(5, min(10, (b[3] - b[1]) * self.app.paper_size()[1]))
                if short:mm=min(mm,7)
                r['mark_box'] = check_box([cx, cy], self.app.paper_size(), mm)
            else:
                # Preserve the manually dragged center, and size the circle
                # from measured handwriting if this result has local evidence.
                ink=r.get('ink_bbox')
                if short:
                    r['mark_box']=choice_mark_box((cx,cy),self.app.paper_size(),ink)
                elif valid_box(ink):
                    hw=(ink[2]-ink[0])/2+.004
                    hh=(ink[3]-ink[1])/2+.003
                else:
                    hw=max((b[2]-b[0])/2,.025/2)
                    hh=max((b[3]-b[1])/2,.018/2)
                if not short:
                    r['mark_box'] = [max(.003, cx - hw), max(.003, cy - hh), min(.997, cx + hw), min(.997, cy + hh)]

        if run and hasattr(self.app,'project') and any(item is r for item in run.get('results',[])):
            if comparison and place_review_mark(r,old_verdict,q,self.app.paper_size(),run,questions):
                r['uncertain']=False
                r.pop('model_request_failed',None)
            corner_marks(self.app.project,run,[r])
        location_pending=(bool(r.get('position_pending')) or not valid_box(r.get('mark_box')))
        r['geometry_review']=location_pending
        r['reviewed']=not location_pending
        return location_pending

    def _is_choice(self,r):
        from core.choices import choice_key
        return any(q['id']==r['id'] and choice_key(q) for q in self.app.project['questions'])

    @staticmethod
    def _can_confirm_position(r):
        return r['verdict'] in DECIDED and not r.get('position_pending') and valid_box(r.get('mark_box'))

    def confirm_location(self):
        if not self.allowed() or not self.selected:return
        r=self.selected
        if not ReviewPane._can_confirm_position(r):return
        before=review_snapshot(self,r)
        r.update(reviewed=True,geometry_review=False)
        confirm_final_position(r)
        r.pop('auto_approved', None)
        self.adjusted_position = None
        self.select(r)
        if not commit_review_edit(self,getattr(self,'run',None),r,before):return
        self.app.status.set(f"第 {r['label']} 题已确认位置，保留原判分")
        self.advance_if_needed()

    def advance_if_needed(self, advance=None):
        should_advance = self.auto_next.get() if advance is None else advance
        if should_advance:
            bid = self.sub().get('batch_id')
            runs = latest_runs(self.app.project, bid) if bid else {self.run['submission']: self.run}
            has_more = any(review_issue(item) for rr in runs.values() for item in rr['results'])
            if has_more:
                self.next_issue()

    def scale(self, f):
        if not self.allowed() or not self.selected:
            return
        r = self.selected
        b = r['mark_box']
        if not valid_box(b):return
        if len(ReviewPane._visible_mark_boxes(self,r))>1:return
        cx = (b[0] + b[2]) / 2
        cy = (b[1] + b[3]) / 2
        if r['verdict'] in CHECK_VERDICTS:
            box = check_box([cx, cy], self.app.paper_size(), max(3, min(18, (b[2] - b[0]) * self.app.paper_size()[0] * f)))
        else:
            box = [cx - (cx - b[0]) * f, cy - (cy - b[1]) * f, cx + (b[2] - cx) * f, cy + (b[3] - cy) * f]
        if min(box) < 0 or max(box) > 1:
            return
        if box==b:return
        before=review_snapshot(self,r)
        r.update(mark_box=box,reviewed=False,manual_mark=True)
        self.adjusted_position=r
        self.draw(marks=(r,))
        commit_review_edit(self,self.run,r,before)

    def refit(self):
        if not self.allowed() or not self.selected:
            return
        r = self.selected
        q = next((q for q in self.app.project['questions'] if q['id'] == r['id']), {})
        before=review_snapshot(self,r)
        if r.get('coordinate_space') == 'template':
            place_mark(r, q, self.app.paper_size())
        elif 'registration' in r:
            reanchor([r], [q], {str(r['page']): r['registration']}, self.app.paper_size())
        else:
            init_mark(r, q, True)
        r['reviewed'] = False
        self.select(r)
        commit_review_edit(self,self.run,r,before)

    def batch(self, whole):
        if not self.allowed():
            return
        rows = self.run['results'] if whole else self.rows()
        eligible = [r for r in rows if not review_issue(r)]
        skipped = len(rows) - len(eligible)
        if messagebox.askyesno('批量审核', f'将确认{len(eligible)}题；跳过{skipped}道待复核题。继续？'):
            for r in eligible:
                r['reviewed'] = True
                r.pop('auto_approved', None)
            if self.selected:
                self.select(self.selected)
            self.app.checkpoint()
            self.app.status.set(f'已批量审核{len(eligible)}题，保留{skipped}题待处理。')

    def apply_style(self):
        if not self.allowed():
            return
        for r in self.run['results']:
            if r['verdict'] in CHECK_VERDICTS:
                r['check_style'] = variant(r['id']) if self.style.get() == '随机' else self.style.get()
                r['reviewed'] = False
        self.draw()
