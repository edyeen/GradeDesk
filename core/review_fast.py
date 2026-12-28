"""Review local answer crops without opening every full sheet."""
from collections import OrderedDict
import math
try:
    from core import dialog_ui
    import tkinter as tk
    from tkinter import ttk
except ImportError:
    tk = None
    ttk = None

from PIL import Image, ImageDraw
try:
    from PIL import ImageTk
except ImportError:
    ImageTk = None

try:
    from core import theme
except ImportError:
    theme = None
from core.batching import latest_runs
from core.layout import review_issue
from core.image_store import cached_rgb
from core.marks import DECIDED, valid_box, wrong_symbol
from core.print_geometry import physical_box


def batch_issues(project,current,blocked=()):
    if not current or current['revision']!=project['revision'] or current.get('comparison_only'):
        return []
    submission=project['submissions'][current['submission']]
    batch=submission.get('batch_id')
    runs=latest_runs(project,batch) if batch else ({} if submission.get('excluded') else {current['submission']:current})
    return [(run,row) for index,run in sorted(runs.items()) if index not in blocked
            for row in sorted(run['results'],key=lambda item:item['page']) if review_issue(row)]


class IssueQueue:
    def __init__(self,items):
        self.items=list(items)
        self.index=-1
        self.advance()

    @property
    def current(self):
        return self.items[self.index] if self.index>=0 else None

    @property
    def remaining(self):
        return sum(review_issue(row) for _,row in self.items)

    def advance(self):
        start=self.index
        for step in range(1,len(self.items)+1):
            i=(start+step)%len(self.items)
            if review_issue(self.items[i][1]):
                self.index=i
                return self.current
        self.index=-1
        return None

    def extend(self,items):
        seen={(id(run),id(row)) for run,row in self.items}
        for run,row in items:
            key=(id(run),id(row))
            if key not in seen and review_issue(row):
                self.items.append((run,row))
                seen.add(key)
        if self.current is None:self.advance()

    def revisit(self,run,row):
        for index,(prior,item) in enumerate(self.items):
            if prior is run and item is row:
                self.index=index
                return
        if review_issue(row):
            self.items.append((run,row));self.index=len(self.items)-1

    def apply(self,action,save):
        if not self.current or not save(*self.current,action):
            return False
        self.advance()
        return True


def crop_boxes(run,row,question,aligned):
    """Use the original read window and include evidence outside the answer box."""
    frame=run.get('registrations',{}).get(str(row['page']),{}).get('print_frame')
    if aligned or run.get('coordinate_space')!='template':
        boxes=[row.get(key) for key in ('read_box','review_read_box','other_choice_box',
                                      'ink_bbox','all_ink_bbox','answer_bbox','final_answer_bbox')]
        if frame:
            # The pipeline stores the read windows and local ink in template
            # space, but answer_bbox and review_pages in paper-frame space.
            local_ink=boxes[3]
            boxes=[physical_box(box,frame) if valid_box(box) else None for box in boxes[:5]]+boxes[5:]
            if row.get('tf_status')=='resolved' or local_ink==row.get('final_answer_bbox'):
                boxes[3]=local_ink
        target=question.get('write_box') if aligned else None
        if frame and valid_box(target):target=physical_box(target,frame)
        if aligned and question.get('omr_boxes'):
            number=question.get('number_bbox')
            boxes.append(physical_box(number,frame) if frame else number)
    else:
        # An old project may have only a raw scan and an incompatible
        # template-space result. Open the full page in this case.
        boxes=[];target=None
    if not row.get('position_pending') and (aligned or run.get('coordinate_space')!='template'):
        boxes.append(row.get('mark_box'))
    boxes=[box for box in (*boxes,target) if valid_box(box)]
    if not boxes:return None,None
    x,y=min(b[0] for b in boxes),min(b[1] for b in boxes)
    u,v=max(b[2] for b in boxes),max(b[3] for b in boxes)
    dx=max(.018,(u-x)*.07);dy=max(.012,(v-y)*.12)
    return [max(0,x-dx),max(0,y-dy),min(1,u+dx),min(1,v+dy)],target


