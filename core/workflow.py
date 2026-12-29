"""Desktop workflow: one-sheet batches, manual duplex, review and print manifests."""
import base64, copy, csv, hashlib, io, json, os, shutil, sqlite3, sys, tempfile, threading, time, uuid
from pathlib import Path
from core import dialog_ui
from core import paper_scores
import tkinter as tk
from tkinter import ttk,filedialog,messagebox,simpledialog
from PIL import Image
from core.engine import load_pages
from core.marks import DECIDED, score, mark_options, valid_box
from core.geometry import decode,encode,paper_ok
from core.batching import (append_scan_pages,edit_pairing_page,latest_runs,offset_for,
                           pair_pages,pairing_columns,print_plan)
from core.print_reframe import print_frames, sheet_projection
from core.template_ui import TemplateEditor
from core.devices import scan,print_pdf
from core.platform_utils import is_macos, open_path, open_print_settings
from core.print_output import (write_face_pdf,default_print_dir,write_print_probe,
                               build_print_signature,remember_print_pdf,print_artifact,
                               print_position_confirmed,remember_print_position)
from core.print_calibration import inset,output_calibration,saved_calibration
from core.spending import SpendingStop,request_stopped
from core.layout import seed_layout,approve_clear,calibration_valid,output_issue,review_issue
from core.grading_ui import action_menu, maintenance_menu
from core import theme
from core.app_state import new_assignment_path, working_class_index
from core.project_store import clear_draft,has_content,project_id,write_project,clear_review_edits_if_matches,write_review_checkpoint


def classic_output_rows(rows, project, options, paper, run):
    """旧界面仅展开自动涂卡的绘制副本。普通题和手调框仍由原绘图器处理。"""
    from core.marks import output_rows
    from core.omr_marks import automatic
    cards={q['id']:q for q in project.get('questions',()) if q.get('omr_boxes')}
    if not cards:return rows
    result=[]
    for row in rows:
        if '_display_box' not in row and automatic(row,cards.get(row['id'])):
            result.extend(output_rows([row], project, options, paper, run=run))
        else:
            result.append(row)
    return result


def _classic_plan(project, bid, plan, options, paper):
    runs=latest_runs(project,bid)
    return [dict(item,marks=options,rows=classic_output_rows(
        item['rows'],project,options,paper,runs[item['submission']])) for item in plan]


