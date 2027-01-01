"""Teacher-facing pairing and longitudinal learning views."""
from collections import Counter
from datetime import date
from pathlib import Path
import sqlite3
from core import dialog_ui
import tkinter as tk
from tkinter import filedialog,messagebox,ttk

from core import theme
from core.classrooms import pair_in_order
from core.curriculum import DOMAINS, LEVELS
from core.learning_atoms import atom_mastery, weak_atoms, weighted_mastery
from core.learning_profile import english_profile_rows
from core.targeted_practice import (dictation_items, generate_practice, practice_targets,
                                    write_practice_pdf, write_practice_project, write_profile_html)
from core.learning import (ERROR_TAGS,PAPER_SIZES,assignment_snapshot,trends,
                           write_error_book,write_learning_csv)


def pairing_dialog(app,batch,classroom,*,auto_open=False):
    students=classroom['students']
    if not students:raise ValueError('请先在班级管理导入学生名单。')
    entries=[(i,s) for i,s in enumerate(app.project['submissions']) if s.get('batch_id')==batch['id'] and not s.get('excluded')]
    if not entries:raise ValueError('本批次没有有效原卷。')
    papers=[i for i,_ in entries]
    by_id={s['id']:s for s in students}
    missing=set(batch.get('absent_student_ids',())).intersection(by_id)
    chosen={i:s.get('student_id') for i,s in entries if s.get('student_id') in by_id}
    manual={}
    auto_used=False
    dirty=False
    task=(id(app.project),batch['id'])
    win=tk.Toplevel(app.root);win.title('配对学生名单');win.geometry(f'{min(1140,win.winfo_screenwidth()-36)}x{min(850,win.winfo_screenheight()-96)}');win.transient(app.root)
    body=dialog_ui.form(win,14)
    ttk.Label(body,text=classroom['name']+' · 配对学生名单',style='Title.TLabel').pack(anchor='w')
    ttk.Label(body,text='待确认的卷头排在前面。确认后可归档学情。也可以先标记缺交，再按学号顺序配对。',
              style='Muted.TLabel').pack(anchor='w',pady=6)
    tools=ttk.Frame(body);tools.pack(fill='x')
    labels=[f"{s['number'] or '无学号'} · {s['name']}（名单第 {i} 行）" for i,s in enumerate(students,1)]
    name_by_id={s['id']:label for s,label in zip(students,labels)}
    pick=ttk.Combobox(tools,values=labels,state='readonly',width=29);pick.pack(side='left')
    pick.current(0)
    options=ttk.Frame(body);options.pack(fill='x',pady=(6,0))
    scope=tk.StringVar(value='仅补配未绑定试卷')
    ttk.Combobox(options,textvariable=scope,state='readonly',width=22,
                 values=['仅补配未绑定试卷','重新识别全部未锁定试卷']).pack(side='left')
    online=tk.BooleanVar(value=app.project.get("settings",{}).get("roster_online",True))
    ttk.Checkbutton(options,text='联网识别卷头（取消即离线）',variable=online).pack(side='left',padx=6)
    footer=dialog_ui.action_bar(win)
    detail=ttk.Frame(body,padding=(0,5));detail.pack(side='bottom',fill='x')
    table=app.tree(body,['paper','match','status'],['原纸编号','配对学生','状态'],[230,280,130])
    table.tag_configure('pending',foreground=theme.GOLD_TEXT)
    table.tag_configure('matched',foreground=theme.ACCENT_HOVER)
    table.configure(height=5)
    table.configure(height=4)
    preview=ttk.Label(detail,text='选择待确认试卷即可查看卷头');preview.pack(anchor='w')
    strip=tk.Canvas(detail,height=92,highlightthickness=0)
    scroll=ttk.Scrollbar(detail,orient='vertical',command=strip.yview)
    scroll.pack(side='right',fill='y');strip.pack(fill='x',expand=True)
    strip.configure(yscrollcommand=scroll.set)
    shortcuts=ttk.Frame(strip)
    strip.create_window(0,0,anchor='nw',window=shortcuts)
    shortcuts.bind('<Configure>',lambda _:strip.configure(scrollregion=strip.bbox('all')))
    by_index=dict(entries)
    status=tk.StringVar()
    def refresh():
        selection=table.selection()
        table.delete(*table.get_children())
        def review_first(entry):
            i,sub=entry
            return bool(chosen.get(i) or sub.get('student_match_status')=='skipped' or i in manual)
        for i,sub in sorted(entries,key=review_first):
            state=sub.get('student_match_status')
            verdict=('自动配对' if state=='matched' else '已配对') if chosen.get(i) else (
                     '跳过' if (state=='skipped' or i in manual) else
                     {'unnamed':'未读到有效身份','number_conflict':'学号撞号',
                      'identity_conflict':'姓名与学号冲突'}.get(state,'待确认'))
            table.insert('','end',iid=str(i),values=(sub['name'],name_by_id.get(chosen.get(i),'未配对'),verdict),
                         tags=('matched' if chosen.get(i) else 'pending',))
        if selection:table.selection_set(selection)
        status.set(f'已配对 {sum(bool(chosen.get(i)) for i in papers)} / {len(papers)} 份 · 已标缺交 {len(missing)} 人')
        show_header()
    def auto():
        nonlocal auto_used,dirty
        auto_used=True;dirty=True
        chosen.update(pair_in_order(papers,students,missing,manual));refresh()
    def assign(student=True,student_id=None):
        nonlocal dirty
        selection=table.selection()
        if not selection:return
        i=int(selection[0]);sid=(student_id or students[pick.current()]['id']) if student else None
        if sid in missing:
            messagebox.showinfo('该生已标缺交','请先取消该生的缺交标记。',parent=win);return
        if sid and any(k!=i and v==sid for k,v in chosen.items()):
            messagebox.showinfo('名单有重复配对','请先解除该生现有配对。',parent=win);return
        chosen[i]=manual[i]=sid;dirty=True
        if auto_used:auto()
        else:refresh()
    def toggle_missing():
        nonlocal dirty
        dirty=True
        sid=students[pick.current()]['id']
        if sid in missing:missing.remove(sid)
        else:
            missing.add(sid)
            for i in list(chosen):
                if chosen[i]==sid:chosen.pop(i);manual.pop(i,None)
        if auto_used:auto()
        else:refresh()
        flag.configure(text='取消缺交' if sid in missing else '标记缺交')
    def show_header(event=None):
        for button in shortcuts.winfo_children():button.destroy()
        selection=table.selection()
        preview.configure(image='',text='选择待确认试卷即可查看卷头')
        preview.image=None
        if not selection:return
        i=int(selection[0]);sub=by_index[i]
        header=getattr(app,'roster_headers',{}).get(task,{}).get(i)
        if header is None and 1 in sub['mapping']:
            try:
                from core.scan_alignment import roster_front
                header=roster_front(None,sub,())
            except (OSError,ValueError):
                pass
        if header:
            from PIL import Image, ImageTk
            from core.geometry import decode
            image=Image.fromarray(decode(header))
            width=min(860,max(300,win.winfo_width()-60) if win.winfo_width()>1 else 760,image.width*2)
            height=min(140,round(image.height*width/image.width))
            width=round(image.width*height/image.height)
            if width>0 and height>0:
                preview.image=ImageTk.PhotoImage(image.resize((width,height)))
                preview.configure(image=preview.image,text='')
        available=[s for s in students if s['id'] not in missing and s['id'] not in chosen.values()]
        def quick(sid):
            assign(student_id=sid)
            for k in papers:
                if not chosen.get(k) and k not in manual and by_index[k].get('student_match_status')!='skipped':
                    table.selection_set(str(k));table.see(str(k));break
        preferred=[sid for sid,_ in sub.get('student_candidates',())]
        available.sort(key=lambda s:preferred.index(s['id']) if s['id'] in preferred else len(preferred))
        strip.yview_moveto(0)
        from tkinter import font
        cell=max(156,font.nametofont('TkDefaultFont').measure('姓名学号示例')+78)
        cols=max(1,(strip.winfo_width() if strip.winfo_width()>1 else 730)//cell)
        for j,s in enumerate(available):
            button=ttk.Button(shortcuts,text=f"{s.get('number','')} · {s['name']}",
                              command=lambda sid=s['id']:quick(sid))
            button.configure(width=11)
            button.grid(row=j//cols,column=j%cols,padx=2,pady=1,sticky='ew')
            from core.platform_utils import scroll_canvas
            button.bind('<MouseWheel>',lambda e:scroll_canvas(strip,e))

    strip.bind('<Configure>',lambda e:show_header())
    def complete():
        if not win.winfo_exists():return
        for i,sub in entries:
            if i not in manual and not auto_used:
                if sub.get('student_id') in by_id:chosen[i]=sub['student_id']
                else:chosen.pop(i,None)
        refresh()

    def recognize():
        if dirty:
            messagebox.showinfo('先保存当前配对','请先确认手动配对，再开始自动补配。',parent=win)
            return
        try:
            app.start_roster_matching(batch,classroom,refresh_unlocked=scope.get()=="重新识别全部未锁定试卷",
                                      online=online.get(),parent=win,on_done=complete)
        except (ValueError,OSError,sqlite3.Error) as exc:
            messagebox.showerror('无法开始卷头识别',str(exc),parent=win)

    auto_button=ttk.Button(options,text='自动补配名单',command=recognize,
                           style='Primary.TButton' if auto_open else 'TButton')
    auto_button.pack(side='left',padx=5)
    table.bind('<<TreeviewSelect>>',show_header)
    flag=ttk.Button(tools,text='标记缺交',command=toggle_missing);flag.pack(side='left',padx=4)
    pick.bind('<<ComboboxSelected>>',lambda e:flag.configure(text='取消缺交' if students[pick.current()]['id'] in missing else '标记缺交'))
    ttk.Button(tools,text='改配选中卷',command=assign).pack(side='left',padx=4)
    ttk.Button(tools,text='跳过选中卷',command=lambda:assign(False)).pack(side='left')
    ttk.Button(tools,text='按学号顺序配对',command=auto).pack(side='right')

    ttk.Label(footer,textvariable=status,wraplength=520).pack(side='left',fill='x',expand=True)
    def commit():
        try:app.save_student_pairing(batch,entries,by_id,chosen,missing,confirmed=set(manual))
        except (ValueError,OSError) as exc:messagebox.showerror('无法保存配对',str(exc),parent=win);return
        win.destroy()
    ttk.Button(footer,text='确认配对',style='Primary.TButton',command=commit).pack(side='right',before=footer.pack_slaves()[0])
    refresh()
    if table.get_children():table.selection_set(table.get_children()[0])
    if students[0]['id'] in missing:flag.configure(text='取消缺交')
    win.grab_set()
    if auto_open:auto_button.focus_set()


def archive_dialog(app,batch,classroom):
    from core import learning_source as src
    from core.learning_source_ui import SourceDialog
    from core.project_store import project_id
    import hashlib

    project = app.project
    # 旧项目首次归档会补 project_id。取消时连这个字段也不写入原作业。
    pid = project_id(dict(project))
    original = link = project.get('learning_source')
    bid, cid = batch['id'], classroom['id']

    def current():
        if (app.project is not project or project_id(dict(project)) != pid
                or project.get('learning_source') is not original
                or not any(b is batch for b in project.get('batches', ()))
                or batch['id'] != bid or (batch.get('classroom') or {}).get('id') != cid
                or (hasattr(app, 'selected_batch') and app.selected_batch() != bid)):
            raise ValueError('作业或批次已变化，请关闭后重新归档。')
        return dict(project, project_id=pid, learning_source=link)

    win=tk.Toplevel(app.root);win.title('归档到班级学情库');win.transient(app.root)
    body=dialog_ui.form(win,16)
    ttk.Label(body,text=classroom['name']+' · 归档作业',style='Title.TLabel').grid(row=0,columnspan=2,sticky='w',pady=(0,10))
    name=tk.StringVar(value=Path(app.path).name.removesuffix('.gradedesk.json') if app.path else batch['name'])
    day=tk.StringVar(value=date.today().isoformat())
    previous=app.class_register.learning_records(classroom['id'])
    aid=hashlib.sha256(f"{pid}:{cid}".encode()).hexdigest()
    prior=next((r for r in previous if r['assignment_id']==aid),None)
    if prior:name.set(prior['assignment_name']);day.set(prior['date'])
    for row,label,var in ((1,'作业名称',name),(2,'作业日期（年-月-日）',day)):
        ttk.Label(body,text=label).grid(row=row,column=0,sticky='w',pady=4)
        ttk.Entry(body,textvariable=var,width=34).grid(row=row,column=1,sticky='ew',padx=8)
    def accept(value):
        nonlocal link
        link = value
        status.set('原题已核对，确认归档时保存到本作业。')
        confirm.state(['!disabled'])

    def edit():
        try:
            SourceDialog(win, app, current, accept, cid)
        except (ValueError, OSError, sqlite3.Error) as exc:
            messagebox.showerror('无法核对原题', str(exc), parent=win)

    def save():
        nonlocal original
        try:
            assignment,rows,counts=assignment_snapshot(current(),batch,classroom,name.get(),day.get())
            tip=f"将归档 {len(rows)} 条已审核题目。{counts['unbound']} 份未配对，{counts['pending']} 题待审核。重复归档会更新该批次。"
            if not rows and not messagebox.askyesno('没有可归档题目',tip+'继续会清除此批已归档记录。继续？',parent=win):return
            current()
            had_id = 'project_id' in project
            old_id = project.get('project_id')
            project['project_id'] = pid
            if link is not original:
                project['learning_source'] = link
            try:
                app.checkpoint()
            except Exception:
                if had_id:
                    project['project_id'] = old_id
                else:
                    project.pop('project_id', None)
                if original is None:
                    project.pop('learning_source', None)
                else:
                    project['learning_source'] = original
                raise
            original = link
            app.class_register.archive_batch(assignment,batch['id'],rows)
            app.status.set(tip)
        except (ValueError,OSError,sqlite3.Error) as exc:messagebox.showerror('无法归档',str(exc),parent=win);return
        messagebox.showinfo('归档完成',tip,parent=win);win.destroy()
    foot=dialog_ui.action_bar(win)
    ttk.Button(foot,text='取消',command=win.destroy).pack(side='left')
    confirm=ttk.Button(foot,text='确认归档',style='Primary.TButton',command=save)
    confirm.pack(side='right')
    if src.is_card(project) or link:
        status = tk.StringVar(win, '原题已确认，可直接归档。')
        try:
            src.confirmed_rows(current())
        except (ValueError, OSError) as exc:
            status.set(str(exc) if link else '请先核对完整试题。没有对应试题时可补传 PDF 或图片。')
            confirm.state(['disabled'])
        ttk.Label(body,textvariable=status,wraplength=350).grid(row=3,columnspan=2,sticky='w',pady=6)
        ttk.Button(body,text='核对原题与能力',command=edit).grid(row=4,columnspan=2,sticky='w')
    win.grab_set()


class LearningWindow(tk.Toplevel):
    def __init__(self,app):
        super().__init__(app.root);self.app=app;self.title('班级与个人学情');self.geometry('1040x680')
        body=dialog_ui.form(self,14)
        ttk.Label(body,text='学情与错题',style='Title.TLabel').pack(anchor='w')
        filters=ttk.Frame(body);filters.pack(fill='x',pady=8)
        self.classes=app.class_register.list(include_archived=True)
        self.class_box=ttk.Combobox(filters,values=[c['name'] for c in self.classes],state='readonly',width=19)
        self.class_box.pack(side='left')
        self.student_box=ttk.Combobox(filters,state='readonly',width=24);self.student_box.pack(side='left',padx=7)
        ttk.Button(filters,text='刷新记录',command=self.select_class).pack(side='left')
        paper=ttk.Combobox(filters,values=list(PAPER_SIZES),state='readonly',width=5);paper.current(0);paper.pack(side='right')
        self.paper=paper
        ttk.Button(filters,text='导出个人错题 PDF',command=self.pdf).pack(side='right',padx=5)
        ttk.Button(filters,text='导出统计 CSV',command=self.csv).pack(side='right')
        self.summary=tk.StringVar()
        ttk.Label(body,textvariable=self.summary,wraplength=940).pack(anchor='w',pady=(0,5))
        tabs=ttk.Notebook(body);tabs.pack(fill='both',expand=True)
        profile=ttk.Frame(tabs,padding=8);tabs.add(profile,text='英语课标与回炉练习')
        actions=ttk.Frame(profile);actions.pack(fill='x',pady=(0,6))
        ttk.Button(actions,text='导出个人档案',command=self.export_profile).pack(side='left')
        ttk.Button(actions,text='导出错词默写单 PDF',command=self.dictation).pack(side='left',padx=6)
        ttk.Button(actions,text='生成变式巩固卷',command=self.targeted,style='Primary.TButton').pack(side='left')
        ttk.Button(actions,text='班级热力图',command=self.show_heatmap).pack(side='right')
        self.make_skill_cards(profile)
        self.profile_tip=tk.StringVar()
        ttk.Label(profile,textvariable=self.profile_tip,wraplength=960,style='Muted.TLabel').pack(anchor='w',pady=3)
        self.profile=app.tree(profile,['group','skill','measure','detail'],
                              ['分类','能力 / 考点','掌握度 / 错误数','判定 / 最近错答'],[145,205,165,410])
        self.profile.tag_configure('weak',background=theme.GOLD_BG,foreground=theme.GOLD_TEXT)
        self.profile.bind('<Double-1>',self.show_profile_detail)
        self.profile.bind('<Return>',self.show_profile_detail)
        self.atom_rows=[];self.masteries=[];self.profile_details={}
        tab1=ttk.Frame(tabs,padding=8);tabs.add(tab1,text='历次作业趋势')
        self.series=app.tree(tab1,['date','assignment','tag','errors','reviewed','rate','change'],
                            ['日期','作业','错因','错误题次','已审核','错因率','相对首份降幅'],[100,165,175,85,80,80,115])
        tab2=ttk.Frame(tabs,padding=8);tabs.add(tab2,text='错题与错因编辑')
        label=ttk.Frame(tab2);label.pack(fill='x')
        self.tag=ttk.Combobox(label,values=ERROR_TAGS,state='readonly',width=24);self.tag.pack(side='left')
        ttk.Button(label,text='更新选中错题标签',command=self.update_tag).pack(side='left',padx=5)
        ttk.Label(label,text='双击错题查看完整内容',style='Muted.TLabel').pack(side='right')
        self.errors=app.tree(tab2,['student','assignment','question','kind','answer','tag'],
                            ['学生','作业','题号','题型','原错答','错因'],[105,170,62,125,200,170])
        self.errors.bind('<Double-1>',self.show_error)
        self.class_box.bind('<<ComboboxSelected>>',self.select_class)
        self.student_box.bind('<<ComboboxSelected>>',self.refresh)
        self.students=[];self.rows=[];self.wrong=[]
        if self.classes:
            preferred=app.local_preferences.working_class_id()
            self.class_box.current(next((i for i,c in enumerate(self.classes)
                                         if not c['archived'] and c['id']==preferred),0))
        self.select_class()

    def select_class(self,event=None):
        i=self.class_box.current()
        cid=self.classes[i]['id'] if i>=0 else None
        previous_index=self.student_box.current()
        sid=self.students[previous_index-1][0] if event is None and previous_index>0 else None
        self.classes=self.app.class_register.list(include_archived=True)
        self.class_box.configure(values=[c['name'] for c in self.classes])
        index=next((i for i,c in enumerate(self.classes) if c['id']==cid),0)
        classroom=self.classes[index] if self.classes else None
        if classroom:self.class_box.current(index)
        else:self.class_box.set('')
        rows=self.app.class_register.learning_records(classroom['id']) if classroom else []
        names={r['student_id']:r['student_name'] for r in rows}
        if classroom:names.update((s['id'],s['name']) for s in classroom['students'])
        self.students=sorted(names.items(),key=lambda item:(item[1],item[0]))
        labels=['全班']+[f'{name}（{i}）' for i,(_,name) in enumerate(self.students,1)]
        self.student_box.configure(values=labels)
        self.student_box.current(next((i for i,(key,_) in enumerate(self.students,1) if key==sid),0))
        self.refresh()

    def refresh(self,event=None):
        c=self.class_box.current();s=self.student_box.current()
        self.rows=self.app.class_register.learning_records(self.classes[c]['id'],self.students[s-1][0] if s>0 else None) if c>=0 else []
        self.series.delete(*self.series.get_children())
        for day,name,tag,n,total,rate,change in trends(self.rows):
            self.series.insert('','end',values=(day,name,tag,n,total,f'{rate:.1%}','—' if change is None else f'{change:.1%}'))
        self.wrong=[r for r in self.rows if r['reviewed'] and r['verdict']=='incorrect']
        tags=Counter(r['error_tag'] for r in self.wrong);kinds=Counter(r['question_type'] for r in self.wrong)
        parts=[f'{tag} {n}' for tag,n in tags.most_common() if tag]
        partial=sum(r['reviewed'] and r['verdict']=='partial' for r in self.rows)
        if partial:parts.append(f'半对 {partial} 题')
        text=' · '.join(parts) or '暂无错题或半对题'
        self.summary.set(text+'\n题型  '+(' · '.join(f'{k} {n}' for k,n in kinds.most_common()) or '暂无错题')+
                         '\n错因率按已审核题次计算，相对首份降幅在首份错因率为零时留空。')
        self.populate_profile(c,s)
        self.errors.delete(*self.errors.get_children())
        for i,r in enumerate(self.wrong):
            self.errors.insert('','end',iid=str(i),values=(r['student_name'],r['assignment_name'],r['ordinal'],
                 r['question_type'],'未作答' if r['is_blank'] else r['transcription'],r['error_tag']))

    def selected_error(self):
        selected=self.errors.selection()
        return self.wrong[int(selected[0])] if selected else None

    def show_error(self,event=None):
        r=self.selected_error()
        if r:messagebox.showinfo('第 '+str(r['ordinal'])+' 题',f"{r['prompt']}\n\n标准答案  {r['expected']}\n原错答  {r['transcription']}\n错因  {r['error_tag']}",parent=self)

    def update_tag(self):
        r=self.selected_error()
        if not r:return
        try:self.app.class_register.set_error_tag(r,self.tag.get());self.refresh()
        except (ValueError,sqlite3.Error) as exc:messagebox.showerror('无法修改错因',str(exc),parent=self)

    def csv(self):
        if not self.rows:messagebox.showinfo('暂无数据','请先归档已审核的作业。',parent=self);return
        path=filedialog.asksaveasfilename(parent=self,defaultextension='.csv',initialfile='纵向错因统计.csv')
        if path:
            scope=self.class_box.get()+' / '+(self.students[self.student_box.current()-1][1]
                                                if self.student_box.current()>0 else '全班')
            try:write_learning_csv(path,self.rows,scope)
            except OSError as exc:messagebox.showerror('导出失败',str(exc),parent=self)

    def pdf(self):
        i=self.student_box.current()
        if i<=0:messagebox.showinfo('请先选择学生','个人错题集按一位学生导出。',parent=self);return
        if not self.wrong:messagebox.showinfo('暂无错题','该生没有已归档的错题。',parent=self);return
        path=filedialog.asksaveasfilename(parent=self,defaultextension='.pdf',initialfile='个人错题集.pdf')
        if path:
            try:write_error_book(path,self.rows,self.students[i-1][1],PAPER_SIZES[self.paper.get()])
            except (ValueError,RuntimeError,OSError) as exc:messagebox.showerror('导出失败',str(exc),parent=self)


    def make_skill_cards(self,parent):
        strip=ttk.Frame(parent);strip.pack(fill='x',pady=(1,8))
        self.skill_cards={}
        widgets=theme.custom_widgets(self)
        for i,name in enumerate(DOMAINS):
            strip.columnconfigure(i,weight=1,uniform='skills')
            card=theme.rounded_card(strip,widgets)
            card.grid(row=0,column=i,sticky='nsew',padx=(0,4 if i<5 else 0))
            contents=ttk.Frame(card,style='Top.TFrame',padding=(6,5));contents.pack(fill='both',expand=True,padx=2,pady=2)
            ttk.Label(contents,text=name,style='CardTitle.TLabel').pack(anchor='w')
            rate=ttk.Label(contents,text='暂无数据',style='Mode.TLabel');rate.pack(anchor='w',pady=(2,4))
            bar=ttk.Progressbar(contents,maximum=100,length=48);bar.pack(fill='x')
            status=ttk.Label(contents,style='Mode.TLabel');status.pack(anchor='w',pady=(2,0))
            self.skill_cards[name]=(bar,rate,status)

    def show_heatmap(self):
        index=self.class_box.current()
        if index<0:return
        rows=english_profile_rows(self.app.class_register.atom_records(self.classes[index]['id']))
        if not rows:
            messagebox.showinfo('班级热力图','暂无英语课标作答记录。各学科个人学情请在新版工作台查看。',parent=self);return
        groups={}
        for row in rows:groups.setdefault(row['student_id'],[]).append(row)
        win=tk.Toplevel(self);win.title(self.classes[index]['name']+' · 班级能力热力图')
        win.transient(self);win.geometry('890x555')
        ttk.Label(win,text='羽青：已掌握   浅金：需要巩固   浅灰：暂无数据',style='Muted.TLabel',padding=10).pack(anchor='w')
        frame=ttk.Frame(win);frame.pack(fill='both',expand=True,padx=10,pady=(0,10))
        canvas=tk.Canvas(frame,bg=theme.PANEL,highlightthickness=0)
        ybar=ttk.Scrollbar(frame,command=canvas.yview);ybar.pack(side='right',fill='y')
        xbar=ttk.Scrollbar(frame,orient='horizontal',command=canvas.xview);xbar.pack(side='bottom',fill='x')
        canvas.pack(fill='both',expand=True)
        canvas.configure(yscrollcommand=ybar.set,xscrollcommand=xbar.set)
        dpi=self.winfo_fpixels('1i')
        column,height=[theme.dpi_pixels(p,dpi) for p in (110,33)]
        for i,name in enumerate(('学生',*DOMAINS)):
            canvas.create_text(i*column+column/2,height/2,text=name,fill=theme.TEXT,font=(theme.FAMILY,10,'bold'))
        for j,(sid,name) in enumerate(self.students,1):
            metrics=weighted_mastery(groups.get(sid,()),'skill_domain')
            y=j*height
            canvas.create_text(column/2,y+height/2,text=name,fill=theme.TEXT)
            for i,domain in enumerate(DOMAINS,1):
                data=metrics.get(domain)
                fg=theme.MUTED if not data else theme.ACCENT_HOVER if data['status']=='已掌握' else theme.GOLD_TEXT
                bg=theme.BG if not data else theme.ACCENT_LIGHT if data['status']=='已掌握' else theme.GOLD_BG
                canvas.create_rectangle(column*i+2,y+2,column*(i+1)-2,y+height-2,outline='',fill=bg)
                canvas.create_text(column*i+column/2,y+height/2,text=f"{data['rate']:.0%}" if data else '—',fill=fg)
        canvas.configure(scrollregion=(0,0,7*column,(len(self.students)+1)*height))
        from core.platform_utils import scroll_canvas
        canvas.bind('<MouseWheel>',lambda e:scroll_canvas(canvas,e))

    def populate_profile(self, class_index, student_index):
        sid=self.students[student_index-1][0] if student_index>0 else None
        self.atom_rows=english_profile_rows(
            self.app.class_register.atom_records(self.classes[class_index]['id'],sid)) if class_index>=0 else []
        self.masteries=atom_mastery(self.atom_rows)
        self.profile.delete(*self.profile.get_children());self.profile_details={}
        self.profile_tip.set('近期作业权重更高。连续两次作业同一考点全对，即标记已攻克。' if self.atom_rows
                             else '暂无英语课标作答记录。各学科个人学情请在新版工作台查看。')
        def add(group,name,measure,detail,students=(),key=None):
            iid=self.profile.insert('','end',values=(group,name,measure,detail),tags=('weak',) if group=='核心薄弱项' else ())
            if students or key:
                self.profile_details[iid]=(group,name,set(students),key)
        def metric(group,name,stats):
            if name not in stats:
                add(group,name,'—','暂无作答数据');return
            d=stats[name]
            add(group,name,f"{d['rate']:.1%} · {d['count']}题",d['status'],d['students'])
        domains=weighted_mastery(self.atom_rows,'skill_domain')
        for name,(bar,rate,status) in self.skill_cards.items():
            metric_data=domains.get(name)
            bar.configure(value=100*metric_data['rate'] if metric_data else 0)
            rate.configure(text=f"{metric_data['rate']:.1%} · {metric_data['count']} 题" if metric_data else '暂无数据')
            status.configure(text=metric_data['status'] if metric_data else '',
                             style='SkillWeak.TLabel' if metric_data and metric_data['status']=='核心薄弱项' else 'Mode.TLabel')
        if sid is not None:
            levels=weighted_mastery(self.atom_rows,'cognitive_level')
            for name in LEVELS:metric('认知层次',name,levels)
        skills=weighted_mastery(self.atom_rows,'sub_skill')
        core=sorted((name for name,d in skills.items() if d['status']=='核心薄弱项'),
                    key=lambda name:(skills[name]['rate'],-skills[name]['errors'],name))
        for name in core[:3 if sid else 12]:metric('核心薄弱项',name,skills)
        if sid is not None:
            for group,rows in (
                ('未攻克错词',[r for r in self.masteries if r['mastery_status']=='weak' and r['atom_type']=='word_spelling']),
                ('未攻克知识点',[r for r in self.masteries if r['mastery_status']=='weak' and r['atom_type']!='word_spelling']),
                ('近期已攻克',sorted((r for r in self.masteries if r['mastery_status']=='mastered'),
                                key=lambda r:r['last_date'],reverse=True)[:20])):
                for r in rows:
                    add(group,r['atom_label'],f"累计错 {r['error_count']} 题",
                        f"{r['last_error_date']} · {r['actual'] or '未作答'} · {r['error_subtype']}",(sid,),r['atom_key'])
        else:
            for group,kinds,limit in (('高频错词',{'word_spelling'},20),('高频语法与知识点',{'grammar_point','reading_clue','phrase_pragmatics'},20)):
                for r in weak_atoms(self.masteries,kinds,unresolved_only=False)[:limit]:
                    add(group,r['atom_label'],f"{len(r['students'])} 人 / {r['error_count']} 题",
                        ' · '.join(f'{e} {n}' for e,n in r['error_counts'].most_common(4)),r['students'],r['atom_key'])
            for error,count in Counter(r['error_subtype'] for r in self.atom_rows if r['is_correct']<1 and r['error_subtype']).most_common():
                add('错因分布',error,f'{count} 次','按考点记录')

    def show_profile_detail(self,event=None):
        if not self.profile.selection():return
        item=self.profile_details.get(self.profile.selection()[0])
        if not item:return
        _,name,students,key=item
        roster=dict(self.students)
        if key:
            relevant=[r for r in self.atom_rows if r['student_id'] in students and r['atom_key']==key and r['is_correct']<1]
            body='\n'.join(f"{roster.get(r['student_id'],r['student_name'])} · {r['date']}  {r['actual'] or '未作答'}  {r['error_subtype']}"
                            for r in relevant)
        else:body='、'.join(roster.get(s,'姓名未录入') for s in sorted(students))
        self.app.show_text(name,body or '暂无错答')

    def export_profile(self):
        i=self.student_box.current()
        if i<=0 or not self.atom_rows:
            messagebox.showinfo('个人学情档案','请选择已有课标归档的学生。',parent=self);return
        path=filedialog.asksaveasfilename(parent=self,defaultextension='.html',initialfile='个人英语学情档案.html')
        if path:
            try:write_profile_html(path,self.students[i-1][1],self.atom_rows,self.masteries)
            except (OSError,ValueError) as exc:messagebox.showerror('导出失败',str(exc),parent=self)

    def dictation(self):
        if not dictation_items(self.masteries,20):
            messagebox.showinfo('暂无回炉错词','当前范围内没有未攻克的拼写词。',parent=self);return
        win=tk.Toplevel(self);win.title('错词回炉默写单');win.transient(self)
        body=dialog_ui.form(win,14)
        ttk.Label(body,text='最多选取多少个错词？').pack(anchor='w')
        limit=ttk.Combobox(body,state='readonly',values=['15','20'],width=7);limit.current(0);limit.pack(anchor='w',pady=5)
        bar=dialog_ui.action_bar(win)
        ttk.Button(bar,text='取消',command=win.destroy).pack(side='left')
        ttk.Button(bar,text='查看并导出',style='Primary.TButton',command=lambda:self._show_dictation(win,int(limit.get()))).pack(side='right')
        win.grab_set()

    def _show_dictation(self,win,limit):
        win.destroy()
        self.practice_exports(dictation_items(self.masteries,limit),'错词回炉默写单')

    def targeted(self):
        if self.app.locked():return
        targets=practice_targets(self.masteries)
        if not targets:
            messagebox.showinfo('暂无变式考点','当前范围内没有未攻克的语法或语篇线索。',parent=self);return
        win=tk.Toplevel(self);win.title('靶向变式练习');win.transient(self)
        body=dialog_ui.form(win,14)
        text='、'.join(t['atom_label'] for t in targets)
        ttk.Label(body,text='考点：'+text,wraplength=425).pack(anchor='w')
        ttk.Label(body,text='仅向模型发送考点和错因频次。').pack(anchor='w',pady=4)
        count=ttk.Combobox(body,state='readonly',values=list(range(5,11)),width=7);count.current(0);count.pack(anchor='w')
        def start():
            try:
                config=self.app.config()
                from core.dual_review import validate_connection
                validate_connection(config,'变式练习模型')
            except (ValueError,OSError) as exc:
                messagebox.showerror('连接未就绪',str(exc),parent=win);return
            n=int(count.get());win.destroy()
            self.app.worker(lambda:generate_practice(config,targets,n,self.app.record),
                            lambda items:self.practice_exports(items,'靶向变式练习') if self.winfo_exists() else None)
            self.app.task_phase='正在生成靶向变式练习'
        bar=dialog_ui.action_bar(win)
        ttk.Button(bar,text='取消',command=win.destroy).pack(side='left')
        ttk.Button(bar,text='开始生成',style='Primary.TButton',command=start).pack(side='right')
        win.grab_set()

    def practice_exports(self,items,title):
        win=tk.Toplevel(self);win.title(title);win.transient(self)
        win.geometry(f'{min(775,win.winfo_screenwidth()-60)}x{min(570,win.winfo_screenheight()-90)}')
        toolbar=dialog_ui.action_bar(win)
        frame=ttk.Frame(win,padding=12);frame.pack(fill='both',expand=True)
        draft=tk.Text(frame,wrap='word');scroll=ttk.Scrollbar(frame,command=draft.yview)
        scroll.pack(side='right',fill='y');draft.pack(fill='both',expand=True);draft.configure(yscrollcommand=scroll.set)
        text='\n\n'.join(f"{i}. {r['prompt']}\n参考：{r['answer']}\n{r['explanation']}" for i,r in enumerate(items,1))
        draft.insert('1.0',text);draft.configure(state='disabled')
        paper=PAPER_SIZES[self.paper.get()]
        def export(kind):
            suffix={'student':'.pdf','teacher':'.pdf','draft':'.txt','project':'.gradedesk.json'}[kind]
            path=filedialog.asksaveasfilename(parent=win,defaultextension=suffix,initialfile=title+suffix)
            if not path:return
            try:
                if kind=='draft':Path(path).write_text(text,encoding='utf-8')
                elif kind=='project':
                    if Path(path).exists():raise ValueError('请选择新文件名，避免覆盖已有的作业项目。')
                    write_practice_project(path,items,paper,title)
                else:write_practice_pdf(path,items,paper,title,include_answers=kind=='teacher')
            except (OSError,ValueError,RuntimeError) as exc:messagebox.showerror('导出失败',str(exc),parent=win);return
            messagebox.showinfo('已导出','已保存到 '+path,parent=win)
        for label,kind in (('学生练习 PDF','student'),('附答案 PDF','teacher'),
                           ('答案与解析文本','draft'),('保存为回测项目','project')):
            ttk.Button(toolbar,text=label,command=lambda k=kind:export(k)).pack(side='left',padx=(0,5))
        ttk.Button(toolbar,text='关闭',command=win.destroy).pack(side='right')
