"""Append to a physical batch without rebuilding the template or earlier results."""
from pathlib import Path
import copy,time
from core.batching import pair_pages,corner_marks,latest_runs
from core.layout import review_issue
from core.marks import valid_box,score

def late_work(project,bid,indices):
    done=latest_runs(project,bid)
    return [(i,None,None) for i,s in enumerate(project['submissions'])
            if i in indices and s.get('batch_id')==bid and s.get('late_submission')
            and not s.get('teacher_scored') and not s.get('excluded') and i not in done]

def make_papers(project,batch,pages,manual):
    n=len(project['blank'])
    if batch.get('booklet'):
        from core.long_work import split_books
        papers=split_books([('补交',pages)],batch['booklet_mapping'],n,batch['name'])[1]
    elif n not in (1,2) or not pages or len(pages)%n:
        raise ValueError('补交卷页数与模板不符。双面请按正、背交替导入并保留空白背面。')
    else:papers=pair_pages(pages[::n],pages[1::2] if n==2 else None)
    count=sum(s.get('batch_id')==batch['id'] for s in project['submissions'])
    for j,s in enumerate(papers,1):
        s.update(batch_id=batch['id'],late_submission=True,teacher_scored=manual,paper_confirmed=True,
                 name=f"{batch['name']} / {count+j:03} · 补交"+('（已批）' if manual else ''))
    return papers

def append_papers(project,batch,papers,runs,checkpoint=None):
    before=len(project['submissions']);nr=len(project['runs'])
    count=batch.get('count')
    project['submissions'].extend(papers)
    batch['count']=sum(s.get('batch_id')==batch['id'] for s in project['submissions'])
    try:
        for i,r in enumerate(runs,before):
            r.update(submission=i,revision=project['revision'])
            corner_marks(project,r)
            project['runs'].append(r)
        if checkpoint:checkpoint()
    except Exception:
        del project['submissions'][before:]
        del project['runs'][nr:]
        if count is None:batch.pop('count',None)
        else:batch['count']=count
        raise
    return list(range(before,before+len(papers)))


def append(app,batch,papers,runs):
    return append_papers(app.project,batch,papers,runs,app.checkpoint)

def teacher_run(qs,prepared,values):
    from core.pipeline import PIPELINE_VERSION
    rows=[]
    for q,v in zip(qs,values,strict=True):
        if v not in ('correct','incorrect','partial','blank'):raise ValueError('请完成每小题的录分。')
        b=q.get('write_box')
        if not valid_box(b):raise ValueError('缺少题框，请先核对答案。')
        row=dict(id=q['id'],page=q['page'],label=q.get('label') or q['id'],transcription='',
                 verdict='incorrect' if v=='blank' else v,is_blank=v=='blank',teacher_verdict=True,
                 reviewed=True,uncertain=False,position_pending=False,geometry_review=False,
                 mark_box=b[:],reason='教师原卷批改，手动录分')
        row['score_ratio']=score(row)
        rows.append(row)
    return dict(results=rows,original_results=copy.deepcopy(rows),coordinate_space='template',
                pipeline_version=PIPELINE_VERSION,grading_mode='教师已批',model='教师录分',provider='本地',
                time=time.strftime('%Y-%m-%d %H:%M:%S'),registrations={str(k):v[1] for k,v in prepared.items()},
                review_pages={str(k):v[0] for k,v in prepared.items()})

def record_dialog(app,papers,prepared,done):
    import tkinter as tk
    from tkinter import ttk,messagebox
    from PIL import ImageTk
    from core.image_store import image_pil
    qs=app.project['questions']
    win=tk.Toplevel(app.root);win.title('补交 · 核对老师已批的原卷');win.transient(app.root)
    win.geometry(f'{min(960,win.winfo_screenwidth()-48)}x{min(680,win.winfo_screenheight()-104)}');win.grab_set()
    state=ttk.Label(win);state.pack(pady=6)
    bottom=ttk.Frame(win);bottom.pack(side='bottom',fill='x',pady=8)
    scroll=ttk.Scrollbar(win);scroll.pack(side='right',fill='y')
    can=tk.Canvas(win,yscrollcommand=scroll.set);can.pack(fill='both',expand=True)
    scroll.configure(command=can.yview)
    body=ttk.Frame(can);can.create_window(0,0,window=body,anchor='nw')
    body.bind('<Configure>',lambda e:can.configure(scrollregion=can.bbox('all')))
    from core.platform_utils import scroll_canvas
    win.bind('<MouseWheel>',lambda e:scroll_canvas(can,e))
    values=[[tk.StringVar(win) for q in qs] for p in papers]
    index=0
    def draw():
        for w in body.winfo_children():w.destroy()
        state.configure(text=f'{papers[index]["name"]}   ·   {index+1}/{len(papers)}   请按纸面红笔录分，未填写的题不会自动判对')
        images={k:image_pil(v[0]) for k,v in prepared[index].items()}
        for j,q in enumerate(qs):
            im=images[q['page']];w,h=im.size;x,y,u,v=q['write_box']
            part=im.crop((max(0,int((x-.056)*w)),max(0,int((y-.014)*h)),min(w,int((u+.055)*w)),min(h,int((v+.014)*h))))
            part.thumbnail((410,78))
            ttk.Label(body,text=q.get('label') or q['id'],width=16).grid(row=j,column=0)
            pic=ttk.Label(body);pic.image=ImageTk.PhotoImage(part);pic.configure(image=pic.image)
            pic.grid(row=j,column=1,padx=5,pady=3)
            for k,(text,v) in enumerate([('正确','correct'),('错误','incorrect'),('半对','partial'),('未答','blank')]):
                ttk.Radiobutton(body,text=text,value=v,variable=values[index][j]).grid(row=j,column=k+2,padx=5)
        can.yview_moveto(0)
    def advance(step):
        nonlocal index
        if step>0 and not all(v.get() for v in values[index]):
            messagebox.showinfo('未录完','还有题目未选，请核对原卷。',parent=win);return
        if index+step>=len(papers):
            runs=[teacher_run(qs,p,[v.get() for v in vs]) for p,vs in zip(prepared,values)]
            win.destroy();done(runs);return
        index=max(0,index+step);draw()
    def fill():
        if messagebox.askyesno('确认剩余题目','已逐题核对本份余下的题目，全部正确？',parent=win):
            for v in values[index]:
                if not v.get():v.set('correct')
    ttk.Button(bottom,text='本份剩余题均正确',command=fill).pack(side='left')
    ttk.Button(bottom,text='上一份',command=lambda:advance(-1)).pack(side='left')
    ttk.Button(bottom,text='下一份 / 最后一份保存',command=lambda:advance(1)).pack(side='right')
    draw()