def _reading_text(run,row,original):
    item=run.get('dual_review',{}).get('items',{}).get(row['id']) or {}
    from core.dual_review import read_status
    def rendering(value):
        if value.get('model_request_failed'):
            return value.get('reason') or '模型请求未完成，请核对调用记录'
        text=value.get('transcription') or value.get('letter')
        answer='未作答' if value.get('is_blank') else str(text or ('看不清' if value else '无记录'))
        reason=value.get('reason') or value.get('note')
        return answer+('\n理由  '+str(reason) if reason else '')
    first=row.get('tf_reading') or item.get('first') or original or row
    second=row.get('tf_second') or item.get('second') or {}
    if row.get('model_request_failed') and not row.get('teacher_verdict'):
        return '请求失败  '+rendering(row)
    result='\n当前  半对 ✓/' if row.get('verdict')=='partial' else ''
    tie=run.get('precision_review',{}).get('items',{}).get(row['id']) or {}
    if tie.get('state')=='missing' or row.get('auto_review')=='incomplete':
        result+='\n'+str(row.get('reason') or '复核请求未完成，请核对调用记录')
    judge=row.get('card_judge') or {}
    if judge:result+='\n终审建议  '+str(judge.get('reason') or '请核对原卷')
    return f'初判 [{read_status(first)}] {rendering(first)}\n复判 [{read_status(second)}] {rendering(second)}'+result


def read_crop(project,images,run,row,question):
    sub=project['submissions'][run['submission']]
    side=row['page']
    aligned=run.get('review_pages',{}).get(str(side))
    page=aligned or sub['pages'][sub['mapping'].index(side)]
    rect,target=crop_boxes(run,row,question,bool(aligned))
    if rect is None:return None
    key=id(page)
    entry=images.get(key)
    if entry is None:
        entry=(page,cached_rgb(page))
        images[key]=entry
        while len(images)>6:images.popitem(last=False)
    else:images.move_to_end(key)
    image=entry[1]
    w,h=image.size
    x,y=math.floor(rect[0]*w),math.floor(rect[1]*h)
    crop=image.crop((x,y,math.ceil(rect[2]*w),math.ceil(rect[3]*h)))
    return crop,target,(x,y,w,h),row