class Workflow:
    def settings(self):return self.project.setdefault('settings',{'paper':[195,270],'printer_offset':[0,0],'batch_offsets':{}})
    def device_settings(self,settings=None):
        project_settings=self.settings() if settings is None else settings
        local=getattr(self,'local_preferences',None)
        return {**project_settings,**(local.devices if local else {})}

    def paper_size(self):return list(map(float,self.paper.get().split(',')))
    def sync_settings(self,*args,redraw=True):
        try:
            values={'paper':self.paper_size(),'printer_offset':[float(self.dx.get()),float(self.dy.get())]}
        except ValueError:return
        if hasattr(self,'grading_mode'):values['grading_mode']=self.grading_mode.get()
        settings=self.settings()
        if redraw and (shell:=getattr(self,'shell',None)) and any(settings.get(k)!=v for k,v in values.items()):
            shell.set_dirty(True)
        settings.update(values)
        if redraw and hasattr(self,'reviewpane'):self.reviewpane.draw()
    def restore_settings(self):
        s=copy.deepcopy(self.settings());self.paper.set(','.join(str(x) for x in s.get('paper',[195,270])))
        # Trace callbacks may update settings, so preserve both values before assignment.
        xy=list(s.get('printer_offset',[0,0]));self.dx.set(str(xy[0]));self.dy.set(str(xy[1]))
        if hasattr(self,'front_reverse'):
            self.front_reverse.set(bool(s.get('print_reverse',{}).get('1')))
            self.back_reverse.set(bool(s.get('print_reverse',{}).get('2')))
        if hasattr(self,'grading_mode'):self.grading_mode.set(s.get('grading_mode') if s.get('grading_mode') in ('fast','precise') else 'fast')
    def checkpoint(self):
        shell=getattr(self,'shell',None)
        if shell:shell.set_dirty(True)
        self.sync_settings(redraw=False)
        if self.path or (hasattr(self,'autosave_path') and has_content(self.project)):
            project_id(self.project)
            auto_path=None
            if not self.path and getattr(self,'workspace_folder',None) and 'workspace_class_id' in self.project:
                auto_path=new_assignment_path(self.workspace_folder,self.project)
            target=self.path or auto_path or self.autosave_path
            expected=getattr(self,'_review_file_baseline',None) if self.path else None
            sidecar=getattr(self,'_review_sidecar_baseline',None) if self.path else None
            saved=write_project(target,self.project,expected_base=expected,expected_sidecar=sidecar)
            clear_review_edits_if_matches(target,sidecar)
            self._review_sidecar_baseline=None
            if auto_path:
                self.path=auto_path
                if shell:shell.remember(auto_path)
                self.status.set('本次作业已自动保存。')
            if self.path:self._review_file_baseline=saved
            if self.path and hasattr(self,'autosave_path'):
                clear_draft(self.autosave_path,self.project)
            if shell:
                shell.set_dirty(False);shell.refresh_navigation()

    def checkpoint_review(self,run,rows):
        shell=getattr(self,'shell',None)
        if shell:shell.set_dirty(True)
        if not self.path:
            self.checkpoint()
            return
        self._review_file_baseline,self._review_sidecar_baseline=write_review_checkpoint(
            self.path,self.project,run,rows,expected_base=getattr(self,'_review_file_baseline',None),
            expected_sidecar=getattr(self,'_review_sidecar_baseline',None))
        if shell:shell.refresh_navigation()

    def privacy_settings(self):
        if self.locked():return
        settings=self.settings()
        win=tk.Toplevel(self.root);win.title('可选卷面遮罩');win.transient(self.root)
        body=dialog_ui.form(win,16)
        enabled=tk.BooleanVar(win,value=settings.get('privacy_mask_enabled',False))
        ttk.Checkbutton(body,text='启用四边遮罩（默认关闭）',variable=enabled).pack(anchor='w')
        ttk.Label(body,text='仅用于特殊纸张。题目作答区和已找到的笔迹仍会保留。',wraplength=430).pack(anchor='w',pady=8)
        row=ttk.Frame(body);row.pack(fill='x')
        variables=[]
        for label,value in zip(('上','下','左','右'),settings.get('privacy_bands',[0,0,0,0])):
            var=tk.StringVar(win,value=str(value));variables.append(var)
            ttk.Label(row,text=label+' %').pack(side='left',padx=(0,4))
            ttk.Spinbox(row,from_=0,to=40,textvariable=var,width=4).pack(side='left',padx=(0,8))
        def save():
            try:
                values=[int(v.get()) for v in variables]
                if len(values)!=4 or any(not 0<=v<=40 for v in values):raise ValueError()
            except ValueError:
                messagebox.showerror('检查遮罩','每个方向请输入 0 到 40 的整数。',parent=win);return
            settings.update(privacy_mask_enabled=enabled.get(),privacy_bands=values)
            self.checkpoint();win.destroy()
        foot=dialog_ui.action_bar(win)
        ttk.Button(foot,text='取消',command=win.destroy).pack(side='left')
        ttk.Button(foot,text='保存',style='Primary.TButton',command=save).pack(side='right')
    def template_editor(self):
        if self.locked():return
        if not self.project['questions'] and self.project.get('blank') and self.project.get('card_mode'):
            from core.card_layout import detect_card_questions
            self.project['questions']=detect_card_questions(self.project['blank'],use_ocr=True,read_teacher_fills=self.teacher_answers.get())
            self.invalidate();self.refresh()
        if not self.project['questions'] and not self.project.get('blank'):
            messagebox.showinfo('先导入试题','请先在第 1 步导入空白卡或试题页面');return
        TemplateEditor(self)
    def prompt_layout(self):
        project=self.project
        project['teacher_layout_approval']='pending'
        def show():
            if project is not self.project or not project.get('questions') or project.get('teacher_layout_approval')!='pending':return
            if self.scan_busy or self.busy or self.root.grab_current():
                self.root.after(350,show)
                return
            self.template_editor()
        self.root.after_idle(show)

    def device_setup(self,owner=None):
        parent=owner or self.root
        w=tk.Toplevel(parent);w.title('扫描设备设置');w.minsize(730,330);s=self.device_settings()
        if owner:
            owner.grab_release();w.transient(owner);w.grab_set()
        def close():
            w.destroy()
            if owner and owner.winfo_exists():owner.grab_set();owner.lift()
        w.protocol('WM_DELETE_WINDOW',close)
        exe=tk.StringVar(value=s.get('scanner_exe',r'C:\Program Files\NAPS2\NAPS2.Console.exe'));profile=tk.StringVar(value=s.get('scanner_profile','GradeDesk'))
        from core.hanvon_stack import HANVON_PROFILE
        from core.hanvon_webscan import PROFILE,DRIVER_UI,probe
        form=dialog_ui.form(w)
        ttk.Label(form,text='汉王 WebScan 使用免窗口扫描，纸羽自动增强并保留原图。直连需 NAPS2。选择彩色 300 DPI，关闭跳过空白页。',wraplength=690).pack(pady=12)
        ttk.Entry(form,textvariable=exe,width=90).pack();ttk.Button(form,text='选择 NAPS2.Console.exe',command=lambda:exe.set(filedialog.askopenfilename(parent=w,filetypes=[('程序','*.exe')]) or exe.get())).pack()
        if profile.get()==DRIVER_UI:profile.set(PROFILE)
        ttk.Label(form,text='扫描设备或已有的 NAPS2 配置名称').pack();ttk.Combobox(form,textvariable=profile,values=[HANVON_PROFILE,PROFILE,'GradeDesk'],width=45).pack()
        def check_service(repair=False):
            from core.hanvon_webscan import repair_listener
            if repair and not messagebox.askokcancel('修复汉王连接','请确认已停止进纸，且其他程序没有在使用扫描仪。将重启没有活动连接的汉王后台，不会进纸。',parent=w):return
            import queue
            result=queue.Queue()
            def check():
                try:result.put('已连接服务，驱动列表包含 '+(repair_listener if repair else probe)()+'。尚未试扫。')
                except Exception as exc:result.put(str(exc))
            def poll():
                if result.empty():w.after(100,poll);return
                check_button.configure(state='normal');repair_button.configure(state='normal')
                messagebox.showinfo('汉王 WebScan',result.get(),parent=w)
            check_button.configure(state='disabled');repair_button.configure(state='disabled')
            threading.Thread(target=check,daemon=True).start()
            poll()
        check_button=ttk.Button(form,text='检测汉王 WebScan（不进纸）',command=check_service)
        repair_button=ttk.Button(form,text='修复汉王连接（不进纸）',command=lambda:check_service(True))
        def show_probe(*_):
            if profile.get() in (PROFILE,DRIVER_UI):
                if not check_button.winfo_manager():check_button.pack(pady=6)
                if not repair_button.winfo_manager():repair_button.pack(pady=4)
            else:check_button.pack_forget();repair_button.pack_forget()
        def save():
            executable,config=exe.get().strip(),profile.get().strip()
            if config in (PROFILE,DRIVER_UI):
                from core.hanvon_stack import DEFAULT_CONSOLE
                executable=executable or DEFAULT_CONSOLE
            elif not Path(executable).is_file() or not config:
                messagebox.showerror('扫描设备配置','请选择有效的 NAPS2.Console.exe，并填写扫描配置名称。',parent=w)
                return
            try:self.local_preferences.save_devices(dict(scanner_exe=executable,scanner_profile=config,hanvon_quality='software' if config in (PROFILE,DRIVER_UI) else s.get('hanvon_quality','driver')))
            except OSError as exc:messagebox.showerror('无法保存到本机',str(exc),parent=w);return
            self.status.set('已保存本机扫描连接，新项目将沿用。');close()
        foot=dialog_ui.action_bar(w)
        ttk.Button(foot,text='取消',command=close).pack(side='left')
        save_button=ttk.Button(foot,text='保存到本机',style='Primary.TButton',command=save)
        save_button.pack(side='right')
        profile.trace_add('write',show_probe);show_probe()
    def scan_pages(self,settings,paper,progress=None,*,duplex=False):
        """Read directly from the configured NAPS2 device into app memory."""
        progress=progress or (lambda msg:self.events.put(('progress',msg)))
        from core.scan_control import check
        cancel=threading.Event() if vars(self).get('events') is not None else None
        if cancel is not None:self.events.put(('feed_begin',cancel))
        def update(msg):
            check(cancel)
            progress(msg)
        try:
            result=Workflow._capture(settings,paper,update,duplex,cancel)
            check(cancel)
            return result
        finally:
            if cancel is not None:self.events.put(('feed_end',cancel))

    @staticmethod
    def _capture(settings,paper,progress,duplex,cancel):
        with tempfile.TemporaryDirectory(prefix='gradedesk_scan_',ignore_cleanup_errors=True) as directory:
            from core.hanvon_stack import HANVON_PROFILE,scan_stack
            from core.hanvon_webscan import PROFILE,DRIVER_UI,capture_webscan
            progress('扫描通道 · '+settings.get('scanner_profile',''))
            if settings.get('scanner_profile') in (PROFILE,DRIVER_UI):
                return capture_webscan(settings, directory, paper, duplex, progress, cancel)
            profile=settings.get('scanner_profile','')
            if profile==HANVON_PROFILE or profile.startswith(('twain:','wia:')):
                return scan_stack(settings['scanner_exe'],directory,paper,duplex,progress,profile,settings.get('_notify_pages'),cancel=cancel)
            out=Path(directory)/'scan.pdf'
            progress('扫描仪正在工作，等待驱动返回')
            if duplex:
                scan(settings['scanner_exe'],settings['scanner_profile'],out,paper,duplex=True,cancel=cancel)
            else:
                scan(settings.get('scanner_exe',''),settings.get('scanner_profile',''),out,paper,**({'cancel':cancel} if cancel is not None else {}))
            progress('扫描完成，正在读取页面')
            return load_pages(str(out))

    def acquire(self,callback,from_scan=False,*,batch_scan=False,paired_pdf=False,duplex_scan=False):
        if (self.locked(batch_scan=True) if batch_scan else self.locked()):return
        progress=lambda msg:self.events.put(('scan_progress' if batch_scan else 'progress',msg))
        if from_scan:
            s=self.device_settings();paper=self.paper_size()
            def job():
                if duplex_scan:
                    from core.duplex_order import check_stack_order
                    return check_stack_order(self.scan_pages(s,paper,progress,duplex=True),progress)
                return self.scan_pages(s,paper,progress)
        else:
            owner=self.batch_scan_window if batch_scan else self.root
            if paired_pdf:
                path=filedialog.askopenfilename(parent=owner,title='选择学生卷 PDF（正1、背1、正2、背2…）',filetypes=[('双面 PDF','*.pdf')])
                paths=[path] if path else []
            else:
                paths=filedialog.askopenfilenames(parent=owner,filetypes=[('PDF与图片','*.pdf *.png *.jpg *.jpeg')])
            if not paths or (batch_scan and not owner.winfo_exists()):return
            def job():
                pages=[]
                for i,path in enumerate(paths,1):
                    progress(f'导入文件 {i}/{len(paths)}');pages.extend(load_pages(path))
                return pages
        (self.scan_worker if batch_scan else self.worker)(job,callback)
    def scan_template(self):
        if self.project['blank']:
            messagebox.showinfo('模板已存在','需要重建时请先保存并新建项目。');return
        paper=self.paper_size()
        def done(pages):
            if not pages:raise ValueError('没有扫描到试题')
            from core.reference_pair import mark_blank_reference
            for page in pages:mark_blank_reference(page,paper);page['template_scan_source']='device'
            self.project['blank']=pages;self.teacher_answers.set(False)
            if self.project.get('card_mode') and hasattr(self,'_auto_seed_card_questions'):
                self._auto_seed_card_questions()
            self.invalidate();self.refresh();self.checkpoint()
        self.acquire(done,True)
    def append_template_back(self):
        if len(self.project['blank'])!=1 or self.project['questions']:
            messagebox.showinfo('操作顺序','先扫描一张模板正面，在生成答案之前追加背面。');return
        paper=self.paper_size()
        def done(pages):
            if len(pages)!=1:raise ValueError('模板背面必须恰好一页')
            from core.reference_pair import mark_blank_reference
            mark_blank_reference(pages[0],paper)
            pages[0]['template_scan_source']='device'
            self.project['blank'].extend(pages)
            if self.project.get('card_mode') and hasattr(self,'_auto_seed_card_questions'):
                self._auto_seed_card_questions()
            self.invalidate();self.refresh();self.checkpoint()
        self.acquire(done,True)
    def resolve_teacher_size(self):
        from core.scan_size import scan_problem
        from core.equipment import paper_label
        if self.locked():return
        issue=scan_problem(self.project['blank'],teacher=True)
        if not issue:return
        if self.project['blank'][0].get('answer_mode'):
            messagebox.showinfo('核对试题尺寸','学生卷已保留。请先按实际纸型修改尺寸，若扫描残缺请重新导入清晰试题。')
            self.paper_settings()
            return
        if self.project.get('questions') or self.project.get('runs'):
            messagebox.showinfo('教师卷',issue+'当前项目已有题目，请先另存副本后检查。')
            return
        action=messagebox.askyesnocancel('教师卷尺寸需要核对',
            f'当前纸型 {paper_label(self.paper_size())}。教师卷{issue}\n学生卷已保留，不用重新进纸。\n\n'
            '是：修改本次纸型，重新检查已有扫描。\n否：只补扫教师卷。\n取消：稍后在第 1 步处理。',parent=self.root)
        if action is True:self.paper_settings()
        elif action is False:self.rescan_sheet(teacher=True)

    def rescan_sheet(self,teacher=False):
        from core.scan_size import replace_scan,scan_problem
        from core.duplex_order import check_stack_order
        if self.locked():return
        project=self.project
        if teacher:
            if project.get('questions') or project.get('runs') or not project.get('blank'):return
            count=len(project['blank']);label='教师答案卷'
        else:
            sel=self.stree.selection()
            if len(sel)!=1:
                messagebox.showinfo('补扫','请只选中一份未完成批改的学生卷。');return
            index=int(sel[0]);sub=project['submissions'][index]
            if sub.get('excluded') or index in latest_runs(project,sub.get('batch_id')):
                messagebox.showinfo('补扫','仅可替换未批改或批改失败的纸张，已完成的结果不会被覆盖。');return
            count=len(sub['pages']);label=sub['name']
        if count not in (1,2):
            messagebox.showinfo('补扫','仅支持单张纸的单面或双面补扫。');return
        duplex=count==2
        split=False
        if not teacher and any(p.get('suspect_feed') for p in sub['pages']) and not project['runs'] and not sub.get('student_id'):
            choice=messagebox.askyesnocancel('疑似粘纸',f'「{label}」是否实际包含两张纸？\n是 · 放入分开的两张原纸，按原顺序补扫为两份\n否 · 只补扫一张\n取消 · 暂不处理',parent=self.root)
            if choice is None:return
            split=choice
        if not split and not messagebox.askokcancel('只补扫这张纸',
            f'请只放入「{label}」这一张原纸，正面方向与原来相同。\n'
            +('本次将一次扫描正反两面。' if duplex else '本次只扫描正面。')
            +'纸张编号、名单绑定及其他卷不变。',parent=self.root):return
        settings=self.device_settings();paper=self.paper_size()
        def job():
            pages=self.scan_pages(settings,paper,duplex=duplex)
            if len(pages)!=count*(2 if split else 1):raise ValueError('补扫张数不符。原扫描未变。')
            if issue:=scan_problem(pages,teacher=teacher):raise ValueError(issue+'原扫描未变。')
            if not teacher and duplex and len(project['blank'])==2:
                pages=check_stack_order(project['blank']+pages,lambda _:None)[2:]
            if not teacher and len(project['blank'])==count and not scan_problem(project['blank'],teacher=True):
                from core.scan_alignment import prepare_submission
                try:
                    for start in range(0,len(pages),count):
                        prepare_submission(project['blank'],dict(pages=pages[start:start+count],mapping=list(range(1,count+1))),
                                       project.get('questions',[]),lambda msg:self.events.put(('progress','补扫核对 · '+msg)))
                except ValueError as exc:
                    raise ValueError(f'补扫卷未通过题面检查，原扫描未变。{exc}') from exc
            return pages
        def done(pages):
            if self.project is not project or self.paper_size()!=paper:raise ValueError('项目或纸型已变化，请重新补扫。')
            if teacher:
                project['blank']=pages
                self.teacher_answers.set(True)
                project['teacher_answer_source']=True
                self.invalidate()
            else:
                from core.scan_size import split_rescan
                (split_rescan if split else replace_scan)(project,index,pages)
            self.refresh();self.checkpoint()
            if teacher:self.analyze()
            else:
                self.stree.selection_set(str(index));self.stree.see(str(index))
                if split:
                    self.status.set(label+' 已拆分为两份，请核对名单与纸张顺序。');return
                self.status.set(label+' 已补扫。点击「试批选中一份」只批这张纸。')
        self.worker(job,done)

    def student_tab(self):
        from core.grading_ui import mode_cards
        f=ttk.Frame(self.tabs,padding=(22,18));self.tabs.add(f,text='3 扫卷批改')
        head=ttk.Frame(f);head.pack(fill='x')
        ttk.Label(head,text='扫卷批改',style='Title.TLabel').pack(side='left')
        ttk.Button(head,text='批改连接',command=self.grading_connection_settings).pack(side='right')
        ttk.Label(f,text='扫描或导入学生卷，选中一张纸，即可批改它所在的整批（答题卡涂卡选择题自动在本地完成，不消耗大模型额度）。',style='Muted.TLabel').pack(anchor='w',pady=(4,0))
        mode_cards(f,self)
        bar=ttk.Frame(f);bar.pack(fill='x',pady=(0,10))
        ttk.Button(bar,text='新建 / 导入批次',command=self.batch_wizard).pack(side='left')
        self.start_current=ttk.Button(bar,text='开始批改',style='Primary.TButton',command=self.run_batch)
        self.start_current.pack(side='left',padx=6)
        ttk.Button(bar,text='试批选中一份',command=lambda:self.run_batch(True)).pack(side='left',padx=(0,6))
        self.regrade_current=ttk.Button(bar,text='全部重批',command=self.confirm_full_regrade)
        ttk.Button(bar,text='停止后续作业',command=lambda:setattr(self,'cancel_batch',True)).pack(side='left')
        ttk.Label(bar,text='班级（可选）').pack(side='left',padx=(14,4))
        self.batch_class_box=ttk.Combobox(bar,state='disabled',width=15)
        self.batch_class_box.pack(side='left')
        self.batch_class_box.bind('<<ComboboxSelected>>',self.change_batch_class)
        more=ttk.Menubutton(bar,text='批次工具');menu=tk.Menu(more,tearoff=False);more.configure(menu=menu);more.pack(side='right')
        ttk.Button(bar,text='只补扫选中一张',command=self.rescan_sheet).pack(side='right',padx=(0,6))
        from core.long_work import import_books
        menu.add_command(label='全部重批当前选中批次…',command=self.confirm_full_regrade)
        menu.add_separator()
        menu.add_command(label='多页作业：导入 PDF / 图片',command=lambda:import_books(self))
        menu.add_command(label='多页作业：连续扫描',command=lambda:import_books(self,scan=True))
        from core.stage_models import dialog as stage_dialog
        from core.review_journal import summary as journal_summary
        menu.add_command(label='初批、复批与审核模型…',command=lambda:stage_dialog(self))
        menu.add_command(label='本机复核统计…',command=lambda:journal_summary(self))
        menu.add_separator()
        for label,fn in [('检查扫描位置',self.preview_scan_alignment),
                         ('导出选中原卷 · 去底灰打印 PDF',self.export_clean_scans),
                         ('移除选中练习',lambda:self.exclude_students(True)),('恢复选中练习',lambda:self.exclude_students(False))]:
            menu.add_command(label=label,command=fn)
        roster=ttk.Frame(f);roster.pack(fill='x',pady=(0,7))
        self.batch_pairing_text=tk.StringVar(value='选中卷子后可查看名单配对情况。')
        ttk.Label(roster,textvariable=self.batch_pairing_text,style='Muted.TLabel').pack(side='left')
        self.batch_pairing_button=ttk.Button(roster,text='核对名单',command=self.open_pairing)
        self.batch_pairing_button.pack(side='left',padx=8)
        from core.late_work import launch
        ttk.Button(roster,text='追加补交卷',command=lambda:launch(self)).pack(side='left',padx=4)
        ttk.Button(roster,text='去核对疑点 →',command=lambda:self.tabs.select(3)).pack(side='right')
        self.batch_progress_text=tk.StringVar(value='等待开始批改')
        progress=ttk.Frame(f);progress.pack(fill='x',pady=(0,6))
        ttk.Label(progress,textvariable=self.batch_progress_text).pack(side='left')
        self.batch_progress_bar=ttk.Progressbar(progress,mode='determinate',length=165)
        self.batch_progress_bar.pack(side='left',padx=12)
        ttk.Label(progress,textvariable=self.progress_text,style='Muted.TLabel',anchor='w').pack(side='left',fill='x',expand=True)
        self.batch_pool_text=tk.StringVar(value='')
        ttk.Label(f,textvariable=self.batch_pool_text,style='Muted.TLabel').pack(anchor='w',pady=(0,3))
        split=ttk.Frame(f);split.pack(fill='both',expand=True)
        self.roster_side=ttk.Frame(split,width=245)
        self.roster_side.pack_propagate(False)
        self.roster_list=self.tree(self.roster_side,['no','name','paper'],['学号','姓名','交卷状态'],[52,82,98])
        self.roster_list.tag_configure('missing',foreground='#995B00')
        self.roster_list.bind('<Double-1>',lambda e:self.open_pairing())
        self.stree=self.tree(split,['name','class','pages','map'],['扫描批次 / 纸张','班级','页数','状态 / 页码'],[380,135,65,240])
        self.stree.configure(selectmode='extended');self.stree.bind('<Double-1>',lambda e:self.view_student())
        self.stree.bind('<<TreeviewSelect>>',self.refresh_batch_class)
        ttk.Label(f,text='双击查看原卷。异常纸张可单独补扫，再点「试批选中一份」。',style='Muted.TLabel').pack(anchor='w',pady=(8,0))

    def export_clean_scans(self):
        if self.locked():return
        from core.clean_copy import export
        subs=[self.project['submissions'][i] for i in sorted(map(int,self.stree.selection()))]
        if not subs or any(s.get('excluded') for s in subs):
            messagebox.showinfo('清晰副本','请选中需要补印的有效原卷。');return
        path=filedialog.asksaveasfilename(title='去底灰副本 · 含卷头，请检查浅色笔迹后打印',defaultextension='.pdf',filetypes=[('PDF','*.pdf')])
        if not path:return
        paper=self.paper_size()
        self.worker(lambda:export(subs,paper,path,lambda msg:self.events.put(('progress',msg))),
                    lambda _:messagebox.showinfo('副本已导出','请核对铅笔和浅色笔迹，按实际大小试印。原扫描与批改结果未变。'))

    def highlighted_batch(self):
        ids={self.project['submissions'][int(i)].get('batch_id') for i in self.stree.selection()}
        if len(ids)==1:
            return next((b for b in self.project.get('batches',[]) if b['id'] in ids),None)
        return None

    def refresh_batch_class(self,event=None):
        batch=self.highlighted_batch()
        current=batch.get('classroom') if batch else None
        self.batch_class_options=[None]
        if batch:
            try:
                self.batch_class_options.extend(self.class_register.list())
            except (OSError,sqlite3.Error,ValueError):
                self.status.set('班级名单暂时无法读取，可在班级管理查看详情。')
        labels=['不选班级']+[f"{c['name']}（{len(c['students'])} 人）" for c in self.batch_class_options[1:]]
        index=0
        if current:
            active=next((i for i,c in enumerate(self.batch_class_options[1:],1)
                         if c['id']==current['id'] and c['name']==current['name']),None)
            if active is None:
                index=len(labels)
                labels.append(current['name']+'（原班级记录）')
                self.batch_class_options.append(current)
            else:
                index=active
        self.batch_class_box.configure(values=labels,state='readonly' if batch else 'disabled')
        self.batch_class_box.current(index)
        self.refresh_pairing_status(batch)

    def refresh_pairing_status(self,batch):
        if not hasattr(self,'batch_pairing_text'):return
        if hasattr(self,'start_current'):
            done=bool(batch and latest_runs(self.project,batch['id']))
            self.start_current.configure(text='重批疑点 / 补批未完成' if done else '开始批改')
            self.regrade_current.pack_forget()
            if done:self.regrade_current.pack(side='left',after=self.start_current,padx=(0,6))
        self.batch_pairing_button.configure(state='normal' if batch and batch.get('classroom') else 'disabled')
        if not batch:
            text='选中卷子后可查看名单配对情况。'
        elif not batch.get('classroom'):
            text='未选班级，可以直接批改。'
        else:
            papers=[paper for paper in self.project['submissions']
                    if paper.get('batch_id')==batch['id'] and not paper.get('excluded')]
            matched=sum(bool(paper.get('student_id')) for paper in papers)
            anonymous=sum(paper.get('student_match_status')=='skipped' and not paper.get('student_id') for paper in papers)
            pending=len(papers)-matched-anonymous
            text=f'已配对 {matched}/{len(papers)} 份 · 待确认 {pending} 份'
            if anonymous:text+=f' · 已保留匿名 {anonymous} 份'
            if (id(self.project),batch['id'],batch['classroom']['id'],batch.get('pair_epoch',0)) in getattr(self,'roster_active',()):
                text+=' · 正在识别卷头'
        if hasattr(self,'roster_side'):
            room=next((v for v in getattr(self,'batch_class_options',[]) if v and batch and v['id']==batch.get('classroom',{}).get('id')),None)
            if room and room.get('students'):
                if not self.roster_side.winfo_manager():self.roster_side.pack(side='right',fill='y',before=self.stree.master)
                tree=self.roster_list
                tree.delete(*tree.get_children())
                linked={s.get('student_id'):i for i,s in enumerate((s for s in self.project['submissions'] if s.get('batch_id')==batch['id']),1) if not s.get('excluded') and s.get('student_id')}
                remaining=[s for s in room['students'] if s['id'] not in linked]
                text+=f' · 名单未配 {len(remaining)} 人'
                for s in sorted(room['students'],key=lambda s:s['id'] in linked):
                    no=linked.get(s['id'])
                    state=f'原纸 {no:03}' if no else ('未提交' if matched==len(papers) or s['id'] in batch.get('absent_student_ids',[]) else '待确认')
                    tree.insert('','end',values=(s.get('number',''),s['name'],state),tags=() if no else ('missing',))
            else:self.roster_side.pack_forget()
        self.batch_pairing_text.set(text)

    def change_batch_class(self,event=None):
        batch=self.highlighted_batch()
        index=self.batch_class_box.current()
        if not batch or index<0 or self.locked(batch_scan=True,allow_grading=True):
            self.refresh_batch_class()
            return
        before=batch.get('classroom')
        selected=self.batch_class_options[index]
        if selected and before and all(selected[key]==before[key] for key in ('id','name')):
            return
        from core.roster_matcher import switch_class
        restored,rollback=switch_class(self.project,batch,selected)
        try:
            self.checkpoint()
        except OSError as exc:
            rollback()
            self.refresh_batch_class()
            messagebox.showerror('无法保存批次班级',str(exc))
            return
        for row in self.stree.get_children():
            if self.project['submissions'][int(row)].get('batch_id')==batch['id']:
                self.stree.set(row,'class',self.paper_class_label(self.project['submissions'][int(row)],selected))
        if selected and not before and not restored and self.settings().get('roster_auto',True):
            self.start_roster_matching(batch,selected,online=self.settings().get('roster_online',True))
        if not restored and before:self.status.set('已切换班级。需要识别时点「核对名单」→「自动补配名单」。')
        if restored:self.status.set('已恢复本批次的班级配对。需要补充时点「核对名单」。')
        if self.path and getattr(self,'shell',None):self.shell.remember(self.path)
        self.refresh_pairing_status(batch)

    def paper_class_label(self,sub,classroom):
        if not classroom:return ''
        return ' · '.join(filter(None,(classroom['name'],sub.get('student_name'))))

    def learning_batch(self,from_print):
        batch=next((b for b in self.project.get('batches',[]) if b['id']==self.selected_batch()),None) if from_print else self.highlighted_batch()
        if not batch or not batch.get('classroom'):raise ValueError('请先为这个批次选择班级。')
        cid=batch['classroom']['id']
        classroom=next((c for c in self.class_register.list(include_archived=True) if c['id']==cid),None)
        if not classroom:raise ValueError('本机找不到这个班级的名单。')
        return batch,classroom

    def open_pairing(self,from_print=False,auto_open=False):
        try:
            blocked=self.locked(allow_grading=True) if from_print else self.locked(batch_scan=True,allow_grading=True)
        except TypeError:
            blocked=self.locked() if from_print else self.locked(batch_scan=True)
        if blocked:return
        from core.learning_ui import pairing_dialog
        try:pairing_dialog(self,*self.learning_batch(from_print),auto_open=auto_open)
        except (ValueError,OSError,sqlite3.Error) as exc:messagebox.showinfo('配对学生名单',str(exc))

    def start_roster_matching(self,batch,classroom,*,refresh_unlocked=False,online=True,parent=None,on_done=None,only_ids=None):
        from core.roster_matcher import PAIR_FIELDS,apply_roster_results,pairing_locked,read_headers,roster_entries

        project=self.project
        bid=batch['id']
        active=getattr(self,'roster_active',None)
        if active is None:
            active=self.roster_active=set()
        task=(id(project),bid,classroom['id'],batch.get('pair_epoch',0))
        if task in active:
            if only_ids:
                def defer():
                    if self.project is not project or batch.get('pair_epoch',0)!=task[-1]:return
                    if task in active:self.root.after(500,defer)
                    else:self.start_roster_matching(batch,classroom,online=online,only_ids=only_ids)
                self.root.after(500,defer)
                return True
            if parent:messagebox.showinfo('正在识别名单','请等待当前批次的卷头识别完成。',parent=parent)
            return False
        entries=[(i,s) for i,s in roster_entries(project,bid) if (only_ids is None or i in only_ids) and not pairing_locked(s)
                 and (refresh_unlocked or not s.get('student_id'))]
        if not entries:
            if parent:messagebox.showinfo('自动补配名单','本批次没有符合当前补配方式的试卷。',parent=parent)
            return False
        if not classroom['students']:
            if parent:messagebox.showinfo('自动补配名单','请先导入本班学生名单。',parent=parent)
            return False
        remote=None
        route='本机'
        if online:
            from urllib.parse import urlsplit
            from core.dual_review import validate_connection
            try:
                remote=self.config()
                validate_connection(remote,'卷头识别')
            except (ValueError,OSError,sqlite3.Error):
                remote=None
                route='本机（联网连接不可用）'
            if remote is not None:
                endpoint=urlsplit(remote['url'])
                origin=endpoint.netloc
                consent=self.settings().get('roster_online_hosts',[])
                if origin not in consent:
                    if not messagebox.askyesno('首次联网识别卷头',
                            f'卷头裁图可能包含学生真实姓名和学号。允许发给 {origin} 识别吗？'
                            '\n花名册与批改结果保存在本机。以后对同一服务自动识别；可随时选本机离线。',
                            parent=parent or self.root,default='no'):
                        return False
                    self.settings()['roster_online_hosts']=[*consent,origin]
                route='联网'
        template=self.project['blank'][0] if self.project.get('blank') else None
        questions=copy.deepcopy(project['questions'])
        latest=latest_runs(project,bid)
        def aligned_front(i):
            run=latest.get(i,{})
            if run.get('registrations',{}).get('1',{}).get('print_frame'):
                return None  # A physical preview uses a different coordinate frame.
            return run.get('review_pages',{}).get('1') if run.get('coordinate_space')=='template' else None
        aligned={i:aligned_front(i) for i,_ in entries}
        frozen=[(i,{**sub,'mapping':tuple(sub['mapping']),'pages':tuple(sub['pages'])}) for i,sub in entries]
        active.add(task)
        if hasattr(self,'batch_pairing_text') and self.highlighted_batch() is batch:self.refresh_pairing_status(batch)
        self.status.set(f'正在{route}识别 {len(entries)} 份卷头')
        def finish(data,error,logs):
            active.discard(task)
            if hasattr(self,'batch_pairing_text') and self.highlighted_batch() is batch:self.refresh_pairing_status(batch)
            if self.project is not project or batch not in project.get('batches',()) or batch.get('pair_epoch',0)!=task[-1] or batch.get('classroom',{}).get('id')!=classroom['id']:
                return
            if error:
                self.status.set('卷头识别未完成，可手动配对或重试。')
                if parent and parent.winfo_exists():messagebox.showerror('卷头识别未完成',error,parent=parent)
                return
            latest_class=next((c for c in self.class_register.list(include_archived=True) if c['id']==classroom['id']),None)
            if latest_class is None or latest_class['students']!=classroom['students']:
                self.status.set('识别期间名单已更新，请重新补配。')
                return
            data={i:data[i] for (i,sub),(_,source) in zip(entries,frozen)
                  if i<len(project['submissions']) and project['submissions'][i] is sub
                  and tuple(sub['pages'])==source['pages'] and tuple(sub['mapping'])==source['mapping'] and i in data}
            current=[s for i,s in entries if i in data]
            before=[{k:s[k] for k in PAIR_FIELDS if k in s} for s in current]
            old_absent=list(batch.get("absent_student_ids",[]))
            results=apply_roster_results(project,batch,classroom,{i:item[0] for i,item in data.items()},
                                         refresh_unlocked=refresh_unlocked)
            try:self.checkpoint()
            except OSError:
                batch["absent_student_ids"]=old_absent
                for sub,old in zip(current,before):
                    for key in PAIR_FIELDS:sub.pop(key,None)
                    sub.update(old)
                raise
            headers=getattr(self,'roster_headers',{})
            self.roster_headers=headers
            headers[task[:2]]={i:data[i][1] for i in results}
            while len(headers)>4:headers.pop(next(iter(headers)))
            project['records'].extend(logs)
            self.refresh()
            auto=sum(row['status']=='matched' for row in results.values())
            self.status.set(f'{route}名单识别完成：已自动配对 {auto} 份，待确认 {len(results)-auto} 份。')
            if on_done:on_done()
        selected_ids={i for i,_ in entries}
        reserved={s['student_id'] for i,s in roster_entries(project,bid) if i not in selected_ids and s.get('student_id')}
        def work():
            logs=[]
            try:data=read_headers(frozen,template,questions,aligned,remote=remote,record=logs.append,
                                  students=classroom['students'],reserved=reserved)
            except Exception as exc:self.events.put(('roster_done',finish,None,str(exc),logs))
            else:self.events.put(('roster_done',finish,data,None,logs))
        threading.Thread(target=work,daemon=True).start()
        return True

    def save_student_pairing(self,batch,entries,students,chosen,missing,*,confirmed=None):
        assigned=[chosen[i] for i,sub in entries if chosen.get(i)]
        if (len(assigned)!=len(set(assigned)) or not set(assigned).issubset(students)
                or not set(missing).issubset(students) or set(assigned).intersection(missing)):
            raise ValueError('有重复配对或配到了缺交学生，请核对。')
        from core.roster_matcher import PAIR_FIELDS
        previous=[{k:sub[k] for k in PAIR_FIELDS if k in sub} for i,sub in entries]
        old_missing=batch.get('absent_student_ids')
        for i,sub in entries:
            if sid:=chosen.get(i):
                sub.update(student_id=sid,student_name=students[sid]['name'],
                           student_binding_locked=True,student_match_status='confirmed')
            else:
                sub.pop('student_id',None);sub.pop('student_name',None)
                if confirmed is None or i in confirmed:
                    sub.update(student_binding_locked=True,student_match_status='skipped')
            if sub.get('student_binding_locked'):sub.pop('student_candidates',None)
        batch['absent_student_ids']=sorted(missing)
        try:self.checkpoint()
        except OSError:
            for (_,sub),old in zip(entries,previous):
                for key in PAIR_FIELDS:sub.pop(key,None)
                sub.update(old)
            if old_missing is None:batch.pop('absent_student_ids',None)
            else:batch['absent_student_ids']=old_missing
            raise
        self.refresh()

    def archive_learning(self):
        if self.locked():return
        from core.learning_ui import archive_dialog
        try:archive_dialog(self,*self.learning_batch(True))
        except (ValueError,OSError,sqlite3.Error) as exc:messagebox.showinfo('归档到班级学情库',str(exc))

    def open_learning(self):
        if self.locked():return
        from core.learning_ui import LearningWindow
        current=getattr(self,'learning_window',None)
        if current and current.winfo_exists():
            current.deiconify();current.lift();current.select_class()
        else:
            self.learning_window=LearningWindow(self)

    def preview_scan_alignment(self):
        if self.locked():return
        selection=self.stree.selection()
        if not selection:messagebox.showinfo('选择纸张','先在列表选一份作业。');return
        sub=self.project['submissions'][int(selection[0])]
        from core.scan_alignment import prepare_submission
        templates=self.project['blank']
        questions=self.project['questions']
        self.worker(lambda:prepare_submission(templates,sub,questions,
                    lambda msg:self.events.put(('progress',msg))),
                    lambda result:self.page_picker([page for page,_ in result.values()]))

    def batch_wizard(self):
        current=getattr(self,'batch_scan_window',None)
        if current and current.winfo_exists():
            current.deiconify();current.lift();current.focus_set();return
        if self.locked(batch_scan=True):return
        n=len(self.project['blank'])
        if n>2:
            from core.long_work import import_books
            return import_books(self)
        if not n:messagebox.showinfo('模板页数','请先导入试题模板。');return
        w=tk.Toplevel(self.root);self.batch_scan_window=w
        w.title('GradeDesk · 导入与配对');w.geometry(f'{min(1190,w.winfo_screenwidth()-36)}x{min(840,w.winfo_screenheight()-96)}')
        duplex=n==2
        from core.equipment import can_scan
        scanning=can_scan(self.equipment)
        pending=self.project.setdefault('pending_scan',{'fronts':[],'backs':[],'reverse':scanning})
        pending.setdefault('reverse',True)
        w.scan_context=(self.project,pending,n)
        same=tk.BooleanVar(value=not pending['reverse'])
        name=tk.StringVar(value=pending.get('name','批次'+time.strftime('%m%d_%H%M')))
        body=dialog_ui.form(w,14)
        setup=ttk.Frame(body);setup.pack(fill='x')
        ttk.Entry(setup,textvariable=name,width=30).pack(side='left')
        try:classes=self.class_register.list()
        except (OSError,sqlite3.Error,ValueError):classes=[]
        ttk.Label(setup,text='班级').pack(side='left',padx=(14,4))
        class_pick=ttk.Combobox(setup,state='readonly',width=18,values=['不选班级']+[c['name'] for c in classes])
        preferred=pending.get('class_id',self.project.get('workspace_class_id'))
        if preferred is None:preferred=self.local_preferences.working_class_id()
        class_pick.current(working_class_index(classes,preferred))
        class_pick.pack(side='left')

        def picked_class():
            index=class_pick.current()
            return classes[index-1] if index>0 else None
        auto_roster=tk.BooleanVar(value=self.settings().get('roster_auto',True))
        roster_online=tk.BooleanVar(value=self.settings().get('roster_online',True))
        ttk.Checkbutton(setup,text='导入后自动配对',variable=auto_roster).pack(side='left',padx=(8,0))
        ttk.Checkbutton(setup,text='联网识别卷头',variable=roster_online).pack(side='left',padx=(4,0))
        if duplex:
            ttk.Label(body,text='双面扫描或导入双面 PDF 请按正1、背1、正2、背2…排列，保留空白背面。每两页自动配成一份。',
                      font=(theme.FAMILY,10,'bold'),wraplength=930).pack(anchor='w',pady=(8,2))
            ttk.Label(body,text=('分两次扫描时，扫完正面直接整叠翻面，无需重排。' if scanning else '')+
                      '分开导入时，按背面文件的实际顺序设置下方选项。',wraplength=930).pack(anchor='w',pady=(0,6))
        buttons=ttk.Frame(body);buttons.pack(fill='x')
        table=ttk.Frame(body);table.pack(fill='both',expand=True,pady=(6,4))
        listing=ttk.Treeview(table,columns=['id','f','b'],displaycolumns=['id','f','b'] if duplex else ['id','f'],
                             show='headings',selectmode='browse')
        listing.heading('id',text='纸张编号');listing.heading('f',text='正面');listing.heading('b',text='背面')
        listing.column('id',width=90,stretch=False);listing.column('f',width=345);listing.column('b',width=345)
        scroll=ttk.Scrollbar(table,orient='vertical',command=listing.yview)
        listing.configure(yscrollcommand=scroll.set);scroll.pack(side='right',fill='y')
        listing.pack(side='left',fill='both',expand=True)
        count=tk.StringVar()
        ttk.Label(body,textvariable=count).pack(anchor='w')
        ttk.Label(body,textvariable=self.scan_progress,wraplength=930).pack(anchor='w')
        edit=ttk.Frame(body);edit.pack(fill='x',pady=(5,0))
        faces={'正面':'fronts','背面':'backs'}
        sidevar=tk.StringVar(value='正面')
        ttk.Combobox(edit,textvariable=sidevar,values=list(faces) if duplex else ['正面'],
                     state='readonly',width=6).pack(side='left')

        def columns():
            return pairing_columns(pending['fronts'],pending['backs'] if duplex else [],pending['reverse'])

        def update(selected=None):
            view_start=listing.yview()[0]
            listing.delete(*listing.get_children())
            front,back=columns()
            for i,(f,b) in enumerate(zip(front,back)):
                listing.insert('','end',iid=str(i),values=(f'{i+1:03d}',f['name'] if f is not None else '待扫',
                                                           b['name'] if b is not None else '待扫'))
            listing.yview_moveto(view_start)
            if selected is not None and listing.exists(str(selected)):
                listing.selection_set(str(selected));listing.focus(str(selected));listing.see(str(selected))
            count.set(f'正面 {sum(p is not None for p in front)} 张'+
                      (f' · 背面 {sum(p is not None for p in back)} 张' if duplex else ''))

        def save_draft(selected=None):
            pending['name']=name.get()
            classroom=picked_class()
            pending['class_id']=classroom['id'] if classroom else ''
            self.checkpoint()
            if w.winfo_exists():update(selected)

        def pick_class(_event):
            classroom=picked_class()
            pending['class_id']=classroom['id'] if classroom else ''
            if pending['fronts'] or pending['backs']:save_draft()

        class_pick.bind('<<ComboboxSelected>>',pick_class)

        def close():
            if name.get()!=pending.get('name') and any(p is not None for column in columns() for p in column):
                save_draft()
            w.destroy()
        w.protocol('WM_DELETE_WINDOW',close)
        w.bind('<Escape>',lambda _event:close())

        def add(side,scan_it):
            def done(pages):
                append_scan_pages(pending[side],pages)
                save_draft()
            self.acquire(done,scan_it,batch_scan=True)

        def set_order():
            if self.locked(batch_scan=True):
                same.set(not pending['reverse']);return
            pending['reverse']=not same.get()
            save_draft()

        def add_pair(scan=False):
            from core.batching import append_duplex_pdf
            def done(pages):
                try:append_duplex_pdf(pending,pages)
                except ValueError as exc:
                    messagebox.showwarning('双面配对未完成',str(exc),parent=w if w.winfo_exists() else self.root)
                    return
                same.set(True)
                save_draft()
            self.acquire(done,from_scan=scan,batch_scan=True,paired_pdf=not scan,duplex_scan=scan)

        if duplex:
            if scanning:
                ttk.Button(buttons,text='扫描双面',command=lambda:add_pair(True)).pack(side='left',padx=(0,5))
            ttk.Button(buttons,text='导入双面 PDF',command=add_pair).pack(side='left',padx=(0,5))
        for label,side,sc in [('扫描正面','fronts',True),('导入正面','fronts',False),
                              ('扫描背面','backs',True),('导入背面','backs',False)]:
            if sc and not scanning:continue
            if duplex or side=='fronts':
                ttk.Button(buttons,text=label,command=lambda s=side,c=sc:add(s,c)).pack(side='left',padx=(0,5))
        if duplex:
            ttk.Checkbutton(buttons,text='背面顺序与正面相同',variable=same,command=set_order).pack(side='left',padx=10)
        ttk.Label(edit,text='拖动页面到同列其他行。有页面时互换，空位则移入。').pack(side='right')

        def selected_row():
            sel=listing.selection()
            return int(sel[0]) if sel else None

        def cell(event):
            row=listing.identify_row(event.y)
            label={'#2':'正面','#3':'背面'}.get(listing.identify_column(event.x))
            return (int(row),label) if row and label and listing.identify_region(event.x,event.y)=='cell' else (None,None)

        preview=None
        def view(event=None):
            nonlocal preview
            row,label=cell(event) if event else (selected_row(),sidevar.get())
            if row is None:return
            from core.viewer import PageViewer,scanned_sheets
            sheets=scanned_sheets(pending['fronts'],pending['backs'] if duplex else [],pending['reverse'])
            start=next((i for i,(num,_) in enumerate(sheets) if num==f'{row+1:03d}'),None)
            if start is None:return
            if preview and preview.winfo_exists():preview.close()
            preview=PageViewer(w,[],title='GradeDesk · 扫描原卷',sheets=sheets,start=start,modal=False)
            preview.index=next((i for i,(face,_) in enumerate(sheets[start][1]) if face==label),0)

        def change(action):
            if self.locked(batch_scan=True):return
            row=selected_row()
            label=sidevar.get();side=faces[label]
            column=columns()[side=='backs']
            if row is None or column[row] is None:return
            if action=='remove':
                if not messagebox.askyesno('移除扫描页',f'移除第 {row+1:03d} 张的{label}扫描页？该位置可补扫或拖入新页。',parent=w):return
                edit_pairing_page(pending,side,row)
            elif action=='rotate':
                old=column[row]
                new=dict(encode(decode(old)[::-1,::-1].copy(),old['name']),pdf_mm=old.get('pdf_mm'))
                edit_pairing_page(pending,side,row,replacement=new)
            else:
                target=row+action
                if not 0<=target<len(column):return
                edit_pairing_page(pending,side,row,target=target);row=target
            save_draft(row)

        drag={}
        def start_drag(event):
            drag.clear()
            row,label=cell(event)
            if row is None:return
            sidevar.set(label)
            if not self.scan_busy and columns()[label=='背面'][row] is not None:
                drag.update(row=row,label=label,y=event.y)

        def move_drag(event):
            if not drag or abs(event.y-drag['y'])<5:return
            if event.y<35:listing.yview_scroll(-1,'units')
            if event.y>listing.winfo_height()-25:listing.yview_scroll(1,'units')
            target,label=cell(event)
            if target is not None and label==drag['label']:
                listing.selection_set(str(target))
            return 'break'

        def end_drag(event):
            source=drag.copy();drag.clear()
            if not source:return
            target,label=cell(event)
            if target is None or label!=source['label'] or target==source['row'] or self.scan_busy:return
            edit_pairing_page(pending,faces[label],source['row'],target=target)
            save_draft(target)
            return 'break'

        listing.bind('<ButtonPress-1>',start_drag)
        listing.bind('<B1-Motion>',move_drag)
        listing.bind('<ButtonRelease-1>',end_drag)
        listing.bind('<Double-1>',view)
        for label,fn in [('查看',view),('上移',lambda:change(-1)),('下移',lambda:change(1)),
                         ('旋转 180°',lambda:change('rotate')),('移除此面',lambda:change('remove'))]:
            ttk.Button(edit,text=label,command=fn).pack(side='left',padx=(4,0))
        def commit():
            if self.locked(batch_scan=True):return
            try:
                subs=pair_pages(pending['fronts'],pending['backs'] if duplex else None,pending['reverse'])
                if any(not paper_ok(p,self.paper_size()) for s in subs for p in s['pages']):
                    if not messagebox.askyesno('扫描比例提醒','部分扫描页比例不同；批改前会逐页按印刷内容对齐。缺页、错面或答题区被切掉时将暂缓该份。是否导入？',parent=w):return
                if not messagebox.askyesno('确认物理顺序',f'已逐份核对正反面属于同一张纸，且图像四边对应真实纸边？共{len(subs)}张。',parent=w):return
                classroom=picked_class()
                if classroom:
                    classroom=next((c for c in self.class_register.list() if c['id']==classroom['id']),None)
                    if classroom is None:raise ValueError('所选班级已归档，请重新打开扫描窗口选择班级。')
                bid=uuid.uuid4().hex
                for s in subs:s.update(batch_id=bid,name=name.get()+' / '+s['name'],paper_confirmed=True)
                first=str(len(self.project['submissions']))
                batches=self.project.setdefault('batches',[])
                self.project['submissions'].extend(subs)
                batch={'id':bid,'name':name.get(),'reverse_scan':pending['reverse'],'count':len(subs),'duplex':duplex}
                if classroom:batch['classroom']={k:classroom[k] for k in ('id','name')}
                self.settings().update(roster_auto=auto_roster.get(),roster_online=roster_online.get())
                batches.append(batch)
                self.project.pop('pending_scan',None)
                try:self.checkpoint()
                except OSError:
                    del self.project['submissions'][int(first):]
                    batches.pop();self.project['pending_scan']=pending
                    raise
                w.destroy()
                self.refresh()
                self.stree.selection_set(first);self.stree.see(first);self.refresh_batch_class()
                if classroom and auto_roster.get():self.start_roster_matching(batch,classroom,online=roster_online.get())
            except Exception as e:messagebox.showerror('不能完成配对',str(e),parent=w if w.winfo_exists() else self.root)
        footer=dialog_ui.action_bar(w)
        listing.configure(height=4)
        table.pack_forget();table.pack(fill='both',expand=True,pady=4)
        ttk.Button(footer,text='关闭窗口',command=close).pack(side='left')
        ttk.Button(footer,text='已核对，完成配对',style='Primary.TButton',command=commit).pack(side='right')
        update();w.lift();w.focus_set()
    def show_layout_block(self,issues):
        self.tabs.select(1)
        dialog=tk.Toplevel(self.root)
        dialog.title('请先确认答题框')
        dialog.transient(self.root)
        body=dialog_ui.form(dialog,14)
        ttk.Label(body,text=f'{len(issues)} 道题的书写框需要确认。尚未开始批改。').pack(anchor='w')
        listing=tk.Listbox(body,width=83,height=min(12,len(issues)))
        scroll=ttk.Scrollbar(body,orient='vertical',command=listing.yview)
        listing.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right',fill='y');listing.pack(fill='both',expand=True,pady=8)
        for label,reasons in issues:listing.insert('end',f'{label} · '+'；'.join(reasons))
        def confirm():
            dialog.destroy()
            self.template_editor()
        foot=dialog_ui.action_bar(dialog)
        ttk.Button(foot,text='关闭',command=dialog.destroy).pack(side='left')
        ttk.Button(foot,text='打开整页题框确认',style='Primary.TButton',command=confirm).pack(side='right')
        dialog.bind('<Escape>',lambda _:dialog.destroy())
        dialog.grab_set();dialog.focus_set()

    def confirm_full_regrade(self):
        if self.locked():return
        if not self.highlighted_batch():
            messagebox.showinfo('选择批次','请在列表选择同一批次的试卷。')
            return
        dialog=tk.Toplevel(self.root);dialog.title('全部重批选中批次');dialog.transient(self.root)
        body=dialog_ui.form(dialog,16)
        ttk.Label(body,text='所选批次的有效试卷将用当前模式重新批改，可能计费。').pack(anchor='w')
        preserve=tk.BooleanVar(dialog,value=True)
        ttk.Checkbutton(body,text='保留老师已手动确认的题',variable=preserve).pack(anchor='w',pady=8)
        buttons=dialog_ui.action_bar(dialog)
        ttk.Button(buttons,text='取消',command=dialog.destroy).pack(side='left')
        def proceed():
            keep=preserve.get()
            dialog.destroy()
            self.run_batch(full=True,preserve_teacher=keep)
        ttk.Button(buttons,text='全部重批',style='Primary.TButton',command=proceed).pack(side='right')
        dialog.bind('<Escape>',lambda _:dialog.destroy())
        dialog.grab_set()

    def continue_trial(self,run):
        if self.locked():return
        from core.spot_check import trial_remaining
        indices=trial_remaining(self.project,run)
        if not indices:
            messagebox.showinfo('试批','没有可接续的作业，或答案已变更。请返回第 3 步检查批次。')
            return
        self.tabs.select(2)
        self.stree.selection_set(str(indices[0]))
        self.stree.see(str(indices[0]))
        self.run_batch(missing_only=True)

    def run_batch(self,only_selected=False,*,full=False,preserve_teacher=True,missing_only=False,late_ids=None):
        if self.locked():return
        sel=self.stree.selection()
        if not sel:messagebox.showinfo('选择批次','请在列表选择该批次的任意一张纸');return
        if only_selected and (len(sel)!=1 or self.project['submissions'][int(sel[0])].get('excluded')):
            messagebox.showinfo('试批','请只选一份未移除的作业。');return
        bid=self.project['submissions'][int(sel[0])].get('batch_id')
        if not bid:messagebox.showinfo('旧提交','请通过新批次向导导入，以使用统一模板定位');return
        if not only_selected and any(self.project['submissions'][int(i)].get('batch_id')!=bid for i in sel):
            messagebox.showinfo('请选择同一批次','一次批改一个扫描批次。请选择该批次中的任一张纸。');return
        from core.layout_approval import approved
        if self.project.get('questions') and self.project.get('teacher_layout_approval') and not approved(self.project):
            self.template_editor()
            return
        if late_ids is not None:
            from core.teacher_layout import validate_template_layout_before_batch
            current=copy.deepcopy(self.project['questions'])
            if self.project.get('layout_engine_version',0)<86:
                messagebox.showinfo('补交已保存','旧版模板需要先升级，请核对原项目后再补批。');return
            issues=validate_template_layout_before_batch(self.project,self.project['blank'],current)
            if issues:self.show_layout_block(issues);return
            self.start_prepared_batch(bid,None,current,0,late_ids=late_ids)
            return
        if not self.project['questions']:
            messagebox.showinfo('确认答案','请先生成或导入参考答案。');return
        from core.table_slots import split_comparison_rows
        from core.teacher_layout import aligned_samples,build_layout,is_teacher_page,validate_template_layout_before_batch
        selected=int(sel[0]);qs=copy.deepcopy(self.project['questions']);pages=copy.deepcopy(self.project['blank'])
        snapshot={**self.project,'blank':pages}
        teacher=bool(snapshot.get('teacher_answer_source') or any(map(is_teacher_page,pages)))
        progress=lambda msg:self.events.put(('progress',msg))
        def prepare():
            from core.auto_layout import auto_layout
            out,count,report=qs,0,None
            from core.layout_approval import approved
            if approved(snapshot,qs) or any(q.get('layout_source')=='qwen4_direct' for q in qs):
                if teacher:
                    from core.teacher_layout import prepare_page
                    samples=aligned_samples(snapshot,bid) if any(not page.get('clean_reference') for page in pages) else {}
                    for side,page in enumerate(pages,1):
                        if not page.get('clean_reference'):prepare_page(page,samples.get(side,()))
                return qs,0,validate_template_layout_before_batch(snapshot,pages,qs),None
            if teacher:
                if any(p.get('teacher_layout') not in ('colour','consensus') for p in pages):
                    out,report=build_layout(qs,pages,aligned_samples(snapshot,bid),progress)
            else:
                out,count=split_comparison_rows(qs,pages,progress)
                seed_layout(out)
                if validate_template_layout_before_batch(snapshot,pages,out):
                    out,report=auto_layout(out,pages,progress)
            return out,count,validate_template_layout_before_batch(snapshot,pages,out),report
        def prepared(result):
            out,count,issues,report=result
            if out!=self.project['questions'] or any(old.get('teacher_layout')!=new.get('teacher_layout')
                    for old,new in zip(self.project['blank'],pages)):
                if missing_only:
                    messagebox.showinfo('需要重新试批','题框需要更新，请回第 2 步重新校对题框，再试批一份。')
                    self.tabs.select(1)
                    return
                self.project['questions']=out
                self.invalidate();self.project['calibrations']={}
                if report is not None:self.project['auto_layout_report']=report
                for target,page in zip(self.project['blank'],pages):
                    target.update({k:page[k] for k in ('local_ocr','native_fields','teacher_layout','clean_reference','report_teacher_sheet') if k in page})
                    if teacher:target.pop('paper_reference',None)
                self.refresh();self.checkpoint()
            if issues:
                self.show_layout_block(issues)
                return
            if any(not q.get('confirmed') for q in out):
                self.tabs.select(1)
                messagebox.showinfo('确认答案','先在第2步审核未确认的参考答案。可可靠拆分的表格已自动处理；不明确的格子需要核对。')
                return
            options={'full':True,'preserve_teacher':preserve_teacher} if full else {}
            if missing_only:options['missing_only']=True
            self.start_prepared_batch(bid,selected if only_selected else None,copy.deepcopy(out),count,**options)
        self.worker(prepare,prepared)

    def start_prepared_batch(self,bid,selected,qs,split_count,*,full=False,preserve_teacher=True,missing_only=False,late_ids=None):
        from core.auto_review import grade_with_review
        from core.regrade import merge_results,replay_spelling,retry_ids,select_work
        from core.review_cleanup import needs_saved_choice_check,recheck_saved_choices
        from core.api_pool import batch_budget,concurrency,parse_keys
        from core.spending import init_request_runtime
        from core.grading_modes import MODE_LABELS
        from core.layout_approval import approved
        seed_layout(qs)
        if not approved(self.project,qs):
            self.status.set('请先核对全部题框。确认保存后，再点击批改。')
            self.template_editor()
            return
        pure_omr=bool(qs) and all(q.get('omr_boxes') for q in qs)
        if pure_omr:
            c,reviewer,scope={'model':'本地 OMR','provider':'本地色块识别','_grading_mode':'fast','grading_max_workers':4,'_pool_key_count':1},None,'issues'
        else:
            try:c,reviewer,scope=self.grade_connections()
            except ValueError as e:
                messagebox.showerror('检查批改连接',str(e));self.grading_connection_settings();return
        if self.project.get('layout_engine_version',0)<86:
            self.invalidate();self.project['calibrations']={};self.project['layout_engine_version']=86
        from core.subjects import apply_rules
        qs=apply_rules(self.project,qs)
        mode=c.get('_grading_mode')
        if late_ids is not None:
            from core.late_work import late_work
            requested=late_work(self.project,bid,late_ids)
        elif missing_only:
            from core.spot_check import ungraded
            requested=[(i,None,None) for i in ungraded(self.project,bid)]
        else:
            requested=list(select_work(self.project,bid,qs,"card" if c.get("_card_judge") else mode,selected=selected,full=full))
        if not requested:
            if selected is not None:
                saved=latest_runs(self.project,bid).get(selected)
                if saved:
                    self.tabs.select(3)
                    self.select_run_index(next(i for i,r in enumerate(self.project['runs']) if r is saved))
                    self.refresh_results()
                    self.reviewpane.show_trial(saved)
                    self.status.set('已打开这份作业的现有结果，未重新调用模型。')
                    return
            messagebox.showinfo('已完成','所选批次没有可以继续批改的题目。')
            return
        keys=c.get('_pool_key_count')
        if keys is None:
            profiles=[c,reviewer] if reviewer else [c]
            keys=len({(v.get('url'),key) for v in profiles for key in parse_keys(v.get('key'))})
            c['_pool_key_count']=keys
        workers=c.get('grading_max_workers',concurrency(keys,c.get('parallel_limit',0)))
        c['grading_max_workers']=workers
        if c.get('_auto_max_calls',True):
            papers=sum(sub.get('batch_id')==bid and not sub.get('excluded') for sub in self.project['submissions'])
            c['max_calls']=batch_budget(papers,len(qs))
        c['_pool_progress']=lambda active,keys,cooling:self.events.put(('batch_pool',active,keys,cooling))
        route=[profile.get('model') for profile in (c,reviewer,c.get('_tie_breaker')) if profile and profile.get('model')]
        if c.get('_adaptive_stage'):route.insert(0,'按题型分流')
        if c.get('_card_judge'):route.insert(0,'疑点终审')
        if full:
            c['_cache_namespace']=uuid.uuid4().hex
            c['_cache_write']=None
            c['_cache']={}
        else:
            c['_cache_namespace']='beta21:'+str(mode)+':'+','.join(route)
        init_request_runtime(c)
        if not self.path:
            try:self.checkpoint()
            except (OSError,ValueError) as exc:
                messagebox.showerror('无法保存批改草稿',str(exc));return
        mode_name=MODE_LABELS.get(c.get('_grading_mode'),'手动模型组合')
        mode_name+=' · '+' → '.join(route)
        from core.omr_pair import card_templates
        rev=self.project['revision'];paper=self.paper_size();templates=copy.deepcopy(card_templates(self.project));subs=copy.deepcopy(self.project['submissions']);self.cancel_batch=False
        work=[(i,copy.deepcopy(old),targets) for i,old,targets in requested]
        self.batch_progress_bar.configure(maximum=len(work),value=0)
        self.batch_progress_text.set(f'{mode_name} · 0/{len(work)} 份')
        if hasattr(self,'batch_pool_text'):
            self.batch_pool_text.set(f'请求上限 {c["max_calls"]} 次 · 最大并发 {workers} 路 · Key 池 {keys} 把')
        def job():
            failures=[];attempted=resolved=remaining=0;first_done=None
            def process(task):
                ordinal,(i,old,targets)=task
                announce=lambda msg:self.events.put(('progress',f'第{ordinal}/{len(work)}份 · {subs[i]["name"]}：{msg}'))
                local={**c}
                try:
                    prepared=None
                    replayed=set()
                    if targets and old:
                        from core.regrade import replay_scores
                        replayed=replay_scores(old,qs,targets,paper)
                        targets=targets-replayed
                        if replayed and not targets:
                            self.events.put(('partial_run',old))
                            return i,dict(attempted=len(replayed),resolved=len(replayed),remaining=sum(review_issue(r) for r in old['results'])),None
                    if local.get('_card_judge') and targets and old and old.get('coordinate_space')=='template':
                        from core.card_judge import judge_pending
                        available={r['id'] for r in old['results'] if review_issue(r)
                                   and str(r['page']) in old.get('review_pages',{}) and not r.get('model_request_failed')}
                        if set(targets)<=available:
                            result=judge_pending(local,old,qs,paper,self.record,announce,reset=True,targets=targets)
                            result.update(model_route=route,time=time.strftime('%Y-%m-%d %H:%M:%S'))
                            self.events.put(('partial_run',result))
                            return i,result['auto_review_summary'],None
                    if targets is not None and old:
                        historical=needs_saved_choice_check(old,qs)
                        checked=recheck_saved_choices(old,qs,templates,paper)
                        from core.regrade import replay_scores
                        if old.get('model_route')==route and targets:
                            replayed=replay_scores(old,qs,targets,paper)
                            replayed.update(replay_spelling(old,qs,targets-replayed,paper))
                        local_fixed=checked+len(replayed)
                        if local_fixed or historical:
                            announce(f'本地核对解决 {local_fixed} 道题')
                            targets=retry_ids(old,qs,subs[i].get('mapping',()))-replayed
                            self.events.put(('partial_run',{**old,'revision':rev,'submission':i}))
                        if not targets:
                            remaining=sum(bool(review_issue(r)) for r in old['results'])
                            return i,dict(attempted=local_fixed,resolved=local_fixed,remaining=remaining),None
                        sides={q['page'] for q in qs if q['id'] in targets}
                        stored=old.get('review_pages',{})
                        registrations=old.get('registrations',{})
                        if all(str(side) in stored and registrations.get(str(side),{}).get('alignment_checked')
                               and not registrations[str(side)].get('print_frame') for side in sides):
                            prepared={side:(stored[str(side)],registrations[str(side)].copy()) for side in sides}
                        else:
                            # A new transform needs new coordinates for every result.
                            targets=None
                    result=grade_with_review(local,qs,templates,subs[i],paper,self.record,announce,
                                             reviewer=reviewer,scope=scope,only_ids=targets,prepared=prepared)
                    result=merge_results(old,result,targets,qs,paper,preserve_teacher=preserve_teacher)
                    if targets is not None and old:
                        result['auto_review_summary']['attempted']+=local_fixed
                        result['auto_review_summary']['resolved']+=local_fixed
                    # Uncontested items do not require manual re-confirmation once all grading passes complete.
                    for r in result.get('results',[]):
                        if not r.get('reviewed') and r.get('verdict') in DECIDED and not review_issue(r) and valid_box(r.get('mark_box')):
                            r['reviewed']=True;r['auto_approved']=True
                    run={**result,'model_route':route,'submission':i,'model':c['model'],'provider':c['provider'],'revision':rev,'time':time.strftime('%Y-%m-%d %H:%M:%S')}
                    self.events.put(('partial_run',run))
                    return i,result['auto_review_summary'],None
                except Exception as e:
                    self.events.put(('failed_submission',i,str(e)))
                    return i,None,e
            from concurrent.futures import ThreadPoolExecutor,wait,FIRST_COMPLETED
            pending=iter(enumerate(work,1));count=min(len(work),min(workers,4+workers//8))
            count=min(count,max(1,12//max(1,len(templates))))
            completed=failed=0
            with ThreadPoolExecutor(max_workers=count) as executor:
                active=set()
                while True:
                    while len(active)<count and not self.cancel_batch and not request_stopped(c):
                        task=next(pending,None)
                        if task is None:break
                        active.add(executor.submit(process,task))
                    if not active:break
                    finished,active=wait(active,return_when=FIRST_COMPLETED)
                    for future in finished:
                        i,counts,error=future.result()
                        if error:
                            failed+=1
                            failures.append(subs[i]['name']+'：'+str(error))
                            if isinstance(error,SpendingStop):self.cancel_batch=True
                        else:
                            completed+=1
                            if first_done is None:first_done=i
                            attempted+=counts['attempted'];resolved+=counts['resolved'];remaining+=counts['remaining']
                            if counts.get('error'):
                                failures.append(subs[i]['name']+'：初判已保留，自动复核未完成：'+counts['error'])
                            elif counts.get('unavailable'):
                                failures.append(f'{subs[i]["name"]}：{counts["unavailable"]} 道请求未完成，可继续处理')
                        self.events.put(('batch_count',completed,failed,len(work)))
            return failures,attempted,resolved,remaining,first_done
        def done(report):
            failures,attempted,resolved,remaining,first_done=report
            already_reviewing=hasattr(self,'tabs') and self.tabs.index('current')==3 and getattr(self.reviewpane,'run',None) is not None
            self.refresh();self.checkpoint()
            if not already_reviewing:
                self.tabs.select(3 if first_done is not None else 2)
                first=next((j for j,r in reversed(list(enumerate(self.project['runs']))) if r['submission']==first_done and r['revision']==rev),None)
                if first is not None:self.select_run_index(first);self.refresh_results()
            else:
                first=None
            summary=f'{"审核模型复判" if reviewer else "自动复读"} {attempted} 题，解决 {resolved} 题；本次处理有 {remaining} 题仍需核对。'
            if failures:
                summary+=' 第 3 步可选中未批成功的纸张，点击「只补扫选中一张」，再试批该份。'
            self.progress_text.set(summary)
            if failures:self.show_text('批改与自动复核记录',summary+'\n\n'+'\n'.join(failures))
            if selected is not None:
                if first is not None:self.reviewpane.show_trial(self.project['runs'][first])
                return
            if late_ids is None and self.project.get('teacher_stack_batch')==bid and self.settings().get('roster_auto',True):
                batch=next(b for b in self.project['batches'] if b['id']==bid)
                classroom_id=(batch.get('classroom') or {}).get('id')
                classroom=next((c for c in self.active_classes() if c['id']==classroom_id),None)
                if classroom:self.start_roster_matching(batch,classroom,online=self.settings().get('roster_online',True))
        self.grading_pending={i for i,_,_ in work}
        self.grading_bid=bid
        self.worker(job,done,grading_task=True)
    def test_model_pair(self,guided=False):
        if self.locked():return
        from core.auto_review import grade_with_review
        from core.dual_review import SCOPES
        selected=[int(i) for i in self.stree.selection()]
        if not selected:messagebox.showinfo('选择测试卷','先在第3步选择一张或多张测试用学生原卷。');return
        try:c,reviewer,scope=self.grade_connections(comparison=not guided)
        except ValueError as e:messagebox.showerror('检查模型设置',str(e));return
        if not reviewer:messagebox.showinfo('需要审核模型','请选快速或精确，或在高级模型设置启用独立审核。');return
        subs={i:self.project['submissions'][i] for i in selected}
        from core.subjects import apply_rules
        qs=apply_rules(self.project,copy.deepcopy(self.project['questions']))
        if not qs or any(not q.get('confirmed') for q in qs):
            messagebox.showinfo('先确认参考答案','第2步确认答案后，再测试组合。');return
        if any(s.get('excluded') for s in subs.values()):
            messagebox.showinfo('选择有效原卷','已移除的原卷不能参加组合测试。');return
        if not self.path:
            self.save()
            if not self.path:return
        if not messagebox.askyesno('开始组合测试',
                f'{len(selected)} 份样卷\n批改：{c["model"]}\n审核：{reviewer["model"]}（{SCOPES[scope]}）'+
                (f'，分歧交 {c["_tie_breaker"]["model"]}' if c.get('_tie_breaker') else '')+'\n'
                '结果在模型对照窗口查看，两家接口可能分别计费。开始？'):return
        templates=self.project['blank'];rev=self.project['revision'];paper=self.paper_size()
        trial=uuid.uuid4().hex;self.cancel_batch=False
        def job():
            errors=[];done=0
            for n,(i,sub) in enumerate(subs.items(),1):
                if self.cancel_batch:break
                progress=lambda msg:self.events.put(('progress',f'测试 {n}/{len(selected)}：{msg}'))
                try:
                    run=grade_with_review(c,qs,templates,sub,paper,self.record,progress,reviewer=reviewer,scope=scope)
                    done+=1
                    # Trial evidence is sufficient for comparison. Do not save
                    # extra copies of the student's raster or publish to printing.
                    run.pop('review_pages',None)
                    self.events.put(('partial_run',{**run,'submission':i,'model':c['model'],'provider':c['provider'],
                                      'comparison_only':True,'comparison_group':trial,'comparison_samples':list(subs),'revision':rev,
                                      'time':time.strftime('%Y-%m-%d %H:%M:%S')}))
                    if run['auto_review_summary'].get('error'):
                        errors.append(sub['name']+'：仅初判完成。'+run['auto_review_summary']['error'])
                except (ValueError,OSError,SpendingStop) as e:
                    errors.append(sub['name']+'：'+str(e))
                    if isinstance(e,SpendingStop):break
            return done,errors
        def ready(result):
            done,errors=result
            self.show_comparison()
            self.progress_text.set(f'完成 {done}/{len(selected)} 份组合测试。')
            if errors:self.show_text('组合测试记录','\n'.join(errors))
        self.worker(job,ready)
    def batch_offset(self):
        if self.locked():return
        run=self.get_run()
        if not run:return
        sub=self.project['submissions'][run['submission']];bid=sub.get('batch_id')
        if not bid:messagebox.showinfo('旧结果','批次整体微调仅适用于新批次');return
        page=sub['mapping'][self.reviewpane.page_index];w=tk.Toplevel(self.root);w.title('整批同一面同步微调');w.transient(self.root);w.grab_set()
        body=dialog_ui.form(w,16)
        offsets=self.settings().setdefault('batch_offsets',{}).setdefault(bid,{});old=offsets.get(str(page),[0,0]);x=tk.StringVar(value=str(old[0]));y=tk.StringVar(value=str(old[1]))
        ttk.Label(body,text=f'本批次所有第{page}面同步移动。正X向右，正Y向下；单位mm。').pack(anchor='w',pady=(0,10))
        for label,var in [('左右偏移（mm）',x),('上下偏移（mm）',y)]:
            r=ttk.Frame(body);r.pack(fill='x',pady=4)
            ttk.Label(r,text=label).pack(side='left')
            ttk.Entry(r,textvariable=var,width=10).pack(side='right')
        def apply():
            try:
                vals=[float(x.get()),float(y.get())]
                if not all(__import__('math').isfinite(v) and abs(v)<=30 for v in vals):raise ValueError('范围为±30mm')
                offsets[str(page)]=vals
                self.reviewpane.draw();self.checkpoint();w.destroy()
            except Exception as e:messagebox.showerror('补偿值错误',str(e),parent=w)
        foot=dialog_ui.action_bar(w)
        ttk.Button(foot,text='取消',command=w.destroy).pack(side='left')
        ttk.Button(foot,text='应用到整批并保存',style='Primary.TButton',command=apply).pack(side='right')
    def confirm_alignment(self):
        if self.locked():return
        run=self.get_run()
        if not run:return
        sub=self.project['submissions'][run['submission']];bid=sub.get('batch_id');side=sub['mapping'][self.reviewpane.page_index]
        if run.get('coordinate_space')!='template':messagebox.showinfo('更新结果','旧版使用扫描坐标，请用本版本重新批改。');return
        try:
            frame=print_frames(self.project,bid,side).get(sub.get('id'))
            from core.paper_view import PaperViews
            if PaperViews(self.project,self.paper_size()).plane(run,side) is None:
                sheet_projection(self.project['blank'][side-1],run,sub,side,self.paper_size(),
                                 self.project.get('card_mode'),frame)
        except ValueError as e:messagebox.showerror('请核对套印定位',str(e));return
        active=[i for i,s in enumerate(self.project['submissions']) if s.get('batch_id')==bid and not s.get('excluded')]
        if not active:return
        if run['submission']!=active[0]:
            messagebox.showinfo('先看首份','请先选择该批次第一份未移除的练习，核对这一面的打印位置。');return
        if messagebox.askyesno('首份位置确认',f'确认首份第{side}面的模板打印位置无误？将用于本批次同一面，并自动通过没有争议、位置有效的题；其余只处理待判断/待定位题。'):
            self.project.setdefault('calibrations',{}).setdefault(bid,{})[str(side)]={'revision':self.project['revision'],'paper':self.paper_size(),'offset':offset_for(self.project,bid,side),'submission':run['submission']}
            n=approve_clear(self.project,bid);self.checkpoint();self.reviewpane.draw();self.status.set(f'首份此面位置已确认，已通过{n}道无争议题')
    def exclude_students(self,exclude):
        if self.locked():return
        ids=self.stree.selection()
        if not ids:messagebox.showinfo('选择练习','请选择要移除或恢复的练习，可按Ctrl多选');return
        if not messagebox.askyesno('移除练习' if exclude else '恢复练习',f'将处理{len(ids)}份，正反面一起处理。移除后不参与批改、统计或打印，原编号保留，可恢复。打印前务必从纸叠取出对应原纸。继续？'):return
        for idx in ids:
            sub=self.project['submissions'][int(idx)];sub['excluded']=exclude
            self.project.get('calibrations',{}).pop(sub.get('batch_id'),None)
        self.refresh();self.checkpoint()
    def print_tab(self):
        f=ttk.Frame(self.tabs,padding=(22,16));self.tabs.add(f,text='5 打印与讲评')
        ttk.Label(f,text='打印与讲评',style='Title.TLabel').pack(anchor='w')
        top=ttk.Frame(f);top.pack(fill='x',pady=(10,6))
        ttk.Label(top,text='作业批次').pack(side='left')
        self.print_batch_var=tk.StringVar()
        self.print_batch_box=ttk.Combobox(top,textvariable=self.print_batch_var,state='readonly',width=42)
        self.print_batch_box.pack(side='left',padx=6)
        self.print_batch_box.bind('<<ComboboxSelected>>',lambda e:self.update_print_status())
        from core.paper_ui import calibrate
        ttk.Button(top,text='自动校准纸张',command=lambda:calibrate(self)).pack(side='right')
        more,_=action_menu(top,'打印校准与高级导出',[
            ('打印测试纸 / 套印校准',self.print_calibration_dialog),
            ('用学生原卷重新对齐套印',self.print_reframe_dialog),
            ('打印连接设置',self.printer_setup),('系统打印设置' if is_macos() else 'Windows 打印设置',self.windows_print_settings),
            ('记录人工确认打印完成',self.confirm_print),('导出整批批注、清单及统计',self.export_all_batch)])
        more.pack(side='right')
        ttk.Button(top,text='批注大小与样式',command=self.mark_settings).pack(side='right',padx=6)
        self.print_summary=tk.StringVar(value='尚未选择批次')
        status=ttk.Frame(f);status.pack(fill='x',pady=(4,12))
        self.print_status_label=ttk.Label(status,textvariable=self.print_summary,wraplength=650,justify='left')
        self.print_status_label.pack(side='left',fill='x',expand=True)
        self.print_next=ttk.Button(status,style='Primary.TButton')
        self.front_reverse=tk.BooleanVar(value=False);self.back_reverse=tk.BooleanVar(value=False)
        faces=ttk.Frame(f);faces.pack(fill='x')
        self.print_faces={}
        self.feed_options=[]
        for side,title,var in [(1,'正面',self.front_reverse),(2,'背面 · 翻纸后再印',self.back_reverse)]:
            faces.columnconfigure(side-1,weight=1)
            card=ttk.Frame(faces,padding=14,style='Card.TFrame')
            card.grid(row=0,column=side-1,padx=(0,6) if side==1 else (6,0),sticky='nsew')
            ttk.Label(card,text=title,style='CardTitle.TLabel').pack(anchor='w')
            face_status=ttk.Label(card,style='Mode.TLabel');face_status.pack(anchor='w',pady=(3,8))
            buttons=ttk.Frame(card,style='Card.TFrame',borderwidth=0);buttons.pack(fill='x')
            direct=ttk.Button(buttons,text='打印设置 / 试印',command=lambda x=side:self.direct_print(x))
            direct.pack(side='left',padx=(0,6))
            pdf,_=action_menu(buttons,'批注 PDF',[
                ('查看批注',lambda x=side:self.preview_batch(x)),
                ('导出批注与放纸清单',lambda x=side:self.export_batch(x))])
            pdf.pack(side='left')
            order=ttk.Checkbutton(card,text='倒序进纸（末号先入）',variable=var,command=self.save_print_order)
            order.pack(anchor='w',pady=(8,0))
            self.feed_options.append(order)
            self.print_faces[side]=(card,face_status,direct,pdf)
        self.output_hint=ttk.Label(f,style='Muted.TLabel')
        self.output_hint.pack(anchor='w',pady=(8,14))
        report=ttk.Frame(f,padding=14,style='Card.TFrame');report.pack(fill='x')
        ttk.Label(report,text='成绩与逐题统计',style='CardTitle.TLabel').pack(side='left')
        self.digital_export=ttk.Button(report,text='导出作业 PDF…',command=self.export_graded)
        self.digital_export.pack(side='right',padx=(6,0))
        stats,_=action_menu(report,'导出统计',[
            ('本批次逐题统计 CSV',self.export_stats),('全项目成绩与逐题统计',self.export_project_stats)])
        stats.pack(side='right',padx=(6,0))
        grades,_=action_menu(report,'班级成绩单',[(label,lambda m=mode:self.class_scores(m)) for label,mode in [('预览成绩单','preview'),('导出 PDF','export'),('直接打印','print')]])
        grades.pack(side='right',padx=(6,0))
        ttk.Button(report,text='分组统计 / 讲评卷',style='Primary.TButton',command=self.stat_sheet_dialog).pack(side='right',padx=(6,0))
        learning=ttk.Frame(f,padding=(0,12));learning.pack(fill='x')
        ttk.Button(learning,text='旧批次补配名单',command=lambda:self.open_pairing(True,True)).pack(side='left')
        ttk.Button(learning,text='归档到班级学情库',command=self.archive_learning).pack(side='left',padx=8)
        ttk.Button(learning,text='学情与错题',command=self.open_learning).pack(side='left')
    def refresh_print_batches(self):
        if not hasattr(self,'print_batch_box'):return
        batches=self.project.get('batches',[])
        vals=[f"{b['name']}（{b.get('count',0)}份）" for b in batches]
        self.print_batch_box['values']=vals
        if batches:
            idx=self.print_batch_box.current()
            if idx<0 or idx>=len(batches):self.print_batch_box.current(len(batches)-1)
        else:
            self.print_batch_var.set('')
        self.update_print_status()
    def selected_batch(self):
        batches=self.project.get('batches',[])
        if hasattr(self,'print_batch_box') and batches:
            idx=self.print_batch_box.current()
            if 0<=idx<len(batches):return batches[idx]['id']
        sel=self.stree.selection()
        if not sel:raise ValueError('请先选择批次，或在第 3 步新建作业批次。')
        bid=self.project['submissions'][int(sel[0])].get('batch_id')
        if not bid:raise ValueError('请使用新批次向导')
        return bid
    def update_print_status(self):
        if not hasattr(self,'print_summary'):return
        try:bid=self.selected_batch()
        except ValueError:bid=None
        active=[s for s in self.project['submissions'] if bid and s.get('batch_id')==bid and not s.get('excluded')]
        runs=latest_runs(self.project,bid) if bid else {}
        pending=[r for run in runs.values() for r in run['results'] if output_issue(r)]
        missing=len(active)-len(runs)
        sides={side for s in active for side in s['mapping']}
        self.print_next.pack_forget()
        self.print_status_label.configure(style='Warning.TLabel' if pending or missing else 'Muted.TLabel')
        if not active:
            self.print_summary.set('第 3 步导入并批改作业后，即可在这里导出。' if not bid else '当前批次没有有效作业。')
        else:
            text=f'{len(active)} 份作业 · {len(runs)} 份已批改 · {len(pending)} 题待复核'
            if not (missing or pending):text+=' · 可准备输出'
            options=mark_options(getattr(self,'mark_options',None))
            text+=' · 错题画叉' if options['wrong']=='cross' else ' · 错题画圈'
            if options['hide_correct']:text+=' · 正确不留痕，套印请关闭跳过空白页'
            self.print_summary.set(text)
        if pending:
            self.print_next.configure(text=f'去第 4 步核对 {len(pending)} 题 →',command=self.jump_to_review)
            self.print_next.pack(side='right')
        elif missing:
            self.print_next.configure(text=f'去第 3 步批改剩余 {missing} 份 →',command=lambda:self.tabs.select(2))
            self.print_next.pack(side='right')
        for side,(card,label,direct,pdf) in self.print_faces.items():
            if side==2 and side not in sides:
                card.grid_remove()
                continue
            card.grid()
            remaining=sum(r['page']==side for r in pending)
            ready=side in sides and not missing and not remaining
            note=f'{remaining} 题待复核' if remaining else (f'{missing} 份尚未批改' if missing else '')
            if ready:
                order='末号 → 首号' if self._reverse_face(side) else '首号 → 末号'
                from core.equipment import can_print
                note='进纸顺序 '+order if can_print(getattr(self,'equipment',{'items':[]})) else '可导出批注'
            label.configure(text=note or '批改完成后可输出')
            direct.configure(state='normal' if ready else 'disabled',
                             style='Primary.TButton' if ready and side==1 and not pending else 'TButton')
            pdf.state(['!disabled'] if ready else ['disabled'])
    def jump_to_review(self):
        self.tabs.select(3)
        try:
            blocked=self.locked(allow_grading=True)
        except TypeError:
            blocked=self.locked()
        if blocked:return
        try:self.reviewpane.next_issue(batch_id=self.selected_batch(),include_unapproved=True)
        except ValueError as e:messagebox.showinfo('暂不能复核',str(e))
    def export_all_batch(self):
        if self.locked():return
        try:
            bid=self.selected_batch()
            binfo=next((b for b in self.project.get('batches',[]) if b['id']==bid),{})
            duplex=binfo.get('duplex',len(self.project.get('blank',[]))==2)
            sides=[1,2] if duplex else [1]
            if binfo.get('booklet'):
                sides=next(s['mapping'] for s in self.project['submissions'] if s.get('batch_id')==bid)
            removed=[s['name'] for s in self.project['submissions'] if s.get('batch_id')==bid and s.get('excluded')]
            if removed and not messagebox.askyesno('取出已移除原纸','本次不打印以下原纸，请从纸叠取出，剩余按清单排列：\n'+'\n'.join(removed)):return
            builders={side:self._export_builder(bid,side) for side in sides}
            folder=filedialog.askdirectory(title='选择整批导出文件夹')
            if not folder:return
            paper=self.paper_size();dev=self.device_settings()
            offsets={side:offset_for(self.project,bid,side) for side in sides}
            cals={side:saved_calibration(dev,side,paper) for side in sides}
            runs=latest_runs(self.project,bid)
            total=sum(s.get('batch_id')==bid and not s.get('excluded') for s in self.project['submissions'])
            qs=copy.deepcopy(self.project['questions']);rev=self.project['revision']
            stamp=time.strftime('%Y%m%d_%H%M%S')
            progress=lambda msg:self.events.put(('progress',msg))
            def job():
                progress('正在核对批次页序和批注位置…')
                plans={side:build() for side,build in builders.items()}
                snap=self.print_snapshot(bid)
                jobs=[];exported=[]
                for side,plan in plans.items():
                    sig=build_print_signature(plan,side,paper,offsets[side],cals[side])
                    output=write_face_pdf(plan,side,paper,offsets[side],Path(folder),cals[side],progress=progress)
                    remember_print_pdf(side,sig,output)
                    path,manifest,sha=output
                    jobs.append({'id':uuid.uuid4().hex,'batch_id':bid,'side':side,'path':str(path),'order':manifest,
                                 'status':'已导出未确认打印','revision':rev,'sha256':sha,'snapshot':snap,**paper_scores.job_fields(plan)})
                    exported.append(Path(path).name)
                rows=[]
                for q in qs:
                    rs=[r for run in runs.values() for r in run['results'] if r['id']==q['id']]
                    valid=[r for r in rs if r['verdict'] in DECIDED and not output_issue(r)]
                    correct=sum(r['verdict']=='correct' for r in valid)
                    partial=sum(r['verdict']=='partial' for r in valid)
                    credit=sum(map(score,valid))
                    rows.append([q['id'],q['label'],len(valid),correct,len(valid)-correct-partial,total-len(valid),f'{credit/len(valid):.1%}' if valid else '未审核',partial])
                stat_path=Path(folder)/f'{stamp}_本批次逐题统计.csv'
                with stat_path.open('w',encoding='utf-8-sig',newline='') as fp:w=csv.writer(fp);w.writerow(['题号ID','题号','已审核人数','正确','错误','待审核或未完成','正确率（已审核，半对计半分）','半对']);w.writerows(rows)
                exported.append(stat_path.name)
                return jobs,exported
            def done(res):
                jobs,exported=res
                self.project.setdefault('print_jobs',[]).extend(jobs)
                if jobs:self.last_pdf=jobs[-1]['path']
                self.checkpoint();self.update_print_status()
                from core.equipment import paper_label
                self.show_text('整批导出完成',f'已导出到文件夹：{folder}\n\n包含文件：\n'+'\n'.join('• '+n for n in exported)+f'\n\n打印设置：{paper_label(paper)} · 实际大小100% · 单面。请先试印第一张！')
            self.worker(job,done)
        except Exception as e:messagebox.showerror('暂不能整批导出',str(e))
    def write_batch_face(self,bid,side,plan,folder):
        if not plan:raise ValueError('没有可输出的作业。')
        paper=self.paper_size();xy=offset_for(self.project,bid,side)
        options=plan[0].get('marks') or mark_options(getattr(self,'mark_options',None))
        plan=_classic_plan(self.project,bid,plan,options,paper)
        correction=saved_calibration(self.device_settings(),side,paper)
        signature=build_print_signature(plan,side,paper,xy,correction)
        output=write_face_pdf(plan,side,paper,xy,Path(folder),correction)
        remember_print_pdf(side,signature,output)
        path,manifest,sha=output
        job={'id':uuid.uuid4().hex,'batch_id':bid,'side':side,'path':str(path),'order':manifest,
             'status':'已导出未确认打印','revision':self.project['revision'],'sha256':sha,'snapshot':self.print_snapshot(bid),**paper_scores.job_fields(plan)}
        self.project.setdefault('print_jobs',[]).append(job);self.last_pdf=str(path);self.checkpoint()
        return job

    def save_print_order(self):
        self.settings()['print_reverse']={str(side):self._reverse_face(side) for side in (1,2)}
        self.checkpoint();self.update_print_status()

    def _reverse_face(self,side):
        var=getattr(self,'front_reverse' if side==1 else 'back_reverse',None)
        return bool(var and var.get())

    def _export_builder(self,bid,side):
        # Read Tk state here. Only the background worker builds the expensive plan.
        reverse=self._reverse_face(side)
        options=mark_options(getattr(self,'mark_options',None))
        paper=self.paper_size()
        return lambda:self._build_face(bid,side,reverse,False,options,paper)

    def _face_plan(self,bid,side,require_calibration=True):
        return self._build_face(bid,side,self._reverse_face(side),require_calibration,
                                mark_options(getattr(self,'mark_options',None)),self.paper_size())

    def _build_face(self,bid,side,reverse,require_calibration,options,paper=None):
        plan=print_plan(self.project,bid,side,reverse,require_calibration)
        printable=[item for item in plan if not self.project['submissions'][item['submission']].get('teacher_scored')]
        if not printable:raise ValueError('本批全部是教师已批卷，无需套印。')
        paper=paper or self.project.get('settings',{}).get('paper',[195,270])
        return _classic_plan(self.project,bid,printable,options,paper)

    def class_scores(self,mode):
        if self.locked():return
        from core.scorecard import render
        try:
            batch,room=self.learning_batch(True)
            paper=self.paper_size()
            if mode=='export':
                name=filedialog.asksaveasfilename(defaultextension='.pdf',initialfile=room['name']+'_成绩单.pdf',filetypes=[('PDF','*.pdf')])
                if not name:return
                path=Path(name)
            else:
                path=default_print_dir()/f'成绩单_{uuid.uuid4().hex[:8]}.pdf'
                path.parent.mkdir(exist_ok=True,parents=True)
            dev=self.device_settings()
            if mode=='print' and not messagebox.askyesno('打印成绩单',f"将 {room['name']} 班成绩单打印至 {dev.get('printer_name','')}，请放一张空白纸。"):return
            path.write_bytes(render(self.project,batch,room,paper))
            if mode=='print':print_pdf(dev.get('print_exe',''),dev.get('printer_name',''),path,paper)
            if mode=='preview':open_path(path)
            self.status.set('成绩单已生成 · '+str(path))
        except (ValueError,OSError,RuntimeError,sqlite3.Error) as exc:messagebox.showerror('成绩单未完成',str(exc))

    def export_graded(self,current=None,annotated=True):
        if self.locked():return
        from core.digital import export,sheets
        try:
            bid=self.selected_batch() if current is None else self.project['submissions'][current['submission']].get('batch_id')
            plan=sheets(self.project,bid,current=current)
        except ValueError as exc:messagebox.showinfo('导出作业 PDF',str(exc));return
        def save(marked,selection='',dialog=None):
            try:chosen=sheets(self.project,bid,selection,current)
            except ValueError as exc:messagebox.showinfo('检查纸张编号',str(exc),parent=dialog or self.root);return
            scope=f"{chosen[0]['sheet_no']:03d}号" if len(chosen)==1 else f"{len(chosen)}份作业"
            label='原卷带批注' if marked else '扫描原卷'
            path=filedialog.asksaveasfilename(parent=dialog or self.root,initialfile=f'{scope}_{label}.pdf',
                    defaultextension='.pdf',filetypes=[('PDF','*.pdf')])
            if not path:return
            if dialog:dialog.destroy()
            paper=self.paper_size()
            options=mark_options(getattr(self,'mark_options',None))
            progress=lambda msg:self.events.put(('progress',msg))
            self.worker(lambda:export(self.project,bid,paper,path,marks=options,progress=progress,
                                      annotated=marked,numbers=selection,current=current),
                        lambda _:messagebox.showinfo('已导出',path))
        if current is not None:
            save(annotated)
            return
        w=tk.Toplevel(self.root);w.title('导出作业 PDF');w.transient(self.root)
        f=dialog_ui.form(w,18)
        ttk.Label(f,text=f'当前批次共 {len(plan)} 份，按纸张编号合并为一个 PDF').pack(anchor='w')
        ttk.Label(f,text='纸张编号（留空导出整批，单份填 7，多份填 1,3-5）').pack(anchor='w',pady=(12,4))
        entry=ttk.Entry(f,width=46);entry.pack(fill='x')
        ttk.Label(f,text='双面按每份正面、背面排列。原卷保留纸上已有笔迹和姓名。').pack(anchor='w',pady=10)
        actions=dialog_ui.action_bar(w)
        ttk.Button(actions,text='原卷 + 批注',style='Primary.TButton',command=lambda:save(True,entry.get(),w)).pack(side='left')
        ttk.Button(actions,text='原卷（不带批注）',command=lambda:save(False,entry.get(),w)).pack(side='left',padx=8)
        ttk.Button(actions,text='取消',command=w.destroy).pack(side='right')
        w.bind('<Escape>',lambda _:w.destroy());w.grab_set();entry.focus_set()

    def export_batch(self,side):
        if self.locked():return
        try:
            bid=self.selected_batch();build=self._export_builder(bid,side)
            folder=filedialog.askdirectory(title='选择输出文件夹')
            if not folder:return
            paper=self.paper_size();xy=offset_for(self.project,bid,side)
            correction=saved_calibration(self.device_settings(),side,paper)
            rev=self.project['revision']
            progress=lambda msg:self.events.put(('progress',msg))
            def job():
                progress('正在核对批次页序和批注位置…')
                plan=build()
                snap=self.print_snapshot(bid)
                signature=build_print_signature(plan,side,paper,xy,correction)
                output=write_face_pdf(plan,side,paper,xy,Path(folder),correction,progress=progress)
                remember_print_pdf(side,signature,output)
                path,manifest,sha=output
                return {'id':uuid.uuid4().hex,'batch_id':bid,'side':side,'path':str(path),'order':manifest,
                        'status':'已导出未确认打印','revision':rev,'sha256':sha,'snapshot':snap,**paper_scores.job_fields(plan)}
            def done(job_rec):
                self.project.setdefault('print_jobs',[]).append(job_rec);self.last_pdf=job_rec['path']
                self.checkpoint();self.update_print_status()
                self.show_text('放纸清单','仅批注 PDF：'+job_rec['path']+'\n\n'+'\n'.join(f"{x['输出序号']}：{x['纸张编号']}" for x in job_rec['order']))
            self.worker(job,done)
        except Exception as e:messagebox.showerror('暂不能输出',str(e))

    def preview_batch(self,side):
        if self.locked():return
        try:
            bid=self.selected_batch();build=self._export_builder(bid,side)
            paper=self.paper_size();xy=offset_for(self.project,bid,side)
            correction=saved_calibration(self.device_settings(),side,paper)
            def job():
                (path,_,_),_=print_artifact(build(),side,paper,xy,default_print_dir(),correction)
                return path
            def done(path):
                try:open_path(path)
                except OSError:messagebox.showinfo('批注PDF',str(path))
            self.worker(job,done)
        except Exception as e:messagebox.showerror('暂不能查看',str(e))

    def confirm_print_setup(self,side,plan,printer,paper,removed,needs_first):
        reverse=self._reverse_face(side)
        from core.print_output import driver_order,spool_plan
        saved=driver_order(printer)
        compensation=tk.BooleanVar(value=saved)
        order=tk.BooleanVar(value=False if saved else reverse)
        direction=tk.StringVar()
        aligned=tk.BooleanVar(value=not needs_first)
        summary=tk.StringVar()
        approval=None
        dialog=tk.Toplevel(self.root);dialog.title('打印前确认');dialog.transient(self.root)
        body=dialog_ui.form(dialog,20)
        face='正面' if side==1 else '背面'
        ttk.Label(body,text=f'从{face}开始 · 批次共 {len(plan)} 张',style='Title.TLabel').pack(anchor='w')
        paper_name={(195,270):'16K ',(210,297):'A4 '}.get(tuple(paper),'')
        ttk.Label(body,text=f'{printer}   |   {paper_name}{paper[0]:g} × {paper[1]:g} mm   |   实际大小 100%',
                  style='Muted.TLabel',wraplength=490).pack(anchor='w',pady=(5,12))
        from core.paper_setup import select_sheets
        selection=tk.StringVar(value=str(min(p['sheet_no'] for p in plan)) if needs_first else '')
        mode=tk.StringVar(value='单面')
        modes={'单面':'simplex'}
        if side==1 and all(2 in self.project['submissions'][p['submission']]['mapping'] for p in plan):
            modes.update({'自动双面 · 长边翻转':'duplexlong','自动双面 · 短边翻转':'duplexshort'})
        options=ttk.Frame(body);options.pack(fill='x')
        ttk.Combobox(options,textvariable=mode,values=list(modes),state='readonly',width=23).pack(side='left')
        ttk.Button(options,text='仅试印第一张',command=lambda:selection.set(str(min(p['sheet_no'] for p in plan)))).pack(side='left',padx=6)
        ttk.Button(options,text='全部',command=lambda:selection.set('')).pack(side='left')
        line=ttk.Frame(body);line.pack(fill='x',pady=6)
        ttk.Label(line,text='原纸编号').pack(side='left')
        ttk.Entry(line,textvariable=selection,width=18).pack(side='left',padx=6)
        ttk.Label(line,text='例如 1 或 3,5-8，留空为全部').pack(side='left')
        card=ttk.Frame(body,padding=12,style='Card.TFrame');card.pack(fill='x')
        ttk.Label(card,textvariable=summary,style='CardTitle.TLabel',wraplength=465).pack(anchor='w')
        for label,value in [('首号 → 末号',False),('末号 → 首号',True)]:
            ttk.Radiobutton(card,text=label,variable=order,value=value).pack(side='left',padx=(0,18),pady=(7,0))
        switch=ttk.Checkbutton(body,text='打印机会先印 PDF 末页，单面打印时自动反序补偿（本机记忆）',variable=compensation)
        switch.pack(anchor='w',pady=4)
        ttk.Label(body,text='按打印机纸盒上的进纸示意，确认待印面方向。').pack(anchor='w',pady=(12,4))
        directions=ttk.Frame(body);directions.pack(fill='x')
        for label in ['↑ '+face+'朝上','↓ '+face+'朝下']:
            ttk.Radiobutton(directions,text=label,variable=direction,value=label).pack(side='left',padx=(0,12))
        instructions=['关闭跳过空白页。若驱动恢复正序，请取消反序补偿。自动双面仅适用于支持该纸型双面打印的设备。']
        if mark_options(plan[0].get('marks'))['hide_correct']:
            instructions.append('正确题不留痕。请关闭打印机的「跳过空白页」，全对的纸也要依序放入。')
        swapped=[str(item['sheet_no']) for item in plan if any(
            pg.get('duplex_swapped') for pg in self.project['submissions'][item['submission']]['pages'])]
        if swapped:
            instructions.append('第 '+'、'.join(swapped)+' 份扫描时正背面放反，电子页序已纠正。请把这些原纸翻至与整叠同向。')
        if removed:instructions.append('请先取出这些原纸：'+'、'.join(removed))
        if any(item.get('projection') is not None for item in plan):
            instructions.append('有另印原卷，建议每种纸先试印第一张。')
        ttk.Label(body,text='\n'.join(instructions),style='Muted.TLabel',wraplength=490).pack(anchor='w',pady=8)
        if needs_first:
            ttk.Checkbutton(body,text='多张打印前确认首张位置正确（试印一张无需勾选）',variable=aligned).pack(anchor='w')
        bar=dialog_ui.action_bar(dialog)
        ttk.Button(bar,text='取消',command=dialog.destroy).pack(side='left')
        ttk.Button(bar,text='打印机首选项',command=self.windows_print_settings).pack(side='left',padx=6)
        def accept():
            nonlocal approval
            selected=select_sheets(plan,selection.get())
            if len(selected)>1 and modes[mode.get()]=='simplex' and not messagebox.askokcancel('核对原纸数量',f'即将打印 {len(selected)} 张原纸。请确认放纸数量与编号。',parent=dialog):return
            if modes[mode.get()]!='simplex':
                if not messagebox.askyesno('双面进纸',f'{mode.get()} · {len(selected)} 张。请确认设备支持自动双面，且正反面已放好。',parent=dialog):return
            approval=(order.get(),selected,modes[mode.get()],aligned.get(),compensation.get())
            dialog.destroy()
        send=ttk.Button(bar,text='确认打印',style='Primary.TButton',command=accept);send.pack(side='right')
        def update(*_):
            try:chosen=select_sheets(plan,selection.get())
            except ValueError as e:
                summary.set(str(e));send.configure(state='disabled');return
            if order.get()!=reverse:chosen.reverse()
            switch.configure(state='normal' if modes[mode.get()]=='simplex' else 'disabled')
            outgoing=spool_plan(chosen,modes[mode.get()],compensation.get())
            first,last=chosen[0],chosen[-1]
            feed='  ·  '+direction.get() if direction.get() else ''
            summary.set(f"{mode.get()} · 共 {len(chosen)} 张 · 进纸顺序 {' → '.join(format(x['sheet_no'],'03d') for x in chosen[:3])}{' … ' + format(last['sheet_no'],'03d') if len(chosen)>3 else ''}{feed}\n发送给打印机的 PDF 首张 {outgoing[0]['sheet_no']:03d} · 预计先印 {first['sheet_no']:03d}")
            send.configure(state='normal' if direction.get() and (aligned.get() or len(chosen)==1) else 'disabled')
        for var in (order,direction,aligned,selection,mode,compensation):var.trace_add('write',update)
        update()
        dialog.bind('<Escape>',lambda e:dialog.destroy());dialog.grab_set();dialog.focus_set()
        self.root.wait_window(dialog)
        return approval

    def direct_print(self,side):
        if self.locked():return
        try:
            bid=self.selected_batch();plan=self._face_plan(bid,side,require_calibration=False)
            s=self.device_settings()
            if not Path(s.get('print_exe','')).is_file() or not s.get('printer_name','').strip():
                prompt='要配置本机 macOS 打印机吗？选择「否」可查看导出 PDF 和排查驱动的方法。' if is_macos() else '要配置 SumatraPDF 和 Windows 打印机吗？选择「否」可查看导出 PDF 和排查驱动的方法。'
                if messagebox.askyesno('检查本机打印连接',prompt):
                    self.printer_setup()
                else:
                    from core.device_help import show
                    show(self.root)
                return
            paper=self.paper_size()
            adjusted=self.project['blank'][side-1].get('scan_policy')=='fit' if side<=len(self.project['blank']) else False
            needs_first=not print_position_confirmed(s['printer_name'],paper) or (adjusted and not calibration_valid(self.project,bid,side))
            removed=[x['name'] for x in self.project['submissions'] if x.get('batch_id')==bid and x.get('excluded')]
            previous_reverse=self._reverse_face(side)
            reverse=self.confirm_print_setup(side,plan,s['printer_name'],paper,removed,needs_first)
            if reverse is None:return
            mode='simplex';confirmed=True
            from core.print_output import spool_plan,remember_driver_order,_face_manifest
            compensate=False
            if isinstance(reverse,tuple):
                reverse,plan,mode,confirmed,*extra=reverse
                compensate=bool(extra and extra[0] and mode=='simplex')
            both=mode!='simplex'
            if both:
                back=self._face_plan(bid,2,require_calibration=False)
                back_xy=offset_for(self.project,bid,2)
                back_cal=saved_calibration(s,2,paper)
            if reverse!=previous_reverse:plan.reverse()
            jobs=self.project.get('print_jobs',[])
            order=[item['student'] for item in plan]
            sent=[j for j in jobs if j['batch_id']==bid and (both or j['side'] in (side,0)) and
                  j['status'] in ('正在发送，勿重复','已发送，待教师确认出纸','发送状态未知，先检查队列','教师确认完成') and
                  j.get('revision')==self.project['revision'] and [a['纸张编号'] for a in j['order']]==order]
            if sent and not messagebox.askyesno('检查是否重复打印','这一面已有同顺序的发送记录。确认已检查队列和原纸，确实要重印？',default='no'):return
            if not both:remember_driver_order(s['printer_name'],compensate)
            outgoing=spool_plan(plan,mode,compensate)
            if reverse!=previous_reverse:
                (self.front_reverse if side==1 else self.back_reverse).set(reverse)
                self.save_print_order()
            if needs_first and confirmed:
                remember_print_position(s['printer_name'],paper)
            if confirmed and not calibration_valid(self.project,bid,side):
                self.project.setdefault('calibrations',{}).setdefault(bid,{})[str(side)]={
                    'revision':self.project['revision'],'paper':paper,
                    'offset':offset_for(self.project,bid,side),
                    'submission':plan[0]['submission']}
            snapshot=self.print_snapshot(bid)
            # Render on the worker, then record the exact PDF on the GUI
            # thread before spooling; no file-picker is involved.
            xy=offset_for(self.project,bid,side);folder=default_print_dir()
            executable,printer=s['print_exe'],s['printer_name']
            correction=saved_calibration(s,side,paper)
            def ready(output):
                (path,manifest,sha),reused=output
                if snapshot!=self.print_snapshot(bid):raise ValueError('审核结果已变化，请重新点击打印')
                job={'id':uuid.uuid4().hex,'batch_id':bid,'side':0 if both else side,'mode':mode,'path':str(path),'order':_face_manifest(plan,side) if compensate else manifest,
                     'pdf_order':manifest,'driver_reverses':compensate,
                     'status':'正在发送，勿重复','revision':self.project['revision'],'sha256':sha,'snapshot':snapshot,**paper_scores.job_fields(plan)}
                self.project.setdefault('print_jobs',[]).append(job);self.last_pdf=str(path);self.checkpoint()
                def done(_):
                    job['status']='已发送，待教师确认出纸';self.checkpoint()
                    messagebox.showinfo('已提交','已提交到打印系统，请核对出纸。')
                    if reused:self.root.after_idle(lambda:self.status.set('已复用已导出的批注 PDF，直接打印'))
                def failed():
                    job['status']='发送状态未知，先检查队列';self.checkpoint()
                def send():
                    try:return print_pdf(executable,printer,path,paper,mode)
                    except Exception as exc:
                        raise ValueError('请先检查打印队列，勿重复发送。可改用「批注 PDF」导出后打印。'
                                         '排查方法见「设置与高级维护 → 设备连接帮助与 AI 适配」。\n'+str(exc)) from exc
                self.worker(send,done,failed)
                self.task_phase='已复用已导出的批注 PDF，直接打印' if reused else '正在发送至打印机'
            def render():
                if both:
                    from core.paper_setup import combine
                    return combine(plan,back,paper,[xy,back_xy],[correction,back_cal],folder,mode)
                return print_artifact(outgoing,side,paper,xy,folder,correction)
            self.worker(render,ready)
            self.task_phase='正在准备该面的批注 PDF'
        except Exception as e:messagebox.showerror('暂不能打印',str(e))

    def print_reframe_dialog(self):
        if self.locked():return
        try:bid=self.selected_batch()
        except ValueError as e:messagebox.showinfo('请选择批次',str(e));return
        from core.print_reframe import (batch_sheets, selected_sheets, fit_print_sheet,
                                        sample_overlay, update_print_frames, print_frames)
        from core.viewer import PageViewer
        project=self.project;paper=self.paper_size()
        batch=next(b for b in project['batches'] if b['id']==bid)
        faces=[side for side in (1,2) if side<=len(project['blank']) and batch_sheets(project,bid,side)]
        if not faces:messagebox.showinfo('不能校准','找不到这个批次的原卷或题目模板。');return
        w=tk.Toplevel(self.root);w.title('用学生原卷重新对齐套印');w.minsize(640,245)
        w.transient(self.root);w.grab_set();w.lift()
        w.protocol('WM_DELETE_WINDOW',lambda:None if self.busy else w.destroy())
        body=dialog_ui.form(w,14)
        ttk.Label(body,text=f"批次：{batch['name']}｜纸张：{paper[0]:g} × {paper[1]:g} mm").pack(anchor='w')
        ttk.Label(body,text='只调整选中原纸的打印位置，已审核的对错和批注保留。\n请用同一次印刷的原卷作样张，保留四边；同一面请只扫一页。不同印次分开设置。',
                  justify='left',wraplength=660).pack(anchor='w',pady=6)
        row=ttk.Frame(body);row.pack(fill='x')
        face=tk.StringVar(value='正面' if faces[0]==1 else '背面')
        ttk.Label(row,text='纸面').pack(side='left')
        pick=ttk.Combobox(row,textvariable=face,values=['正面' if n==1 else '背面' for n in faces],state='readonly',width=7)
        pick.pack(side='left',padx=6)
        nums=tk.StringVar();ttk.Label(row,text='要校准的原纸编号').pack(side='left',padx=(10,0))
        ttk.Entry(row,textvariable=nums,width=27).pack(side='left',padx=6)
        status=tk.StringVar();ttk.Label(body,textvariable=status,wraplength=660,justify='left').pack(anchor='w',pady=8)
        sample_no=tk.StringVar()
        def side():return 1 if face.get()=='正面' else 2
        def numbers_status(_=None):
            available=batch_sheets(project,bid,side());frames=print_frames(project,bid,side())
            trained=[f'{n:03d}' for n,s in available.items() if s['id'] in frames]
            status.set(f'这里填第3步的原纸编号（例如 004-020 或 004,006-020）。本面有 {len(available)} 张可选。\n已校准：'+('、'.join(trained) if trained else '暂无'))
        numbers_status();pick.bind('<<ComboboxSelected>>',numbers_status)
        def commit(s,numbers,frame):
            if self.locked():return
            if self.project is not project or self.paper_size()!=paper:
                raise ValueError('项目或纸型已变化，请关闭后重新开始。')
            prior_frames=copy.deepcopy(project.get('batch_print_frames'))
            prior_cal=copy.deepcopy(project.get('calibrations'))
            update_print_frames(project,bid,s,numbers,frame)
            try:self.checkpoint()
            except OSError:
                for key,prior in (('batch_print_frames',prior_frames),('calibrations',prior_cal)):
                    if prior is None:project.pop(key,None)
                    else:project[key]=prior
                raise
            self.update_print_status();numbers_status()
            self.status.set(f'已更新 {len(numbers)} 张原卷的套印位置，原批改与审核不变。')
        def acquire_sample(mode):
            if self.locked():return
            try:
                s=side();available=batch_sheets(project,bid,s);numbers=selected_sheets(nums.get(),available)
                template=project['blank'][s-1];questions=[q for q in project['questions'] if q['page']==s]
                if mode=='saved':
                    choice=selected_sheets(sample_no.get(),available)
                    if len(choice)!=1 or choice[0] not in numbers:raise ValueError('样张只选一个编号，且应属于这次校准的原纸。')
                    sample=available[choice[0]]
                    read=lambda:[sample['pages'][sample['mapping'].index(s)]]
                elif mode=='file':
                    path=filedialog.askopenfilename(parent=w,filetypes=[('PDF与图片','*.pdf *.png *.jpg *.jpeg')])
                    if not path:return
                    read=lambda:load_pages(path)
                else:
                    settings=self.device_settings()
                    read=lambda:self.scan_pages(settings,paper)
                def job():
                    pages=read()
                    if len(pages)!=1:raise ValueError('只需要一张样卷的这一面；请只扫描或导入一页。')
                    self.events.put(('progress','正在对照题干、括号和表格线，计算这批原纸的套印位置'))
                    frame=fit_print_sheet(template,pages[0],paper,questions)
                    return frame,sample_overlay(template,pages[0],frame)
                def ready(result):
                    frame,image=result
                    viewer=PageViewer(self.root,[image],'样卷套印预览｜蓝色印刷轮廓应沿原卷文字和线条')
                    hint=ttk.Frame(viewer,padding=7);hint.pack(fill='x',side='bottom',before=viewer.can.master)
                    ttk.Label(hint,text=f'核对标题、题干和页底后，应用到选中的 {len(numbers)} 张纸。').pack(side='left')
                    def accept():
                        try:commit(s,numbers,frame)
                        except (ValueError,OSError) as e:messagebox.showerror('未能保存',str(e),parent=viewer);return
                        viewer.close();w.destroy()
                    ttk.Button(hint,text=f'应用校准（{len(numbers)} 张）',command=accept).pack(side='right')
                self.worker(job,ready)
            except (ValueError,OSError) as e:messagebox.showerror('不能校准',str(e),parent=w)
        row=ttk.Frame(body);row.pack(fill='x',pady=5)
        ttk.Button(row,text='扫描一张该班原卷',command=lambda:acquire_sample('scan')).pack(side='left')
        ttk.Button(row,text='导入一页扫描件',command=lambda:acquire_sample('file')).pack(side='left',padx=6)
        row=ttk.Frame(body);row.pack(fill='x',pady=5)
        ttk.Label(row,text='也可沿用已扫描的原卷，样张编号：').pack(side='left')
        ttk.Entry(row,textvariable=sample_no,width=8).pack(side='left',padx=6)
        ttk.Button(row,text='用这张已扫原卷',command=lambda:acquire_sample('saved')).pack(side='left')
        def reset():
            if self.locked():return
            try:
                s=side();numbers=selected_sheets(nums.get(),batch_sheets(project,bid,s))
                commit(s,numbers,None)
            except (ValueError,OSError) as e:messagebox.showerror('不能恢复',str(e),parent=w)
        row=dialog_ui.action_bar(w)
        advanced,_=maintenance_menu(row,[('将选中编号恢复为默认套印',reset)])
        advanced.pack(side='left')
        ttk.Button(row,text='关闭',command=lambda:None if self.busy else w.destroy()).pack(side='right')

    def windows_print_settings(self):
        if is_macos():
            try:open_print_settings()
            except OSError:
                messagebox.showinfo('系统打印设置','请打开：系统设置 → 打印机与扫描仪。')
            return
        if os.name!='nt':
            messagebox.showinfo('Windows 打印设置','请在 Windows 11 中打开：设置 → 蓝牙和设备 → 打印机和扫描仪。')
            return
        try:open_print_settings()
        except OSError:
            messagebox.showinfo('Windows 打印设置','请从开始菜单打开：设置 → 蓝牙和设备 → 打印机和扫描仪。')

    def close_print_calibration(self):
        w=getattr(self,'print_cal_window',None)
        if w is not None and w.winfo_exists():w.destroy()
        self.print_cal_window=None

    def print_calibration_dialog(self):
        if self.locked():return
        w=getattr(self,'print_cal_window',None)
        paper=self.paper_size()
        if w is not None and w.winfo_exists():
            if self.print_cal_context==(id(self.project),paper):
                w.deiconify();w.lift();w.focus_force();return
            self.close_print_calibration()
        # Normal window: can be switched away from independently and carries
        # no modal grab that would prevent recovering the main window.
        w=tk.Toplevel(self.root);w.title('GradeDesk · 打印测试纸 / 套印校准')
        self.print_cal_window=w;self.print_cal_context=(id(self.project),paper)
        w.protocol('WM_DELETE_WINDOW',self.close_print_calibration)
        w.bind('<Escape>',lambda e:self.close_print_calibration())
        body=dialog_ui.form(w,16)
        s=self.settings()
        ttk.Label(body,text=('两张纸分别手写 1、2，按 1→2 进纸。看手写 1 的那张是否印出 A，别按出纸叠放顺序判断。'
                            '\n如果手写 1 印出了 B，请在当前打印机的打印首选项中取消「逆序打印」。'
                            '\n从 PDF 阅读器打印时，也检查阅读器有没有勾选逆序。'),justify='left',wraplength=690).pack(anchor='w')
        row=ttk.Frame(body);row.pack(fill='x',pady=8)
        def check_current():
            if self.print_cal_context!=(id(self.project),self.paper_size()):
                raise ValueError('纸型或项目已变更。请关闭并重新打开本窗口。')
        def probe(direct):
            if self.locked():return
            try:
                check_current()
                device=self.device_settings(s)
                if direct and (not Path(device.get('print_exe','')).is_file() or not device.get('printer_name','').strip()):
                    raise ValueError('请先完成「打印连接设置」')
                path=write_print_probe(paper,default_print_dir())
                if direct:
                    self.worker(lambda:print_pdf(device['print_exe'],device['printer_name'],path,paper),
                                lambda _:messagebox.showinfo('测试任务已提交','核对第1张原纸是否印出A，并量十字中心位置。',parent=w) if w.winfo_exists() else None)
                else:
                    try:open_path(path)
                    except OSError:messagebox.showinfo('测试 PDF',str(path),parent=w)
            except Exception as exc:messagebox.showerror('无法生成测试',str(exc),parent=w)
        ttk.Button(row,text='查看测试 PDF',command=lambda:probe(False)).pack(side='left',padx=(0,8))
        ttk.Button(row,text='直接打印两张测试纸',command=lambda:probe(True)).pack(side='left',padx=(0,8))
        ttk.Button(row,text='打开系统打印设置' if is_macos() else '打开 Windows 打印设置',command=self.windows_print_settings).pack(side='left')
        ttk.Label(body,text=f'正确的十字中心：距左边 {paper[0]/2:g} mm，距顶边分别 {inset(paper[1]):g} 和 {paper[1]-inset(paper[1]):g} mm。\n填实测偏差（实测减目标）：右、下填正数；左、上填负数。\n例如上十字离顶边 {inset(paper[1])-3:g} mm，上方 Y 填 −3。',justify='left').pack(anchor='w')
        selector=ttk.Frame(body);selector.pack(fill='x',pady=6)
        face=tk.StringVar(value='正面')
        select=ttk.Combobox(selector,textvariable=face,values=['正面','背面'],state='readonly',width=8)
        select.pack(side='left')
        values=[tk.StringVar(value='0') for _ in range(4)]
        for text,var in zip(('上方 X','上方 Y','下方 X','下方 Y'),values):
            ttk.Label(selector,text=text).pack(side='left',padx=(8,2))
            ttk.Entry(selector,textvariable=var,width=7).pack(side='left')
        def side():return 1 if face.get()=='正面' else 2
        def populate(_=None):
            for var,v in zip(values,saved_calibration(self.device_settings(s),side(),paper) or [0]*4):var.set(f'{v:g}')
        def save(reset=False):
            if self.locked():return
            try:
                check_current()
                current=s.setdefault('print_geometry',{})
                if reset:current.pop(str(side()),None)
                else:current[str(side())]={'paper':paper,'printer':self.device_settings(s).get('printer_name',''),
                                          'shifts':output_calibration(*(v.get() for v in values),paper)}
                for faces in self.project.get('calibrations',{}).values():faces.pop(str(side()),None)
                self.checkpoint();populate();self.update_print_status()
                self.status.set('已保存打印校准；不改变扫描审核图和逐题判分。')
            except ValueError as exc:messagebox.showerror('无法保存',str(exc),parent=w)
        select.bind('<<ComboboxSelected>>',populate);populate()
        row=dialog_ui.action_bar(w)
        ttk.Button(row,text='保存此面校准',style='Primary.TButton',command=save).pack(side='left',padx=(0,8))
        ttk.Button(row,text='清除此面手动校准',command=lambda:save(True)).pack(side='left')
        ttk.Button(row,text='关闭',command=self.close_print_calibration).pack(side='right')

    def confirm_print(self):
        if self.locked():return
        jobs=self.project.get('print_jobs',[])
        if not jobs:return
        try:bid=self.selected_batch()
        except ValueError:return
        job=next((j for j in reversed(jobs) if j['batch_id']==bid and j['status'] in
                  ('已发送，待教师确认出纸','发送状态未知，先检查队列')),None)
        if not job:return
        if job.get('stale') or job.get('id') in paper_scores.outdated_jobs(self.project, [job]):
            messagebox.showwarning('记录已过期',job.get('stale_reason') or paper_scores.CHANGED)
            return
        if messagebox.askyesno('确认实际完成','确认最近导出的这一面的全部纸张已实际打印完成？卡纸或漏页请选择否。'):
            job['status']='教师确认完成';self.checkpoint();self.status.set('已记录该面打印完成')
    def export_stats(self):
        try:
            bid=self.selected_batch();runs=latest_runs(self.project,bid);total=sum(s.get('batch_id')==bid and not s.get('excluded') for s in self.project['submissions']);rows=[]
            for q in self.project['questions']:
                rs=[r for run in runs.values() for r in run['results'] if r['id']==q['id']]
                valid=[r for r in rs if r['verdict'] in DECIDED and not output_issue(r)]
                correct=sum(r['verdict']=='correct' for r in valid)
                partial=sum(r['verdict']=='partial' for r in valid)
                credit=sum(map(score,valid))
                rows.append([q['id'],q['label'],len(valid),correct,len(valid)-correct-partial,total-len(valid),f'{credit/len(valid):.1%}' if valid else '未审核',partial])
            path=filedialog.asksaveasfilename(defaultextension='.csv',initialfile='本批次逐题统计.csv')
            if path:
                with open(path,'w',encoding='utf-8-sig',newline='') as fp:w=csv.writer(fp);w.writerow(['题号ID','题号','已审核人数','正确','错误','待审核或未完成','正确率（已审核，半对计半分）','半对']);w.writerows(rows)
        except Exception as e:messagebox.showerror('无法导出',str(e))

    def export_project_stats(self):
        if self.locked():return
        from core.project_stats import project_statistics,write_project_csv
        try:
            stats=project_statistics(self.project)
            if not stats['papers']:raise ValueError('当前项目还没有学生作业。')
            path=filedialog.asksaveasfilename(defaultextension='.csv',initialfile='整份试题汇总.csv',filetypes=[('Excel 可打开的 CSV','*.csv')])
            if path:
                write_project_csv(path,stats)
                self.status.set(f'已导出整份试题汇总：{stats["batches"]} 批 · {stats["papers"]} 份作业。')
        except (ValueError,OSError) as e:messagebox.showerror('无法导出整份汇总',str(e))

    def close_stat_sheet(self):
        win=getattr(self,'stat_sheet_window',None)
        if win is not None and win.winfo_exists():win.destroy()
        self.stat_sheet_window=None
        self.stat_sheet_refresh=None

    def stat_sheet_dialog(self):
        win=getattr(self,'stat_sheet_window',None)
        if win is not None and win.winfo_exists():
            if getattr(self,'stat_sheet_refresh',None):self.stat_sheet_refresh()
            win.deiconify();win.lift();win.focus_set();return
        if self.locked():return
        from tkinter import colorchooser
        from core.stat_sheet import ANSWER_COLOR,SUMMARY_COLOR,ReportOptions,saved_rate_color,write_report
        from core.project_stats import (ALL_BATCHES,project_statistics,percentage,report_batches,save_stat_group,
                                        write_project_csv,attendance_summary)
        try:stats=project_statistics(self.project)
        except ValueError as e:messagebox.showinfo('讲评卷',str(e));return
        if not self.project['blank']:messagebox.showinfo('讲评卷','请先导入空白试题模板。');return
        project=self.project
        win=tk.Toplevel(self.root);self.stat_sheet_window=win;win.title('GradeDesk · 分组统计与讲评卷')
        # Modeless, independent top-level: hiding this window must never
        # take the application or its mouse/keyboard input hostage.
        win.protocol('WM_DELETE_WINDOW',self.close_stat_sheet)
        win.bind('<Escape>',lambda _e:self.close_stat_sheet())
        body=dialog_ui.form(win,14)
        overview=tk.StringVar()
        ttk.Label(body,textvariable=overview,justify='left',wraplength=770).pack(anchor='w',pady=(0,8))
        before=self.settings().get('stat_sheet',{})
        group_settings=self.settings().setdefault('stat_groups',{})
        batches=[]
        def select_list(frame,title,wide=28):
            panel=ttk.Frame(frame);panel.pack(side='left',padx=(0,9),fill='both',expand=True)
            ttk.Label(panel,text=title).pack(anchor='w')
            scroll=ttk.Scrollbar(panel);scroll.pack(side='right',fill='y')
            widget=tk.Listbox(panel,height=4,width=wide,selectmode=tk.MULTIPLE,exportselection=False,yscrollcommand=scroll.set)
            widget.pack(side='left',fill='both',expand=True);scroll.configure(command=widget.yview)
            return widget
        frame=ttk.LabelFrame(body,text='把同一班的扫描批次合并',padding=7);frame.pack(fill='x',pady=(0,7))
        batch_pick=select_list(frame,'勾选扫描批次',38)
        edit=ttk.Frame(frame);edit.pack(side='left',fill='x',expand=True)
        name=tk.StringVar()
        ttk.Label(edit,text='汇总名称（例如 六年级 1 班）').pack(anchor='w')
        ttk.Entry(edit,textvariable=name,width=23).pack(fill='x',pady=(2,4))
        edit_buttons=ttk.Frame(edit);edit_buttons.pack(fill='x')
        ranges=ttk.LabelFrame(body,text='讲评卷的统计范围与打印位置（可多选汇总）',padding=7);ranges.pack(fill='x',pady=(0,7))
        in_row=ttk.Frame(ranges);in_row.pack(side='left',anchor='n',padx=(0,9))
        ttk.Label(in_row,text='每题正确率取自').pack(anchor='w')
        scope=tk.StringVar(value=before.get('rate_scope',ALL_BATCHES))
        scope_menu=ttk.Combobox(in_row,textvariable=scope,state='readonly',width=22);scope_menu.pack(fill='x',pady=2)
        buckets={'left':select_list(ranges,'印在左上角'),'right':select_list(ranges,'印在右上角')}
        group_names=[]
        def get_stats(key):
            return project_statistics(project,None if key==ALL_BATCHES else group_settings[key],key)
        def update_overview(_e=None):
            try:current=get_stats(scope.get())
            except ValueError as exc:overview.set(str(exc));return
            overview.set(f'{current["name"]}｜{current["batches"]} 批，{current["papers"]} 份；整卷已审核 {current["complete"]} 份，'
                         f'待完成 {current["pending"]} 份，平均正确率 {percentage(current["mean_rate"])}。')
        def selected_corners():
            return {side:[group_names[i] for i in picker.curselection()] for side,picker in buckets.items()}
        def load_groups(selected):
            group_names[:]=[ALL_BATCHES,*group_settings]
            scope_menu.configure(values=group_names)
            if scope.get() not in group_names:scope.set(ALL_BATCHES)
            for side,picker in buckets.items():
                picker.delete(0,'end')
                for i,key in enumerate(group_names):
                    picker.insert('end',key)
                    if key in selected.get(side,[]):picker.selection_set(i)
            update_overview()
        load_groups(before.get('corner_groups',{before.get('corner','right'):[ALL_BATCHES]}))
        def refresh_batches():
            new=list(report_batches(project).items())
            if new!=batches:
                keys={batches[i][0] for i in batch_pick.curselection()}
                batches[:]=new;batch_pick.delete(0,'end')
                for i,(key,label) in enumerate(batches):
                    batch_pick.insert('end',label)
                    if key in keys:batch_pick.selection_set(i)
            update_overview()
        self.stat_sheet_refresh=refresh_batches;refresh_batches()
        scope_menu.bind('<<ComboboxSelected>>',update_overview)
        def save_group():
            if self.locked():return
            try:
                chosen=selected_corners()
                key=save_stat_group(group_settings,name.get(),[batches[i][0] for i in batch_pick.curselection()])
                name.set(key);scope.set(key)
                if self.path:self.checkpoint()
                load_groups(chosen)
            except (ValueError,OSError) as e:messagebox.showerror('无法保存分组',str(e),parent=win)
        def load_group():
            key=scope.get()
            if key in group_settings:
                name.set(key);batch_pick.selection_clear(0,'end')
                for i,(batch,_) in enumerate(batches):
                    if batch in group_settings[key]:batch_pick.selection_set(i)
        def delete_group():
            if self.locked():return
            key=scope.get()
            if key==ALL_BATCHES:return
            chosen=selected_corners();del group_settings[key]
            load_groups(chosen)
            if self.path:self.checkpoint()
        for label,cmd in [('保存并查看',save_group),('载入所选组',load_group),('删除所选组',delete_group),('刷新批次',refresh_batches)]:
            ttk.Button(edit_buttons,text=label,command=cmd).pack(side='left',padx=(0,4))
        def export_group():
            if self.locked():return
            try:current=get_stats(scope.get())
            except ValueError as exc:messagebox.showerror('无法导出',str(exc),parent=win);return
            path=filedialog.asksaveasfilename(parent=win,defaultextension='.csv',initialfile='分组逐题统计.csv',filetypes=[('Excel 可打开的 CSV','*.csv')])
            if path:
                try:write_project_csv(path,current);overview.set(f'已导出「{current["name"]}」：{current["papers"]} 份。')
                except OSError as e:messagebox.showerror('无法导出',str(e),parent=win)
        ttk.Button(in_row,text='导出所选统计 CSV',command=export_group).pack(anchor='w',pady=2)
        show=[tk.BooleanVar(value=before.get(k,True)) for k in ('answers','rates','summary')]
        show_choices=tk.BooleanVar(value=before.get('show_choices',False))
        show_attendance=tk.BooleanVar(value=before.get('show_attendance',True))
        answer_color=tk.StringVar(value=before.get('answer_color',ANSWER_COLOR))
        rate_color=tk.StringVar(value=saved_rate_color(before))
        summary_color=tk.StringVar(value=before.get('summary_color',SUMMARY_COLOR))
        checks=ttk.Frame(body);checks.pack(fill='x')
        for var,label in zip(show,('打印标准答案','打印每题正确率','打印平均分与成绩分布')):
            ttk.Checkbutton(checks,text=label,variable=var).pack(side='left',padx=(0,14))
        ttk.Checkbutton(checks,text='附未交名单',variable=show_attendance).pack(side='left')
        ttk.Checkbutton(body,text='在选项前或上方印人数',variable=show_choices).pack(anchor='w')
        colors=ttk.Frame(body);colors.pack(fill='x',pady=8)
        def pick(var,swatch):
            _,value=colorchooser.askcolor(color=var.get(),parent=win,title='选择打印颜色')
            if value:var.set(value);swatch.configure(background=value)
        for label,var in (('答案颜色',answer_color),('正确率颜色',rate_color),('汇总颜色',summary_color)):
            swatch=tk.Label(colors,background=var.get(),width=3,relief='solid',borderwidth=1,cursor='hand2')
            ttk.Button(colors,text=label,command=lambda v=var,s=swatch:pick(v,s)).pack(side='left')
            swatch.pack(side='left',padx=(4,14))
            swatch.bind('<Button-1>',lambda _event,v=var,s=swatch:pick(v,s))
        settings=ttk.Frame(body);settings.pack(fill='x')
        ttk.Label(settings,text='纸张按空白原卷尺寸 · 100% 打印').pack(side='left',padx=(9,0))
        blank_path=tk.StringVar()
        bg=ttk.Frame(body);bg.pack(fill='x',pady=(10,4))
        def choose_background():
            path=filedialog.askopenfilename(parent=win,filetypes=[('空白试题 PDF 或图片','*.pdf *.png *.jpg *.jpeg')])
            if path:blank_path.set(path)
        ttk.Button(bg,text='另选空白试题底图…',command=choose_background).pack(side='left')
        ttk.Label(bg,textvariable=blank_path,wraplength=455).pack(side='left',padx=4)
        ttk.Label(body,text='默认使用原模板。若原稿已手写填答，请另选干净底图。图片没有原始纸张信息时，沿用项目纸型；放不下的内容列在末尾附表。',
                  wraplength=620,justify='left').pack(anchor='w',pady=(0,8))
        result=tk.StringVar(value='只打印一份讲评卷，请在打印机里放白纸。')
        ttk.Label(body,textvariable=result,wraplength=620).pack(anchor='w',pady=(0,8))
        def action(mode):
            if self.locked():return
            if self.project is not project:
                self.close_stat_sheet();return
            s=self.settings()
            try:
                options=ReportOptions(*(v.get() for v in show),answer_color.get().strip(),rate_color.get().strip(),
                                      'right',summary_color.get().strip(),attendance=show_attendance.get(),choices=show_choices.get())
                selected=selected_corners()
                if options.summary and not any(selected.values()):
                    raise ValueError('已勾选打印成绩分布，请在左上角或右上角列表中选至少一个汇总。')
                scope_name=scope.get();stats=get_stats(scope_name)
                if show_attendance.get():
                    stats['attendance']=attendance_summary(project,self.class_register.list(include_archived=True),
                                       None if scope_name==ALL_BATCHES else group_settings[scope_name])
                if options.attendance and not stats.get('attendance') and not (options.answers or options.rates or options.summary or options.choices):
                    raise ValueError('所选范围没有班级名单，无法统计未交。')
                summaries={side:[get_stats(key) for key in keys] for side,keys in selected.items()} if options.summary else {}
                paper=self.paper_size()
                templates=self.project['blank'];background=blank_path.get() or None
                device=self.device_settings(s)
                exe,printer=device.get('print_exe',''),device.get('printer_name','')
                if mode=='print' and (not Path(exe).is_file() or not printer.strip()):
                    msg='先关闭本窗口，在第5步「打印连接设置」选择本机 macOS 打印机。' if is_macos() else '先关闭本窗口，在第5步「打印连接设置」选择 SumatraPDF 和 Windows 打印机。'
                    messagebox.showinfo('先设置打印机',msg,parent=win);return
                if mode=='export':
                    dest=filedialog.asksaveasfilename(parent=win,defaultextension='.pdf',initialfile='整份试题讲评卷.pdf',filetypes=[('PDF','*.pdf')])
                    if not dest:return
                    path=Path(dest)
                else:
                    folder=default_print_dir();folder.mkdir(parents=True,exist_ok=True)
                    path=folder/f'GradeDesk_讲评卷_{uuid.uuid4().hex[:8]}.pdf'
                s['stat_sheet']={**vars(options),'rate_color_schema':1,'rate_scope':scope_name,'corner_groups':selected,
                                 'show_choices':show_choices.get(),'show_attendance':show_attendance.get()}
                if self.path:self.checkpoint()
                result.set('正在排版，通常只需要几秒…')
                def job():
                    detail=write_report(path,templates,stats,paper,options,background,summaries)
                    if mode=='print':
                        size=detail['paper']
                        if size is None:raise ValueError('本讲评卷各页纸张尺寸不同。请导出 PDF，按原始纸型分开打印。')
                        standard=next((v for v in ((195,270),(210,297)) if max(abs(a-b) for a,b in zip(v,size))<.08),size)
                        print_pdf(exe,printer,path,standard)
                    return detail
                def ready(detail):
                    if not win.winfo_exists():return
                    summary=f'{detail["pages"]} 页 · '+(f'{detail["appendix"]} 道题的部分内容在附表。' if detail['appendix'] else '没有附表。')
                    if detail.get('choice_skipped'):summary+=f" {detail['choice_skipped']} 道题没有合适的选项标注位置，已略过人数。"
                    if detail['paper']:summary+=f' 原卷纸型：{detail["paper"][0]:g} × {detail["paper"][1]:g} mm。'
                    result.set(('已提交到打印机。' if mode=='print' else '已生成。')+summary)
                    if mode=='preview':
                        try:open_path(path)
                        except OSError:messagebox.showinfo('预览PDF',str(path),parent=win)
                def failed(error):
                    if win.winfo_exists():result.set('未完成：'+error)
                self.worker(job,ready,on_error=failed)
            except (ValueError,OSError,sqlite3.Error) as e:messagebox.showerror('讲评卷未完成',str(e),parent=win)
        tools=dialog_ui.action_bar(win)
        for label,mode in [('预览 PDF','preview'),('导出 PDF','export'),('直接打印讲评卷','print')]:
            ttk.Button(tools,text=label,style='Primary.TButton' if mode=='preview' else 'TButton',command=lambda m=mode:action(m)).pack(side='left',padx=(0,8))
        ttk.Button(tools,text='关闭',command=self.close_stat_sheet).pack(side='right')

    def print_snapshot(self,bid):
        runs={index:{key:run.get(key) for key in ('results','registrations','coordinate_space','revision')}
              for index,run in latest_runs(self.project,bid).items()}
        data={'runs':runs,'marks':mark_options(getattr(self,'mark_options',None)),'settings':self.device_settings(),'revision':self.project['revision'],'submissions':[(i,s.get('excluded',False)) for i,s in enumerate(self.project['submissions']) if s.get('batch_id')==bid],'calibration':self.project.get('calibrations',{}).get(bid),'paper_frames':self.project.get('batch_print_frames',{}).get(bid)}
        if paper_scores.settings(self.project)['enabled']:
            data['paper_stamps'] = {i:stamp for i,stamp in paper_scores.stamps(self.project).items() if i in runs}
        return hashlib.sha256(json.dumps(data,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    def printer_setup(self):
        if self.locked():return
        settings=self.device_settings()
        if is_macos():
            exe=shutil.which('lp') or '/usr/bin/lp'
            if not Path(exe).is_file():
                messagebox.showerror('打印设备配置','未找到 macOS 系统打印命令 lp。可导出批注 PDF 后用「预览」按 100% 打印。');return
            from core.discovery import detect
            _,detected=detect('')
            hint='填写 macOS 打印队列名称（终端运行 lpstat -e 可查看）。此连接供本机所有项目使用。'
            if detected:
                hint+='\n已检测到：'+'、'.join(n for n,_ in detected[:6])
            default_name=settings.get('printer_name','') or (detected[0][0] if detected else '')
            name=simpledialog.askstring('打印机名称',hint,initialvalue=default_name)
            if not name or not name.strip():return
            try:self.local_preferences.save_devices(dict(print_exe=exe,printer_name=name))
            except OSError as exc:messagebox.showerror('无法保存到本机',str(exc));return
            self.status.set('已保存本机 macOS 打印连接，新项目将沿用。')
            return
        prior=Path(settings.get('print_exe',''))
        browse=dict(initialdir=prior.parent,initialfile=prior.name) if prior.is_file() else {}
        exe=filedialog.askopenfilename(title='选择本机 SumatraPDF.exe',filetypes=[('程序','*.exe')],**browse)
        if not exe:return
        name=simpledialog.askstring('打印机名称','填写 Windows 设置中的完整打印机名称。此连接供本机所有项目使用。',
                                   initialvalue=settings.get('printer_name',''))
        if not name or not name.strip():return
        if not Path(exe).is_file():
            messagebox.showerror('打印设备配置','找不到所选的 SumatraPDF.exe。');return
        try:self.local_preferences.save_devices(dict(print_exe=exe,printer_name=name))
        except OSError as exc:messagebox.showerror('无法保存到本机',str(exc));return
        self.status.set('已保存本机打印连接，新项目将沿用。')