def launch(app):
    from core import dialog_ui
    import tkinter as tk
    from tkinter import ttk,messagebox,filedialog
    from core.engine import load_pages
    from core.scan_alignment import prepare_submission
    from core.duplex_order import check_stack_order
    if app.locked():return
    batch=app.highlighted_batch()
    if not batch:return messagebox.showinfo('补交','请选中原批次的一份卷子。')
    project=app.project
    qs=project['questions']
    if not qs or not all(q.get('confirmed') and valid_box(q.get('write_box')) for q in qs):
        return messagebox.showinfo('补交','请先核对原作业的答案和题框。')
    duplex=len(project['blank'])==2 and not batch.get('booklet')
    room=next((c for c in app.class_register.list() if c['id']==batch.get('classroom',{}).get('id')),None)
    win=tk.Toplevel(app.root);win.transient(app.root);win.title('同批次补交');win.grab_set()
    body=dialog_ui.form(win,18)
    ttk.Label(body,text=batch['name']+' · '+(room['name'] if room else '未关联班级'),style='Title.TLabel').pack()
    ttk.Label(body,text='只放补交学生卷，不放教师卷。'+(f"按原批次顺序，每 {len(batch['booklet_mapping'])} 页一份。扫描用单面。" if batch.get('booklet') else '双面按正、背交替，每两面一份。' if duplex else '单面每页一份。')).pack(pady=8)
    manual=tk.BooleanVar(win,False)
    for val,t in [(False,'未批改 · 只批新增作业'),(True,'老师已批 · 看原卷录分，不调用判分模型，不参加批注套印')]:
        ttk.Radiobutton(body,text=t,value=val,variable=manual).pack(anchor='w')
    pair=tk.BooleanVar(win,bool(room and app.settings().get('roster_auto',True)))
    if room:ttk.Checkbutton(body,text='沿用班级卷头识别设置，自动配对补交卷',variable=pair).pack(anchor='w',pady=6)
    def start(scan):
        paths=[] if scan else filedialog.askopenfilenames(parent=win,filetypes=[('PDF 或图片','*.pdf *.png *.jpg *.jpeg')])
        if not scan and not paths:return
        marked=manual.get();match=pair.get();settings=app.device_settings();paper=app.paper_size()
        win.destroy()
        progress=lambda msg:app.events.put(('progress',msg))
        def job():
            if batch.get('booklet') and not scan and any(f.lower().endswith('.pdf') for f in paths):
                if not all(f.lower().endswith('.pdf') for f in paths):raise ValueError('请分别导入 PDF 和图片。')
                groups=[load_pages(f) for f in paths]
                if any(not g or len(g)%len(batch['booklet_mapping']) for g in groups):raise ValueError('补交 PDF 页数未对齐，不能跨文件拼接。')
                return make_papers(project,batch,[p for g in groups for p in g],marked)
            pages=app.scan_pages(settings,paper,progress,duplex=duplex) if scan else [p for f in paths for p in load_pages(f)]
            if duplex:pages=check_stack_order(pages,progress)
            return make_papers(project,batch,pages,marked)
        def got(papers):
            if not messagebox.askyesno('追加补交卷',f'向 {batch["name"]} 末尾追加 {len(papers)} 份，保留原有编号和批改结果。继续？'):return
            def commit(runs):
                try:ids=append(app,batch,papers,runs)
                except (OSError,ValueError) as e:messagebox.showerror('未保存补交',str(e));return
                app.refresh();app.stree.selection_set(str(ids[0]));app.stree.see(str(ids[0]));app.refresh_batch_class()
                if match and room:app.start_roster_matching(batch,room,online=app.settings().get('roster_online',True),only_ids=ids)
                if not marked:app.run_batch(late_ids=ids)
                else:app.status.set('补交成绩已保存。名单确认后可重新归档本批次。')
            if marked:
                app.worker(lambda:[prepare_submission(project['blank'],s,qs,progress) for s in papers],
                           lambda ready:record_dialog(app,papers,ready,commit))
            else:commit([])
        app.worker(job,got)
    foot=dialog_ui.action_bar(win)
    ttk.Button(foot,text='取消',command=win.destroy).pack(side='left')
    ttk.Button(foot,text='导入 PDF / 图片',style='Primary.TButton',command=lambda:start(False)).pack(side='right')
    ttk.Button(foot,text='扫描补交卷',command=lambda:start(True)).pack(side='right',padx=8)