class FastReviewWindow(tk.Toplevel if tk is not None else object):
    def __init__(self,pane,items):
        super().__init__(pane.app.root)
        self.pane=pane;self.app=pane.app;self.queue=IssueQueue(items)
        self.source_run=items[0][0]
        self.images=OrderedDict();self.current_crop=None;self.crop_rect=None
        self.questions={q['id']:q for q in self.app.project['questions']}
        self.originals={}
        self.title('疑点快刷');self.geometry('1000x650');self.minsize(750,500)
        self.transient(self.app.root)
        title=ttk.Frame(self,padding=(16,12));title.pack(fill='x')
        self.counter=tk.StringVar(self)
        ttk.Label(title,textvariable=self.counter,style='Title.TLabel').pack(side='left')
        ttk.Button(title,text='关闭',command=self.close).pack(side='right')
        body=ttk.Frame(self,padding=(16,0,16,16));body.pack(fill='both',expand=True)
        rail=ttk.Frame(body,width=355)
        rail.pack(side='right',fill='y',padx=(12,0));rail.pack_propagate(False)
        side=dialog_ui.form(rail,(14,12),request=False)
        side.configure(style='Card.TFrame')
        self.identity=tk.StringVar(self);self.answer=tk.StringVar(self)
        ttk.Label(side,textvariable=self.identity,style='CardTitle.TLabel',wraplength=292).pack(anchor='w')
        ttk.Label(side,text='参考答案',style='Mode.TLabel').pack(anchor='w',pady=(10,0))
        ttk.Label(side,textvariable=self.answer,font=('',21,'bold'),wraplength=290).pack(anchor='w',pady=(1,8))
        detail=ttk.Frame(side);detail.pack(fill='both',expand=True)
        self.notes=tk.Text(detail,wrap='word',width=18,height=4,relief='flat',state='disabled',takefocus=False,padx=5,pady=5)
        scroll=ttk.Scrollbar(detail,command=self.notes.yview)
        self.notes.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right',fill='y');self.notes.pack(side='left',fill='both',expand=True)
        actions=ttk.Frame(side);actions.pack(fill='x',pady=(8,0))
        self.decision_buttons=[]
        for i,(label,action) in enumerate((('✓ 正确 (1)','correct'),(wrong_symbol(self.app.mark_options)+' 错误 (2)','incorrect'),
                                           ('未作答 (3)','blank'),('✓/ 半对 (4)','partial'),('跳过 (空格)','skip'))):
            actions.columnconfigure(i%2,weight=1)
            button=ttk.Button(actions,text=label,style='Primary.TButton' if i==0 else 'TButton',
                              command=lambda a=action:self.dispatch(a))
            button.grid(row=i//2,column=i%2,sticky='ew',padx=2,pady=3)
            self.decision_buttons.append(button)
        self.position=ttk.Button(side,text='保留原判分并确认位置 (Enter)',command=lambda:self.dispatch('position'))
        self.position.pack(fill='x',pady=3)
        self.undo_button=ttk.Button(side,text='撤销 (Ctrl+Z)',command=lambda:self.dispatch('undo'))
        self.undo_button.pack(fill='x',pady=3)
        self.full=ttk.Button(side,text='展开整卷查看',command=self.open_whole)
        self.full.pack(fill='x',pady=3)
        self.preview=tk.Canvas(body,bg=theme.CANVAS_BG,highlightthickness=0,takefocus=True)
        self.preview.pack(side='left',fill='both',expand=True)
        self.preview.bind('<Configure>',lambda _:self.draw_crop())
        self.preview.bind('<Button-1>',self.click_crop)
        import sys
        bindings=[('1','correct'),('2','incorrect'),('3','blank'),('4','partial'),('<space>','skip'),('<Return>','position'),('<Control-z>','undo')]
        if sys.platform=='darwin':bindings.append(('<Command-z>','undo'))
        for key,action in bindings:
            self.bind(key,lambda _,a=action:self.dispatch(a))
        self.bind('<Escape>',lambda _:self.close())
        self.protocol('WM_DELETE_WINDOW',self.close)
        self.grab_set();self.lift()
        self.render()

    def dispatch(self,action):
        if action=='undo':
            undone=self.pane.undo(show=False)
            if undone:self.queue.revisit(*undone);self.render()
        elif self.queue.current:
            if action=='skip':
                self.queue.advance();self.render()
            elif self.current_crop is not None:
                def save(run,row,choice):
                    if choice=='position':
                        return self.pane.confirm_card_position(run,row)
                    return self.pane.review_card(run,row,choice)
                if self.queue.apply(action,save):self.render()
        return 'break'

    def load_crop(self,run,row,question):
        return read_crop(self.app.project,self.images,run,row,question)

    def click_crop(self,e):
        if not self.queue.current or not self.crop_rect:return
        left,top,size_w,size_h,factor,x,y,iw,ih=self.crop_rect
        if not (left<=e.x<=left+size_w and top<=e.y<=top+size_h):return
        px=(x+(e.x-left)/factor)/iw
        py=(y+(e.y-top)/factor)/ih
        run,row=self.queue.current
        if self.pane.place_card_position(run,row,px,py):
            if not review_issue(row):self.queue.advance()
            self.render()

    def draw_crop(self):
        can=self.preview
        can.delete('all')
        self.crop_rect=None
        w,h=can.winfo_width(),can.winfo_height()
        if self.current_crop is None:
            message=('已核对完当前结果，等待后续试卷…' if getattr(self.app,'grading_task',False) else '当前批次的疑点已全部核对') if not self.queue.current else '此题未保存可靠的局部位置，请展开整卷查看'
            can.create_text(w/2,h/2,text=message,font=('',13),fill=theme.TEXT)
            return
        crop,target,(x,y,iw,ih),row=self.current_crop
        factor=min(max(1,w-24)/crop.width,max(1,h-24)/crop.height,4)
        size=(max(1,round(crop.width*factor)),max(1,round(crop.height*factor)))
        enlarged=crop.resize(size,Image.Resampling.BICUBIC)
        draw=ImageDraw.Draw(enlarged)
        def outline(box,color):
            bx,by,bu,bv=box
            draw.rectangle(((bx*iw-x)*factor,(by*ih-y)*factor,
                            (bu*iw-x)*factor,(bv*ih-y)*factor),outline=color,width=2)
        if valid_box(target):outline(target,theme.ACCENT_HOVER)
        if not row.get('position_pending') and valid_box(row.get('mark_box')):
            outline(row['mark_box'],theme.INK_PENDING if row.get('geometry_review') else theme.ACCENT)
        self.photo=ImageTk.PhotoImage(enlarged)
        can.create_image(w/2,h/2,image=self.photo)
        self.crop_rect=(w/2-size[0]/2,h/2-size[1]/2,size[0],size[1],factor,x,y,iw,ih)

    def sync_results(self):
        active=self.queue.current
        self.queue.extend(batch_issues(self.app.project,self.source_run,getattr(self.app,'grading_pending',())))
        if active is None:self.render()
        else:self.counter.set(f'疑点快刷 · 剩余 {self.queue.remaining} 题')

    def render(self):
        item=self.queue.current
        self.counter.set(f'疑点快刷 · 剩余 {self.queue.remaining} 题')
        self.current_crop=None
        text=''
        has_position=False
        if item:
            run,row=item
            sub=self.app.project['submissions'][run['submission']]
            q=self.questions.get(row['id'],{})
            name=sub.get('name') or f"{run['submission']+1:03d}"
            student=sub.get('student_name')
            self.identity.set(f'{name}'+(f' · {student}' if student and student not in name else '')+
                              f" · 第 {row['page']} 面 · {row['label']} 题")
            self.answer.set(q.get('answer') or '未填写')
            originals=self.originals.get(id(run))
            if originals is None:
                originals={r['id']:r for r in run.get('original_results',())}
                self.originals[id(run)]=originals
            text=_reading_text(run,row,originals.get(row['id']))
            reasons=[row.get('reason'),row.get('note'),row.get('mapping_note') or row.get('geometry_note')]
            for value in dict.fromkeys(v for v in reasons if v):text+='\n\n'+value
            if row.get('final_source_conflict'):
                text+='\n\n请点图中保留答案的位置。仅判分会保留位置疑点。'
            elif row.get('position_pending'):
                text+=('\n\n判分已出：按 Enter 直接按题框默认落点通过，或点图中新答案位置一步完成。'
                       if row.get('verdict') in DECIDED else '\n\n按 1/2/3/4 可直接判分并自动落点；也可先点图中保留答案位置再判分。')
            elif row.get('geometry_review'):
                text+='\n\n按 Enter 或 1/2/3/4 可一步确认；点图中任意位置可直接改落点。'
            try:self.current_crop=self.load_crop(run,row,q)
            except (IndexError,KeyError,OSError,ValueError):pass
            fallback=(not row.get('final_source_conflict') and
                      (valid_box(q.get('write_box')) or valid_box(q.get('number_bbox'))))
            can_auto_place=row.get('verdict') in DECIDED and (self.pane._can_confirm_position(row) or fallback)
            has_position=bool(self.current_crop) and (row.get('geometry_review') or row.get('position_pending')) and can_auto_place
            if has_position:
                verdict_name={'correct':'正确 ✓','incorrect':'错误 '+wrong_symbol(self.app.mark_options),'partial':'半对 ✓/'}.get(row.get('verdict'),'原判分')
                pos_label=(f'自动落点并确认「{verdict_name}」 (Enter)' if row.get('position_pending')
                           else f'确认「{verdict_name}」与当前位置 (Enter)')
                self.position.configure(text=pos_label,style='Primary.TButton')
            else:
                self.position.configure(text='保留原判分并确认位置 (Enter)',style='TButton')
        else:
            self.identity.set('等待后续试卷' if getattr(self.app,'grading_task',False) else '已全部核对');self.answer.set('—')
            self.app.status.set('已核对完当前结果，等待后续试卷…' if getattr(self.app,'grading_task',False) else '当前可用结果已核对，请到第 5 步检查批次状态。')
            self.position.configure(text='保留原判分并确认位置 (Enter)',style='TButton')
        self.notes.configure(state='normal');self.notes.delete('1.0','end')
        self.notes.insert('1.0',text);self.notes.configure(state='disabled')
        for i,button in enumerate(self.decision_buttons):
            button.configure(state='normal' if item and (i==len(self.decision_buttons)-1 or self.current_crop) else 'disabled')
        self.position.configure(state='normal' if has_position else 'disabled')
        self.undo_button.configure(state='normal' if self.pane.history else 'disabled')
        self.full.configure(state='normal' if item else 'disabled')
        self.draw_crop();self.preview.focus_set()

    def open_whole(self):
        if self.queue.current:
            run,row=self.queue.current
            self.close(focus=False);self.pane.focus_issue(run,row)

    def close(self,*,focus=True):
        self.pane.fast_window=None
        self.grab_release();self.destroy()
        if focus:
            row=self.pane.selected
            if row:self.pane.select(row)
            else:self.pane.draw(marks=())
            self.pane.can.focus_set()
        self.app.update_print_status()
