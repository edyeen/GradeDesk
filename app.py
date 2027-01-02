from core import dialog_ui
from core.subjects import hint as subject_hint
import sqlite3
import base64, copy, io, json, os, queue, sys, threading, tkinter as tk
from pathlib import Path
from tkinter import ttk, filedialog, messagebox
from PIL import Image, ImageTk
from core.engine import *
from core.review import ReviewPane
from core.workflow import Workflow, classic_output_rows
from core.batching import offset_for
from core.viewer import PageViewer
from core.layout import seed_layout
from core.dual_review import SCOPES, validate_connection, endpoint_identity
from core.check_style import install_check_style
from core.classrooms import ClassRegister, register_path
from core.image_store import ImageAssetError, image_pil
from core.project_store import (clear_draft,has_content,load_project,new_project,project_id,write_project,
                                clear_review_edits_if_matches,clear_merged_review_edits,verify_review_snapshot,
                                review_file_signature,review_sidecar_signature)
from core.grading_ui import action_menu
from core import theme
from core.device_help import show as device_help
from core.app_shell import AppShell
from core.app_state import new_assignment_path, working_class_index
from core.local_preferences import LocalPreferences, apply_models, capture_models
from core.cloud_ocr import OCR_MODELS,OCR_URL
from core.grading_modes import MODE_LABELS, MODE_HELP, FLASH_URL, RELAY_URL, OFFICIAL, connections as mode_connections
from core.version import APP_TITLE

ROOT=Path(getattr(sys,'_MEIPASS',Path(__file__).resolve().parent))
def _read_snapshot(path,notices):
 baseline=review_file_signature(path)
 sidecar=review_sidecar_signature(path)
 return load_project(path,review_notice=notices.append),baseline,sidecar


class App(Workflow):
 def __init__(self,root):
  self.root=root;root.title(APP_TITLE)
  dpi=root.winfo_fpixels('1i')
  width=min(theme.dpi_pixels(1380,dpi),root.winfo_screenwidth()-36)
  height=min(theme.dpi_pixels(900,dpi),root.winfo_screenheight()-82)
  root.geometry(f'{width}x{height}');root.minsize(min(width,1080),min(height,610))
  theme.install_theme(root)
  install_check_style(root)
  self.project=new_project()
  self.class_register=ClassRegister(register_path())
  self.local_preferences=LocalPreferences(self.class_register.path.with_name('local_preferences.json'))
  self.autosave_path=self.class_register.path.with_name('autosave.gradedesk.json')
  self.workspace_folder=self.class_register.path.with_name('作业')
  self.path=None;self.busy=False;self.scan_busy=False;self.answer_task=False;self.grading_task=False;self.events=queue.Queue();self.current_run=None
  self.scan_progress=tk.StringVar(value='扫描与导入就绪')
  self.review_run_indices=[]
  self.connections={};self.keys={};self.provider=tk.StringVar(value=list(PROVIDERS)[0]);self.url=tk.StringVar(value=PROVIDERS[self.provider.get()][0]);self.model=tk.StringVar(value=PROVIDERS[self.provider.get()][1]);self.key=tk.StringVar()
  review_preset='Doubao Seed 2.0 mini'
  self.dual_enabled=tk.BooleanVar(value=False);self.dual_scope=tk.StringVar(value=SCOPES['issues'])
  self.rev_provider=tk.StringVar(value=review_preset);self.rev_url=tk.StringVar(value=PROVIDERS[review_preset][0])
  self.rev_model=tk.StringVar(value=PROVIDERS[review_preset][1]);self.rev_key=tk.StringVar()
  self.rev_output=tk.StringVar(value='自动');self.rev_stream=tk.BooleanVar(value=True)
  self.ocr_enabled=tk.BooleanVar(value=False);self.ocr_model=tk.StringVar(value=OCR_MODELS[0])
  self.ocr_url=tk.StringVar(value=OCR_URL);self.ocr_key=tk.StringVar()
  self.grading_mode=tk.StringVar(value='fast');self.legacy_grade=tk.BooleanVar(value=False)
  self.mode_flash_key=tk.StringVar();self.mode_relay_key=tk.StringVar();self.mode_relay_url=tk.StringVar(value=RELAY_URL)
  self.mode_connection=tk.StringVar(value=OFFICIAL)
  from core.grading_modes import route_choices,AUTO_ROUTE
  saved=self.local_preferences.grade_routes()
  self.grade_routes={k:v for k,v in saved.items() if k in ('stage0','stage1','stage2') and isinstance(v,str)}
  self.review_connections={};self.last_review_provider=review_preset
  self.call_limit=tk.StringVar(value='自动');self.token_limit=tk.StringVar(value='5000000')
  self.parallel_limit=tk.StringVar(value='自动')
  self.status=tk.StringVar(value='就绪')
  self.timeout_seconds=tk.StringVar(value='600');self.max_output_tokens=tk.StringVar(value='自动');self.qwen_stream=tk.BooleanVar(value=True)
  self.lastprovider=self.provider.get()
  try:apply_models(self,self.local_preferences.load_models(),PROVIDERS)
  except ValueError as exc:self.status.set(str(exc))
  from core.equipment import preferences
  self.equipment=preferences(self.local_preferences)
  self.mark_options=self.local_preferences.marks()
  self.shell=AppShell(self,ROOT/'assets')
  self.tabs=self.shell.tabs
  for name in ('provider','url','model','key','mode_flash_key','mode_relay_url','mode_relay_key','mode_connection',
               'grading_mode','legacy_grade','dual_enabled','rev_provider','rev_url','rev_model','rev_key','rev_output',
               'ocr_enabled','ocr_url','ocr_model','ocr_key','call_limit','token_limit','timeout_seconds','max_output_tokens'):
   getattr(self,name).trace_add('write',self.shell.refresh_connection)
  self.shell.refresh_connection()
  self.setup_tab();self.answer_tab();self.student_tab();self.review_tab();self.print_tab();self.compare_tab()
  self.tabs.bind('<<NotebookTabChanged>>',self.step_changed)
  from core.platform_utils import bind_undo
  bind_undo(root,self.review_undo_shortcut)
  self.refresh()
  root.report_callback_exception=self.ui_error;root.protocol('WM_DELETE_WINDOW',self.close);self.poll_id=root.after(100,self.poll)
  root.after_idle(self.inherit_recent_devices)
  root.after_idle(self.recover_draft)
  if self.local_preferences.equipment() is None:root.after_idle(self.equipment_dialog)
 def equipment_dialog(self):
  from core.equipment import show
  if not self.locked():show(self)
 def inherit_recent_devices(self):
  try:self.local_preferences.inherit_recent_devices(self.shell.recent_path)
  except (OSError,ValueError):self.status.set('读取旧项目的设备设置失败，可打开已配置的旧项目重试。')
 def finish_model_settings(self,window):
  try:self.local_preferences.save_models(capture_models(self))
  except (OSError,ValueError) as exc:
   messagebox.showerror('无法保存到本机',str(exc),parent=window)
   return
  self.status.set('已保存本机模型连接，新项目将沿用。')
  window.destroy()
 def mark_settings(self):
  if self.locked():return
  from core.mark_settings import show
  show(self)
 def maintenance_actions(self):
  return [
   ('新建项目',self.new),('批改连接…',self.grading_connection_settings),('建卷与高级模型…',self.model_settings),
   ('模型对照、调用记录与诊断…',self.show_comparison),
   ('测试当前批改方式…',lambda:self.test_model_pair(guided=True)),('测试手动模型组合…',self.test_model_pair),
   ('设备与纸张…',self.equipment_dialog),('扫描设备与 NAPS2…',self.device_setup),('打印连接…',self.printer_setup),
   ('批改符号…',self.mark_settings),
   ('设备连接帮助与 AI 适配…',lambda:device_help(self.root)),
   ('题框维护…',self.template_editor),('套印位置维护…',self.print_reframe_dialog),
   ('可选卷面遮罩…',self.privacy_settings),('使用说明',self.help)]
 def model_is_configured(self):
  try:self.grade_connections(base_config=self.connection_fields())
  except (ValueError,TypeError):return False
  return True
 def open_model_indicator(self):
  if self.legacy_grade.get():self.model_settings()
  else:self.grading_connection_settings()
 def review_undo_shortcut(self,event):
  if self.tabs.index('current')==3 and event.widget is not self.reviewpane.trans:
   return self.reviewpane.undo_key(event)
 def step_changed(self,event):
  if self.shell.home:return
  self.shell.refresh_navigation()
  step=self.tabs.index('current')
  if step==3:self.reviewpane.can.focus_set()
  if step==4:self.update_print_status()
 def active_classes(self):
  try:return self.class_register.list()
  except (OSError,sqlite3.Error,ValueError):return []

 def start_assignment(self):
  if self.locked() or not self.save_before_replacing():return
  classes=self.active_classes()
  index=working_class_index(classes,self.local_preferences.working_class_id())
  data=new_project()
  if hasattr(self,'equipment'):
   data['settings']={'paper':self.equipment['paper'][:],'printer_offset':[0,0],'batch_offsets':{}}
  data['workspace_class_id']=classes[index-1]['id'] if index else ''
  self.load_into_app(data,None)
  if hasattr(self,"refresh_subject"):self.refresh_subject(True)
  self.shell.activate(0)

 def open_classrooms(self):
  if self.locked():return
  from core.classroom_ui import ClassroomWindow
  window=getattr(self,'classroom_window',None)
  if window and window.winfo_exists():window.lift();return
  self.classroom_window=ClassroomWindow(self)
 def grading_connection_settings(self):
  from core.grading_ui import show_connections
  if not self.locked():show_connections(self)
 def model_settings(self):
  from core.grading_ui import KeyEntries
  if self.locked():return
  win=getattr(self,'model_window',None)
  if win and win.winfo_exists():win.lift();return
  win=tk.Toplevel(self.root);self.model_window=win;win.title('模型与 API 设置');win.transient(self.root)
  panel=dialog_ui.form(win)
  api=ttk.LabelFrame(panel,text='批改模型（也用于生成参考答案）｜本机加密保存',padding=8);api.pack(fill='x',padx=8)
  for col,label in enumerate(('服务商 / 自定义','HTTPS API 地址','模型 ID')):
   ttk.Label(api,text=label).grid(row=0,column=col,sticky='w')
  cb=ttk.Combobox(api,textvariable=self.provider,values=list(PROVIDERS),state='readonly',width=23);cb.grid(row=1,column=0);cb.bind('<<ComboboxSelected>>',self.change_provider)
  ttk.Entry(api,textvariable=self.url,width=61).grid(row=1,column=1,padx=4);ttk.Entry(api,textvariable=self.model,width=23).grid(row=1,column=2)
  ttk.Label(api,text='批改 API Key').grid(row=2,column=0,sticky='w');KeyEntries(api,self.key,test_key=lambda key,report:self.test_single_key('main',key,report)).grid(row=2,column=1,pady=5,sticky='ew')
  ttk.Button(api,text='测试批改模型连接',command=self.test_api).grid(row=2,column=2)
  audit=ttk.LabelFrame(panel,text='审核模型（需支持图片识别；地址、模型 ID、密钥独立设置）',padding=8);audit.pack(fill='x',padx=8,pady=6)
  ttk.Checkbutton(audit,text='启用双模型验证',variable=self.dual_enabled).grid(row=0,column=0,sticky='w')
  ttk.Combobox(audit,textvariable=self.dual_scope,values=list(SCOPES.values()),state='readonly',width=24).grid(row=0,column=1,sticky='w',pady=(0,5))
  ttk.Label(audit,text='服务商 / 自定义').grid(row=1,column=0,sticky='w');ttk.Label(audit,text='HTTPS API 地址').grid(row=1,column=1,sticky='w')
  ttk.Label(audit,text='模型 ID').grid(row=1,column=2,sticky='w')
  cb2=ttk.Combobox(audit,textvariable=self.rev_provider,values=list(PROVIDERS),state='readonly',width=23);cb2.grid(row=2,column=0)
  cb2.bind('<<ComboboxSelected>>',self.change_review_provider)
  ttk.Entry(audit,textvariable=self.rev_url,width=61).grid(row=2,column=1,padx=4)
  ttk.Entry(audit,textvariable=self.rev_model,width=23).grid(row=2,column=2)
  ttk.Label(audit,text='审核 API Key').grid(row=3,column=0,sticky='w')
  KeyEntries(audit,self.rev_key,test_key=lambda key,report:self.test_single_key('review',key,report)).grid(row=3,column=1,pady=5,sticky='ew')
  ttk.Button(audit,text='测试审核模型读图',command=self.test_review_api).grid(row=3,column=2)
  ttk.Label(audit,text='审核输出上限').grid(row=4,column=0,sticky='w')
  review_opts=ttk.Frame(audit);review_opts.grid(row=4,column=1,sticky='w')
  ttk.Entry(review_opts,textvariable=self.rev_output,width=8).pack(side='left')
  ttk.Checkbutton(review_opts,text='审核端使用流式（仅千问）',variable=self.rev_stream).pack(side='left',padx=6)
  ocr=ttk.LabelFrame(panel,text='手写 OCR（可选；单模型模式的短答复读）',padding=8);ocr.pack(fill='x',padx=8,pady=6)
  ttk.Checkbutton(ocr,text='启用 OCR 复读',variable=self.ocr_enabled).grid(row=0,column=0,sticky='w')
  ttk.Combobox(ocr,textvariable=self.ocr_model,values=OCR_MODELS,state='readonly',width=21).grid(row=1,column=0)
  ttk.Entry(ocr,textvariable=self.ocr_url,width=61).grid(row=1,column=1,padx=4)
  ttk.Label(ocr,text='OCR API Key').grid(row=2,column=0,sticky='w')
  KeyEntries(ocr,self.ocr_key,test_key=lambda key,report:self.test_single_key('ocr',key,report)).grid(row=2,column=1,pady=4,sticky='ew')
  ttk.Button(ocr,text='测试 OCR 读图',command=lambda:self.test_review_api(ocr=True)).grid(row=2,column=2)
  ttk.Label(ocr,text='OCR 只转录小图，其余仍用批改模型；开启双模型时由第二模型独立复判。百炼地址可换成控制台的业务空间专属地址。',wraplength=750).grid(row=3,column=0,columnspan=3,sticky='w')
  limits=ttk.Frame(panel,padding=4);limits.pack(fill='x');ttk.Label(limits,text='本次任务最多请求').pack(side='left');ttk.Entry(limits,textvariable=self.call_limit,width=6).pack(side='left');ttk.Label(limits,text='次；累计token停止线').pack(side='left');ttk.Entry(limits,textvariable=self.token_limit,width=10).pack(side='left');ttk.Label(limits,text='（批量安全停止线，可手动调低；不是模型单次输出上限）').pack(side='left')
  ttk.Label(limits,text='请求等待秒数').pack(side='left');ttk.Entry(limits,textvariable=self.timeout_seconds,width=5).pack(side='left')
  ttk.Button(limits,text='清除请求缓存',command=self.clear_request_cache).pack(side='right')
  extra=ttk.Frame(panel,padding=4);extra.pack(fill='x')
  ttk.Label(extra,text='高级：输出上限').pack(side='left');ttk.Entry(extra,textvariable=self.max_output_tokens,width=7).pack(side='left')
  ttk.Label(extra,text='并发上限（自动 / 1–64）').pack(side='left',padx=(10,4))
  ttk.Entry(extra,textvariable=self.parallel_limit,width=6).pack(side='left')
  ttk.Checkbutton(extra,text='千问流式接收（显示返回进度）',variable=self.qwen_stream).pack(side='left',padx=10)
  ttk.Label(extra,text='保持“自动”即可；千问启用JSON模式，豆包默认关闭深度思考以减少无谓token。').pack(side='left')
  ttk.Checkbutton(panel,text='使用高级设置中的手动模型组合',variable=self.legacy_grade).pack(anchor='w',padx=10)
  finish=lambda:self.finish_model_settings(win)
  win.protocol('WM_DELETE_WINDOW',finish)
  ttk.Button(dialog_ui.action_bar(win),text='保存到本机',command=finish).pack(anchor='e',padx=10,pady=8)
 def locked(self,*,batch_scan=False,allow_grading=False):
  if self.scan_busy or (self.busy and not (batch_scan and self.answer_task) and not (allow_grading and getattr(self,'grading_task',False))):
   messagebox.showinfo('正在处理','请等待当前操作完成。');return True
  return False
 def connection_fields(self):
  limit=self.call_limit.get().strip()
  automatic=limit in ('','自动')
  calls=500 if automatic else int(limit)
  parallel=self.parallel_limit.get().strip()
  parallel_limit=0 if parallel in ('','自动') else int(parallel)
  if not 0<=parallel_limit<=64:raise ValueError('并发数请填自动或 1–64。')
  tokens=int(self.token_limit.get());timeout=int(self.timeout_seconds.get());output=self.max_output_tokens.get().strip()
  provider,url,model,key=self.provider.get(),self.url.get().strip(),self.model.get().strip(),self.key.get().strip()
  if not key and not self.legacy_grade.get() and self.mode_flash_key.get().strip():
   provider,url,model,key='Qwen（百炼官方）',FLASH_URL,'qwen3.8-flash',self.mode_flash_key.get().strip()
  from core.model_response import request_options
  request_options({'model':model,'max_output_tokens':output})
  if not 30<=timeout<=1800:raise ValueError('请求等待秒数应为30至1800')
  if calls<1 or tokens<1:raise ValueError('请求上限和token停止线必须大于0')
  return {'max_output_tokens':output,'stream':self.qwen_stream.get() if provider.startswith('Qwen') else False,
          'timeout_seconds':timeout,'provider':provider,'url':url,'model':model,'key':key,
          'max_calls':calls,'_auto_max_calls':automatic,'token_stop':tokens,'parallel_limit':parallel_limit}
 def config(self):
  connection=self.connection_fields()
  from core.privacy import name_pattern, optional_edge_mask
  names=[s.get('student_name') for s in self.project['submissions']]
  names.extend(s['name'] for c in self.class_register.list(include_archived=True) for s in c['students'])
  tf_routes={k:self.settings()[k].strip() for k in ('tf_primary_model','tf_secondary_model','tf_arbiter_model')
             if isinstance(self.settings().get(k),str) and self.settings()[k].strip()}
  return {**optional_edge_mask(self.settings()),**tf_routes,**connection,
          '_progress':lambda text:self.events.put(('progress',text)),
          '_cache':copy.deepcopy(self.project.get('response_cache',{})),
          '_cache_write':lambda key,entry:self.events.put(('cache_write',key,entry)),'_privacy_names':name_pattern(names)}
 def clear_request_cache(self):
  if self.locked():return
  if messagebox.askyesno('清除请求缓存','清除后相同请求会重新调用并计费，继续？'):
   self.project['response_cache']={};self.checkpoint()
 def change_provider(self,e=None):
  self.connections[self.lastprovider]=(self.url.get(),self.model.get(),self.key.get());name=self.provider.get();url,model,key=self.connections.get(name,(*PROVIDERS[name],''));self.url.set(url);self.model.set(model);self.key.set(key);self.lastprovider=name
 def change_review_provider(self,e=None):
  self.review_connections[self.last_review_provider]=(self.rev_url.get(),self.rev_model.get(),self.rev_key.get(),self.rev_output.get(),self.rev_stream.get())
  name=self.rev_provider.get()
  url,model,key,limit,stream=self.review_connections.get(name,(*PROVIDERS[name],'','自动',True))
  for var,value in zip((self.rev_url,self.rev_model,self.rev_key,self.rev_output,self.rev_stream),(url,model,key,limit,stream)):var.set(value)
  self.last_review_provider=name
 def review_connection(self,grader):
  from core.model_response import request_options
  provider=self.rev_provider.get()
  config={'provider':provider,'url':self.rev_url.get().strip(),'model':self.rev_model.get().strip(),
          'key':self.rev_key.get().strip(),'stream':self.rev_stream.get() and provider.startswith('Qwen'),
          'timeout_seconds':grader['timeout_seconds'],'max_output_tokens':self.rev_output.get().strip()}
  validate_connection(config,'审核模型');request_options(config)
  return config
 def grade_connections(self,comparison=False,*,base_config=None):
  grader=self.config() if base_config is None else base_config
  if not comparison and not self.legacy_grade.get():
   flash=self.mode_flash_key.get().strip()
   if not flash and grader['url'].rstrip('/')==FLASH_URL:flash=grader['key']
   if not flash and self.ocr_url.get().strip().rstrip('/')==FLASH_URL:flash=self.ocr_key.get().strip()
   url=self.mode_relay_url.get().strip()
   relay=self.mode_relay_key.get().strip()
   if not relay and self.rev_url.get().strip().rstrip('/')==url.rstrip('/') and self.rev_provider.get().startswith('OpenAI GPT'):
    relay=self.rev_key.get().strip()
   from core.stage_models import apply as apply_stages
   official=self.mode_connection.get()==OFFICIAL
   custom=official and bool(self.grade_routes)
   count=3 if self.grading_mode.get()=='precise' else 2
   external=custom and all(' · ' in self.grade_routes.get('stage'+str(i),'') for i in range(count))
   c,reviewer,scope=mode_connections(grader,flash,url,relay,self.grading_mode.get(),official=official,external=external)
   if custom:apply_stages(self,c,reviewer,flash)
   from core.grading_modes import choice_profile
   return choice_profile(c,reviewer,self.project.get('questions',[])),reviewer,scope
  validate_connection(grader,'批改模型')
  reviewer=self.review_connection(grader) if self.dual_enabled.get() else None
  if reviewer and endpoint_identity(grader)==endpoint_identity(reviewer):
   raise ValueError('两个模型使用了相同接口和模型 ID。请选不同模型；如需原模型复读，请关闭双模型验证。')
  if comparison and reviewer is None:
   raise ValueError('请先在顶部「高级设置 / 维护 → 建卷与高级模型」启用双模型验证，配置两个模型。')
  if self.ocr_enabled.get() and reviewer is None:
   grader['_ocr']=self.ocr_connection(grader['timeout_seconds'])
  if reviewer and not comparison and reviewer['url'].rstrip('/').removesuffix('/chat/completions')==self.mode_relay_url.get().strip().rstrip('/').removesuffix('/chat/completions'):
   from core.grading_modes import with_official_fallback
   qwen_key=self.mode_flash_key.get().strip()
   if not qwen_key and grader['url'].rstrip('/')==FLASH_URL:qwen_key=grader['key']
   alternate='qwen3.8-max' if endpoint_identity(grader)==endpoint_identity(dict(url=FLASH_URL,model='qwen3.7-plus')) else 'qwen3.7-plus'
   reviewer=with_official_fallback(reviewer,qwen_key,model=alternate)
  scope=next((k for k,v in SCOPES.items() if v==self.dual_scope.get()),'issues')
  return grader,reviewer,scope
 def ocr_connection(self,timeout):
  config={'provider':'Qwen OCR（百炼）','model':self.ocr_model.get(),'url':self.ocr_url.get().strip(),
          'key':self.ocr_key.get().strip(),'_plain_ocr':True,'stream':False,'timeout_seconds':timeout,
          'max_output_tokens':512}
  validate_connection(config,'手写 OCR')
  return config
 def test_single_key(self,role,key,report):
  if self.locked():return
  routes={
   'official':(FLASH_URL,'qwen3.8-flash','Qwen（百炼官方）'),
   'relay':(self.mode_relay_url.get().strip(),'gpt-6-luna','OpenAI GPT（可编辑模型ID）'),
   'main':(self.url.get().strip(),self.model.get().strip(),self.provider.get()),
   'review':(self.rev_url.get().strip(),self.rev_model.get().strip(),self.rev_provider.get()),
   'ocr':(self.ocr_url.get().strip(),self.ocr_model.get(),'Qwen OCR（百炼）'),
  }
  url,model,provider=routes[role]
  from core.engine import probe_key
  from core.api_pool import parse_keys
  config=dict(url=url,model=model,provider=provider,key=key,stream=False,timeout_seconds=18,
              max_calls=1,token_stop=2000,_plain_ocr=role=='ocr',max_output_tokens=512)
  try:
   if len(parse_keys(key))!=1:raise ValueError('每次只测试一把 Key')
   validate_connection(config,'当前连接')
  except ValueError:
   report('检查地址或模型');return
  report('测试中…')
  self.worker(lambda:probe_key(config),report)

 def test_review_api(self,ocr=False):
  if self.locked():return
  from PIL import ImageDraw
  import secrets
  try:
   timeout=int(self.timeout_seconds.get())
   if not 30<=timeout<=1800:raise ValueError('请求等待秒数应为30至1800')
   cfg=self.ocr_connection(timeout) if ocr else self.review_connection({'timeout_seconds':timeout})
  except ValueError as e:messagebox.showerror('检查审核模型设置',str(e));return
  if not messagebox.askyesno('测试审核模型','将发一张程序生成的数字图片来检查读图能力，可能产生少量调用费用。继续？'):return
  digits=str(secrets.randbelow(90000)+10000)
  im=Image.new('RGB',(160,45),'white');ImageDraw.Draw(im).text((8,8),digits,fill='black',font_size=30)
  im=im.resize((480,135));buffer=io.BytesIO();im.save(buffer,format='PNG')
  pages=[{'name':'审核连接测试图片','image':base64.b64encode(buffer.getvalue()).decode()}]
  def job():
   if ocr:
    from core.cloud_ocr import read_text
    got=read_text(cfg,pages[0],self.record,'只输出图中印出的五位数字，不要解释。')
   else:
    raw,r=call_model(cfg,'只读图片中印出的五位数字；返回一个 JSON 对象，其 digits 字段为五位数字字符串。',pages)
    self.record({**r,'stage':'审核连接读图测试'})
    got=str(parse_json(raw,r).get('digits'))
   if got!=digits:raise ValueError('这次没有正确读图，请核对接口地址、模型和图像识别能力。')
  self.worker(job,lambda _:messagebox.showinfo('读图测试成功','模型成功读出了测试图片中的数字。'))
 def worker(self,fn,done,failed=None,*,on_error=None,answer_task=False,grading_task=False):
  from core.scan_control import ScanStopped
  if self.locked():return
  self.task_started=time.monotonic();self.task_phase='正在准备任务';self.busy=True;self.answer_task=answer_task;self.grading_task=grading_task
  self.progress_bar.pack(anchor='e');self.progress_bar.start(15);self.heartbeat()
  hint=('正在生成答案，可以同时导入学生卷。' if answer_task else
        '正在后台批改，可同时核对名单或到第 4 步核对已批完的疑点。' if grading_task else
        '处理中，请勿关闭窗口。')
  self.status.set(hint)
  def run():
   try:self.events.put(('done',done,fn()))
   except ScanStopped as e:self.events.put(('error',str(e),failed,lambda msg:self.status.set(msg)))
   except Exception as e:self.events.put(('error',str(e),failed,on_error))
  threading.Thread(target=run,daemon=True).start()
 def scan_worker(self,fn,done):
  if self.locked(batch_scan=True):return
  self.scan_busy=True;self.scan_progress.set('正在读取学生卷')
  def run():
   try:self.events.put(('scan_done',done,fn()))
   except Exception as e:self.events.put(('scan_error',str(e)))
  threading.Thread(target=run,daemon=True).start()
 def poll(self):
  self.poll_id=None
  try:
   deadline=time.monotonic()+.012
   while time.monotonic()<deadline:
    ev=self.events.get_nowait()
    if ev[0]=='feed_begin':
     from core.scan_control import show_stop
     self.feed_cancel=ev[1]
     self.feed_dismiss=show_stop(self,ev[1])
    elif ev[0]=='feed_end':
     if getattr(self,'feed_cancel',None) is ev[1]:
      self.feed_cancel=None
      self.feed_dismiss()
      self.feed_dismiss=None
    elif ev[0]=='scan_progress':self.scan_progress.set(ev[1])
    elif ev[0] in ('scan_done','scan_error'):
     self.scan_busy=False
     try:
      if ev[0]=='scan_error':raise ValueError(ev[1])
      ev[1](ev[2]);self.scan_progress.set('已读取，可继续扫描或配对')
     except Exception as e:
      self.scan_progress.set('未完成：'+str(e))
      self.status.set('读取学生卷未完成：'+str(e))
     if getattr(self,'close_after_scan',False):
      self.close_after_scan=False;self.root.after_idle(self.close)
    elif ev[0]=='roster_done':
     try:ev[1](*ev[2:])
     except (OSError,ValueError,sqlite3.Error) as e:self.status.set('名单配对未保存：'+str(e))
    elif ev[0]=='cache_write':
     cache=self.project.setdefault('response_cache',{})
     if ev[2] is None:cache.pop(ev[1],None)
     else:cache[ev[1]]=ev[2]
    elif ev[0]=='ocr_cache':
     for page,cache in zip(self.project['blank'],ev[1]):
      if cache:page['local_ocr']=cache
    elif ev[0]=='record':self.project['records'].append(ev[1])
    elif ev[0]=='progress':self.task_phase=ev[1];self.status.set(ev[1])
    elif ev[0]=='batch_pool':
     active,keys,cooling=ev[1:]
     self.batch_pool_text.set(f'活跃请求 {active} · Key 池 {keys} 把 · 冷却 {cooling} 把')
    elif ev[0]=='batch_count':
     completed,failed,total=ev[1:]
     self.batch_progress_bar.configure(value=completed+failed)
     self.batch_progress_text.set(f'本次 {completed+failed}/{total} 份 · 已出结果 {completed} 份 · 失败 {failed} 份')
    elif ev[0]=='failed_submission':self.project['submissions'][ev[1]]['last_error']=ev[2]
    elif ev[0]=='partial_run':
     from core.review_journal import record as journal
     if not ev[1].get('comparison_only'):journal(self,ev[1],ev[1]['results'])
     self.project['runs'].append(ev[1])
     if not ev[1].get('comparison_only'):
      getattr(self,'grading_pending',set()).discard(ev[1]['submission'])
      self.project['submissions'][ev[1]['submission']].pop('last_error',None)
      # Update Step 4 run selector live so the teacher can review completed sheets during grading.
      if hasattr(self,'runbox') and hasattr(self,'reviewpane'):
       self.refresh_paper_picker(new_run=ev[1])
       if self.reviewpane.run is not self.get_run():self.refresh_results()
       else:self.reviewpane.update_review_tools()
       App.sync_live_cards(self)
     try:self.checkpoint()
     except Exception as e:self.cancel_batch=True;messagebox.showerror('自动保存失败',str(e)+'；当前份结束后停止，请手动保存')
    elif ev[0]=='updated_run':
     self.project['runs'][ev[1]]=ev[2]
     self.refresh_paper_picker()
     if self.reviewpane.run is not self.get_run():self.refresh_results()
     try:self.checkpoint()
     except Exception as e:self.cancel_batch=True;messagebox.showerror('自动保存失败',str(e)+'；当前份结束后停止，请手动保存')
    elif ev[0]=='error':
     self.grading_pending=set()
     self.finish_progress('任务未完成：'+ev[1]);self.busy=False;self.answer_task=False;self.grading_task=False;self.status.set(ev[1])
     if len(ev)>3 and ev[3]:ev[3](ev[1])
     else:messagebox.showerror('操作未完成',ev[1])
     if len(ev)>2 and ev[2]:ev[2]()
     try:self.checkpoint()
     except Exception as e:messagebox.showerror('保存诊断失败',str(e)+'；请手动保存项目')
    else:
     self.grading_pending=set()
     self.busy=False;self.answer_task=False;self.grading_task=False;self.finish_progress('任务结束，请查看结果')
     try:
      ev[1](ev[2])
      App.sync_live_cards(self)
      if not self.busy:self.status.set('完成。请检查结果并保存项目。')
     except Exception as e:messagebox.showerror('结果处理失败',str(e))
  except queue.Empty:pass
  if not getattr(self,'exiting',False):self.poll_id=self.root.after(10 if not self.events.empty() else 80,self.poll)
 def sync_live_cards(self):
  win=getattr(getattr(self,'reviewpane',None),'fast_window',None)
  if win and win.winfo_exists():win.sync_results()
 def heartbeat(self):
  if not self.busy:return
  self.progress_text.set(f'{self.task_phase} · 已用时 {int(time.monotonic()-self.task_started)} 秒')
  self.heartbeat_id=self.root.after(500,self.heartbeat)
 def finish_progress(self,text):
  self.progress_bar.stop();self.progress_bar.pack_forget();self.progress_text.set(text)
  if getattr(self,'heartbeat_id',None):self.root.after_cancel(self.heartbeat_id);self.heartbeat_id=None
 def ui_error(self,kind,value,tb):
  if isinstance(value,ImageAssetError):
   self.status.set(str(value))
   messagebox.showerror('无法读取项目资源',str(value),parent=self.root.grab_current() or self.root)
   return
  import traceback
  detail=''.join(traceback.format_exception(kind,value,tb));self.status.set('界面操作失败：'+str(value));messagebox.showerror('操作失败，请复制错误信息',detail,parent=self.root.grab_current() or self.root)
 def record(self,r):self.events.put(('record',r))
 def test_api(self):
  c=self.config()
  if not messagebox.askyesno('连接测试','将向当前API发送一条简短文字请求。是否继续？'):return
  def job():
   raw,r=call_model(c,'只返回JSON：{"ok":true}',[]);self.record(r);parse_json(raw,r);return raw
  self.worker(job,lambda r:messagebox.showinfo('API已返回',r[:1000]+'\n文字连接成功不等于图片能力已验证。'))
 def setup_tab(self):
  f=ttk.Frame(self.tabs,padding=(22,16));self.tabs.add(f,text='1 导入试题')
  heading=ttk.Frame(f);heading.pack(fill='x')
  ttk.Label(heading,text='导入试题',style='Title.TLabel').pack(side='left')
  mode_bar=ttk.Frame(heading);mode_bar.pack(side='right')
  self.card_mode=tk.BooleanVar(value=False)
  for label,value in [('普通练习 / 试卷',False),('通用答题卡',True)]:
   ttk.Radiobutton(mode_bar,text=label,value=value,variable=self.card_mode,command=self.switch_card).pack(side='left',padx=6)
  self.setup_subtitle=tk.StringVar(value='选择答案来源后，扫描或导入学生卷。双面作业按正面、背面排列。')
  ttk.Label(f,textvariable=self.setup_subtitle,style='Muted.TLabel').pack(anchor='w',pady=(4,12))
  from core.subjects import mount
  mount(self,f)
  self.card_steps=ttk.Frame(f)
  for label,fn in [
   ('① 导入空白答题卡',self.choose_template_source),
   ('② 快速粘贴 / 填答案（免联网）',self.open_quick_card_answers),
   ('导入电子答案文件',lambda:self.card_key(False)),
   ('扫教师示范卡',lambda:self.card_key(True)),
   ('查看 / 框选答题区',self.template_editor),
  ]:
   ttk.Button(self.card_steps,text=label,command=fn).pack(side='left',padx=(0,6),pady=(0,8))
  ttk.Button(self.card_steps,text='保存为卡模板',command=self.save_card).pack(side='right',pady=(0,8))
  self.card_steps.pack(fill='x')
  self.teacher_answers=tk.BooleanVar(value=False)
  self.vision_layout=tk.BooleanVar(value=True)
  card=ttk.Frame(f,style='Card.TFrame',padding=14);card.pack(fill='both',expand=True)
  bar=ttk.Frame(card,style='Card.TFrame',borderwidth=0);bar.pack(fill='x')
  self.material_count=tk.StringVar()
  ttk.Label(bar,textvariable=self.material_count,style='CardTitle.TLabel').pack(side='left')
  ttk.Button(bar,text='查看选中页',command=self.view_blank).pack(side='right')
  ttk.Button(bar,text='添加参考材料',command=lambda:self.import_files('context')).pack(side='right',padx=6)
  self.source_button=ttk.Button(bar,text='单独导入试题',command=self.choose_template_source)
  self.source_button.pack(side='right')
  self.stack_button=ttk.Button(bar,text='扫描或导入作业',style='Primary.TButton',command=self.teacher_stack_dialog)
  self.stack_button.pack(side='right',padx=6)
  self.blank_list=tk.Listbox(card,height=5,bg=theme.PANEL,fg=theme.TEXT,relief='flat',highlightthickness=0)
  self.material_card=card
  self.blank_list.bind('<Button-3>',self.page_menu)
  self.blank_list.bind('<Delete>',lambda e:self.remove_material(self.blank_list.curselection()[0]) if self.blank_list.curselection() else None)
  self.blank_list.pack(fill='both',expand=True,pady=(8,0));self.blank_list.bind('<Double-1>',lambda e:self.view_blank())
  footer=ttk.Frame(f);footer.pack(side='bottom',fill='x',pady=(12,0))
  self.repair_teacher=ttk.Button(footer,text='处理教师卷尺寸',command=self.resolve_teacher_size)
  self.analyze_button=ttk.Button(footer,text='识别题目并生成答案 →',style='Primary.TButton',command=self.analyze)
  self.analyze_button.pack(side='right')
  advanced=ttk.Frame(f,padding=(0,8))
  def toggle_advanced():
   if advanced.winfo_manager():
    advanced.pack_forget();toggle.configure(text='高级选项 ▾')
   else:
    advanced.pack(fill='x',before=footer);toggle.configure(text='高级选项 ▴')
  toggle=ttk.Button(footer,text='高级选项 ▾',command=toggle_advanced);toggle.pack(side='left')
  ttk.Checkbutton(advanced,text='此卷为教师填写的答案卷，只提取现有答案',variable=self.teacher_answers).pack(anchor='w')
  ttk.Checkbutton(advanced,text='百炼 Qwen4-Max 原框定位（另计费）',variable=self.vision_layout).pack(anchor='w')
  ttk.Label(advanced,text='识别要求（可选）').pack(anchor='w',pady=(8,2))
  self.instructions=tk.Text(advanced,height=3,wrap='word');self.instructions.pack(fill='x')
  self.instructions.insert('1.0','自动识别题型。区分各份练习。资料不足必须提示。不要利用教师已有批改作为标准答案。')
  ttk.Label(advanced,text='识别摘要').pack(anchor='w',pady=(8,2))
  self.notes=tk.Text(advanced,height=4,wrap='word');self.notes.pack(fill='x')
  self.teacher_answers.trace_add('write',self.template_source_changed)
 def template_source_changed(self,*_):
  if self.teacher_answers.get() and self.project.get('blank') and self.project['blank'][0].get('answer_mode'):
   self.teacher_answers.set(False)
  self.project['teacher_answer_source']=self.teacher_answers.get()
  self.update_setup_actions()
 def _auto_seed_card_questions(self):
  if not self.project.get('card_mode') or not self.project.get('blank') or self.project.get('questions'):
   return 0
  from core.blank_card_layout import detect_blank
  detected=detect_blank(self.project['blank'],teacher=bool(self.teacher_answers.get()))
  if detected:
   self.project['questions']=seed_layout(detected)
   for page in self.project['blank']:
    if not page.get('paper_reference') and not page.get('report_teacher_sheet') and not self.teacher_answers.get():
     page['clean_reference']={k:v for k,v in page.items() if k!='clean_reference'}
  return len(detected)
 def open_quick_card_answers(self):
  if self.locked():return
  if not self.project['blank']:
   messagebox.showinfo('答题卡','请先导入空白答题卡。');return
  if not self.project['questions']:
   self._auto_seed_card_questions();self.refresh()
  from core.omr_ui import quick_answers_dialog
  quick_answers_dialog(self)
 def switch_card(self):
  if self.locked():
   self.card_mode.set(bool(self.project.get('card_mode')));return
  from core.omr import GUIDE
  self.project['card_mode']=self.card_mode.get()
  text=self.instructions.get('1.0','end-1c')
  if GUIDE in text:
   self.instructions.delete('1.0','end');self.instructions.insert('1.0',text.replace(GUIDE,'').strip())
  if self.card_mode.get() and self.project.get('blank') and not self.project.get('questions'):
   n=self._auto_seed_card_questions()
   if n:self.status.set(f'已在本地自动定位 {n} 道答题卡题目（涂卡题无需切片发给大模型）。')
  self.shell.set_dirty(True)
  self.refresh()

 def page_menu(self,event):
  if not self.blank_list.size():return
  i=self.blank_list.nearest(event.y)
  self.blank_list.selection_clear(0,'end');self.blank_list.selection_set(i)
  menu=tk.Menu(self.root,tearoff=False)
  menu.add_command(label='删除选中页',command=lambda:self.remove_material(i))
  menu.tk_popup(event.x_root,event.y_root)

 def remove_material(self,i):
  if self.locked():return
  p=self.project;n=len(p['blank'])
  if i<n and (p['submissions'] or p['runs'] or p.get('pending_scan')):
   if not messagebox.askyesno('试题已关联学生卷','删除试题会解除当前批次关联。是否先另存完整备份，再清空试题和学生卷重新扫描？'):return
   backup=filedialog.asksaveasfilename(defaultextension='.gradedesk.json',initialfile='重扫前备份.gradedesk.json')
   if not backup:return
   if Path(backup).exists():
    messagebox.showinfo('保护原项目','请为备份选择一个新文件名。');return
   write_project(backup,copy.deepcopy(p))
   data=new_project();data['settings']=copy.deepcopy(p.get('settings',{}))
   data['card_mode']=bool(p.get('card_mode'))
   self.load_into_app(data,None);self.shell.activate(0);return
  if not messagebox.askyesno('删除选中页','删除这页试题并清空对应项目的题目和题框？' if i<n else '删除这页参考材料？'):return
  if i<n:
   p['blank'].pop(i);p['questions']=[];p.pop('teacher_layout_approval',None)
   if not p['blank']:self.teacher_answers.set(False)
   self.invalidate()
  else:p['context'].pop(i-n)
  self.shell.set_dirty(True);self.refresh();self.checkpoint()

 def card_key(self,scan):
  if self.locked():return
  if not self.project['blank']:
   messagebox.showinfo('答题卡','请先导入空白答题卡。');return
  paths=[] if scan else filedialog.askopenfilenames(filetypes=[('答案文件','*.pdf *.png *.jpg *.jpeg')])
  if not scan and not paths:return
  cfg=self.device_settings();size=self.paper_size()
  def done(pages):
   if not pages:return
   self.project['context']=[p for p in self.project['context'] if not p.get('answer_key')]+[dict(p,answer_key=True,teacher_demo=scan) for p in pages]
   if not self.project['questions']:self._auto_seed_card_questions()
   self.refresh();self.checkpoint();self.analyze()
  if scan:self.scan_worker(lambda:self.scan_pages(cfg,size),done)
  else:self.worker(lambda:[p for path in paths for p in load_pages(path)],done)

 def save_card(self):
  from core.layout_approval import approved
  if self.locked():return
  if not approved(self.project):
   messagebox.showinfo('先确认题框','请在第二步打开整页题框并确认后再保存模板。');return
  path=filedialog.asksaveasfilename(initialfile='空白答题卡.gradedesk.json',defaultextension='.gradedesk.json')
  if not path:return
  if Path(path).exists():
   messagebox.showinfo('保留原项目','请使用新文件名。');return
  data=new_project()
  for k in ('blank','questions','teacher_layout_approval','card_mode','subject'):
   if k in self.project:data[k]=copy.deepcopy(self.project[k])
  for q in data['questions']:
   q.update(answer='',confirmed=False,needs_context=True)
   for k in ('accepted_answers','rubric','context_note'):q.pop(k,None)
  data['card_template']=True
  data['settings']={'paper':list(self.paper_size())}
  write_project(path,data)
  self.status.set('已保存模板。下次用「打开」载入，添加答案后再另存作业。')

 def update_setup_actions(self):
  card=bool(self.project.get('card_mode'))
  if hasattr(self,'card_mode'):
   self.card_mode.set(card)
   if card:self.card_steps.pack(fill='x',before=self.material_card)
   else:self.card_steps.pack_forget()
  if hasattr(self,'setup_subtitle'):
   self.setup_subtitle.set(
    '通用答题卡模式：导入任意空白答题卡自动定位题框；涂卡题本地色块差分秒判（不切小块发给大模型），仅非选择题按需走 OCR/大模型。'
    if card else '选择答案来源后，扫描或导入学生卷。双面作业按正面、背面排列。')
  pages=len(self.project['blank']);material=len(self.project['context'])
  qs=self.project.get('questions',[])
  if card and pages:
   omr_n=sum(bool(q.get('omr_boxes')) for q in qs)
   subj_n=len(qs)-omr_n
   ans_n=sum(bool(str(q.get('answer','')).strip()) for q in qs)
   summary=f' · 已本地定位 {len(qs)} 题（涂卡 {omr_n} / 非选择 {subj_n}）· 已填答案 {ans_n}/{len(qs)}' if qs else ''
   self.material_count.set(f'答题卡模板 {pages} 页 · 参考材料 {material} 页{summary}')
  else:
   self.material_count.set(f'试题 {pages} 页 · 参考材料 {material} 页' if pages or material else ('尚未导入空白答题卡' if card else '尚未添加试题'))
  from core.equipment import update_actions
  update_actions(self)
  self.stack_button.configure(state='disabled' if pages or self.project['submissions'] else 'normal')
  if hasattr(self,'card_steps'):
   if card:
    self.stack_button.pack_forget();self.source_button.pack_forget()
   elif not self.stack_button.winfo_manager():
    self.source_button.pack(side='right');self.stack_button.pack(side='right',padx=6)
  if card:
   if qs and any(str(q.get('answer','')).strip() for q in qs):
    self.analyze_button.configure(state='normal',text='下一步：核对题框与答案 →',command=lambda:self.tabs.select(1))
    return
   if pages and any(p.get('answer_key') for p in self.project['context']):
    self.analyze_button.configure(state='normal',text='提取参考答案并匹配题号 →',command=self.analyze)
    return
   self.analyze_button.configure(state='normal' if pages else 'disabled',
    text='快速填答案 / 核对题框 →' if qs else '重新定位答题卡题框 →',
    command=self.open_quick_card_answers if qs else self.analyze)
   return
  self.analyze_button.configure(command=self.analyze)
  if self.project['blank'] and self.project['blank'][0].get('answer_mode')=='electronic':
   self.analyze_button.configure(state='normal',text='识别题目并匹配电子答案 →');return
  self.analyze_button.configure(state='normal' if pages else 'disabled',
   text='识别题目并提取教师答案 →' if self.teacher_answers.get() else '识别题目并生成答案 →')
 def choose_template_source(self):
  if self.locked():return
  card=bool(self.project.get('card_mode'))
  dialog=tk.Toplevel(self.root);dialog.title('导入 / 扫描答题卡' if card else '导入 / 扫描试题');dialog.transient(self.root)
  body=dialog_ui.form(dialog,20)
  ttk.Label(body,text='选择空白答题卡来源' if card else '你手头有什么材料？',style='Title.TLabel').pack(anchor='w',pady=(0,12))
  options=[
   ('空白答题卡 PDF 或图片（自动定位涂卡与非选择题）' if card else '电子 PDF 或试题图片',lambda:self.import_files('blank')),
   ('纸质空白答题卡，现场扫描' if card else '纸质空白试卷，现场扫描',self.scan_template),
   ('已扫描的纸质空白答题卡' if card else '已扫描的纸质空白试卷',lambda:self.import_files('blank',physical=True)),
   ('电子 PDF 和纸质空白卷，用于套印对齐',self.import_reference_pair),
   ('电子 PDF 和学生原卷，没有空白卷',lambda:self.import_reference_pair(student_reference=True)),
   ('教师已填涂 / 填写的答案卡文件' if card else '教师答案卷文件',lambda:self.import_files('blank',teacher_reference=True))]
  if len(self.project['blank'])==1 and not self.project['questions']:
   options.append(('给当前模板追加扫描背面',self.append_template_back))
  from core.equipment import can_scan
  if not can_scan(self.equipment):options=[item for item in options if '现场扫描' not in item[0] and not item[0].startswith(('扫描整叠','给当前模板追加扫描'))]
  choice=tk.IntVar(value=0)
  more=ttk.Frame(body)
  for index,(label,_) in enumerate(options):
   parent=more if '对齐' in label or '没有空白卷' in label or ('已扫描' in label and not card) else body
   ttk.Radiobutton(parent,text=label,variable=choice,value=index).pack(anchor='w',pady=4)
  adv_btn=ttk.Button(body,text='高级 · 纸质与电子卷配准 ▾')
  def toggle_more():
   if more.winfo_manager():
    more.pack_forget();adv_btn.configure(text='高级 · 纸质与电子卷配准 ▾')
   else:
    more.pack(fill='x',pady=(6,0));adv_btn.configure(text='高级 · 纸质与电子卷配准 ▴')
  adv_btn.configure(command=toggle_more)
  adv_btn.pack(fill='x',pady=(8,0))
  def proceed():
   command=options[choice.get()][1]
   dialog.destroy()
   command()
  bar=dialog_ui.action_bar(dialog)
  ttk.Button(bar,text='取消',command=dialog.destroy).pack(side='left')
  ttk.Button(bar,text='继续 →',style='Primary.TButton',command=proceed).pack(side='right')
  dialog.bind('<Escape>',lambda e:dialog.destroy());dialog.bind('<Return>',lambda e:proceed());dialog.grab_set();dialog.focus_set()
 def import_reference_pair(self,student_reference=False):
  if self.locked():return
  from core.reference_dialog import ReferenceDialog
  ReferenceDialog(self,student_reference)
 def commit_reference_pair(self,pages,keep,has_scans,migration=None):
  from core.reference_pair import STUDENT_REFERENCE
  student=any(p.get('reference_kind')==STUDENT_REFERENCE for p in pages)
  if keep:
   from core.pdf_reference import apply_native_pages
   if migration is not None:
    questions,runs=migration
    self.project.update(questions=questions)
    first_new=len(self.project['runs'])
    self.project['runs'].extend(runs)
    self.settings()['batch_offsets']={}
   else:
    self.project['questions']=seed_layout(apply_native_pages(self.project['questions'],pages))
   self.project.update(blank=pages,calibrations={},print_jobs=[])
  else:
   self.project.update(blank=pages,questions=[],submissions=[],runs=[],batches=[],calibrations={},drafts=[],print_jobs=[],notes='')
   self.project.pop('project_id',None)
   self.settings()['batch_offsets']={}
   self.teacher_answers.set(False)
  for key in ('pending_scan','reference_report','auto_layout_report'):
   self.project.pop(key,None)
  self.last_pdf=None;self.reviewpane.run=None
  if student:self.teacher_answers.set(False)
  if has_scans:self.paper.set('195,270')
  self.invalidate();self.refresh()
  if migration is not None and runs:
   self.select_run_index(first_new)
   self.refresh_results()
  self.checkpoint()
 def teacher_stack_dialog(self):
  if self.locked():return
  dialog=tk.Toplevel(self.root);dialog.title('整叠作业');dialog.transient(self.root)
  body=dialog_ui.form(dialog,18)
  mode=tk.StringVar(dialog,value='teacher')
  ttk.Label(body,text='答案从哪里来？',style='Title.TLabel').pack(anchor='w')
  for key,label in [('teacher','教师手写答案卷放第一张'),('electronic','上传电子参考答案 · 只扫学生卷'),('ai','没有答案 · 只扫学生卷，由 AI 解题')]:
   ttk.Radiobutton(body,text=label,variable=mode,value=key).pack(anchor='w',pady=2)
  ttk.Label(body,text='电子答案支持 PDF 和图片，选择导入方式后先选答案文件。',style='Muted.TLabel').pack(anchor='w',pady=4)
  ttk.Label(body,text='双面时按正、背顺序读取，请保留空白背面。').pack(anchor='w',pady=(0,10))
  if self.project.get('workspace_class_id') and self.settings().get('roster_auto',True) and self.settings().get('roster_online',True):
   ttk.Label(body,text='当前班级启用了联网卷头识别。首次试用建议回首页选择「不选班级」。',
             wraplength=350,style='Warning.TLabel').pack(anchor='w',pady=(0,6))
  duplex=tk.BooleanVar(dialog,value=False)
  for text,value in [('单面作业',False),('双面作业 · 每张按正面、背面排列',True)]:
   ttk.Radiobutton(body,text=text,variable=duplex,value=value).pack(anchor='w')
  from core.equipment import paper_picker,input_actions
  ttk.Label(body,text='本次纸型').pack(anchor='w')
  paper=ttk.Frame(body);paper.pack(fill='x',pady=4)
  read_size=paper_picker(paper,self.paper_size())
  early=tk.BooleanVar(dialog,value=True)
  ttk.Checkbutton(body,text='Qwen4-Max 精确题框 · 使用百炼 Key，另计费',variable=self.vision_layout).pack(anchor='w')
  ttk.Checkbutton(body,text='边扫边生成答案（联网计费，自动遮挡学生卷头）',variable=early).pack(anchor='w')
  ttk.Label(body,text='教师卷与电子答案请先脱敏。识别不清时仍需检查卷头。',style='Muted.TLabel').pack(anchor='w')
  line=ttk.Frame(body);line.pack(fill='x')
  ttk.Label(line,text='预计学生卷张数（可不填）').pack(side='left')
  expected=ttk.Entry(line,width=6);expected.pack(side='left')
  def start(scan):
   two=duplex.get()
   try:size=read_size()
   except ValueError as exc:messagebox.showerror('纸型',str(exc),parent=dialog);return
   source=mode.get()
   refs=[]
   if source=='electronic':
    paths=filedialog.askopenfilenames(parent=dialog,title='选择电子参考答案',filetypes=[('答案 PDF 或图片','*.pdf *.png *.jpg *.jpeg')])
    if not paths:return
    try:
     for path in paths:refs.extend(dict(p,answer_key=True) for p in load_pages(path))
     if not refs:raise ValueError('请选取参考答案。')
    except Exception as exc:messagebox.showerror('无法读取答案',str(exc),parent=dialog);return
   total=expected.get().strip()
   if total and not total.isdecimal():messagebox.showinfo('张数','请填写数字',parent=dialog);return
   auto=early.get()
   dialog.destroy()
   self.import_teacher_stack(scan=scan,duplex=two,stack_paper=size,guided=True,source=source,refs=refs,auto=auto,expected=int(total or 0))
  ttk.Button(body,text='设备连不上？查看替代办法',command=lambda:device_help(dialog)).pack(fill='x',pady=(8,0))
  bar=dialog_ui.action_bar(dialog)
  ttk.Button(bar,text='取消',command=dialog.destroy).pack(side='left')
  actions=input_actions(self.equipment)
  for i,(title,source) in enumerate(reversed(actions)):
   is_primary=(i==len(actions)-1)
   ttk.Button(bar,text=title,style='Primary.TButton' if is_primary else 'TButton',command=lambda kind=source:start(kind)).pack(side='right',padx=(6,0))
  dialog.bind('<Escape>',lambda e:dialog.destroy());dialog.grab_set()

 def import_teacher_stack(self,*,scan=False,duplex=False,stack_paper=None,guided=False,source='teacher',refs=None,auto=False,expected=0):
  if self.locked():return
  if self.project['blank'] or self.project['submissions']:
   messagebox.showinfo('先开始新作业','已有试题或学生卷。请回「作业首页」开始新作业。');return
  from core.hanvon_stack import split_stack,read_stack_pdf
  from core.duplex_order import check_stack_order
  prefetch=[]
  def checked(stack):
   from core.answer_sources import student_stack
   progress=lambda msg:self.events.put(('progress',msg))
   if duplex:stack=check_stack_order(stack,progress)
   return stack if source=='teacher' else student_stack(stack,duplex,source,progress)
  import uuid
  def done(pages):
   teachers,rows=split_stack(pages,duplex)
   from core.scan_size import check_feed
   suspects=check_feed(rows)
   for row in rows:
    if row['pages'][0].get('duplex_swapped'):
     row['name']+='（已纠正正反面）'
   if stack_paper:
    self.paper.set(','.join(map(str,stack_paper)))
   self.project['blank']=teachers
   self.teacher_answers.set(source=='teacher')
   self.project['teacher_answer_source']=source=='teacher'
   if refs:self.project['context'].extend(refs)
   bid=uuid.uuid4().hex
   label='整叠双面' if duplex else '整叠单面'
   for row in rows:row.update(batch_id=bid,name=label+' / '+row['name'],paper_confirmed=True)
   batch={'id':bid,'name':label,'count':len(rows),'duplex':duplex,'reverse_scan':False}
   if guided:self.project['teacher_stack_batch']=bid
   classes=self.active_classes()
   index=working_class_index(classes,self.project.get('workspace_class_id',self.local_preferences.working_class_id()))
   if index:batch['classroom']={k:classes[index-1][k] for k in ('id','name')}
   self.project['submissions'].extend(rows)
   self.project.setdefault('batches',[]).append(batch)
   self.invalidate();self.refresh();self.checkpoint()
   from core.scan_size import scan_problem,scan_summary
   sizes=scan_summary(pages,self.paper_size()) if pages[0].get('scan_mm') else ''
   self.status.set(f'已导入 {len(rows)} 张学生卷。'+sizes)
   if suspects or expected and expected!=len(rows):
    warning=('预计 '+str(expected)+' 张，' if expected else '')+f'收到 {len(rows)} 张学生卷。'
    if suspects:warning+='疑似粘纸编号 '+ '、'.join(suspects)+'。请在第 3 步选中后点「只补扫选中一张」，可拆成两张。'
    messagebox.showwarning('请核对进纸数量',warning,parent=self.root)
   if scan_problem(teachers,teacher=True):
    self.resolve_teacher_size()
    return
   if guided:
    if prefetch:self.analyze(prefetch[0])
    else:self.analyze()
  if scan=='mobile':
   from core.mobile import receive
   from core.equipment import read_photos
   def uploaded(files,folder):
    def job():
     try:return checked(read_photos(files,stack_paper))
     finally:folder.cleanup()
    self.worker(job,done)
   receive(self,duplex,uploaded,teacher=source=='teacher')
   return
  if scan=='photos':
   files=filedialog.askopenfilenames(parent=self.root,title='按文件名排序，教师卷请排在最前' if source=='teacher' else '选择学生卷，按文件名排序',filetypes=[('照片','*.jpg *.jpeg *.png')])
   if not files:return
   from core.equipment import photo_order,read_photos
   files=photo_order(files)
   teachers='、'.join(Path(f).name for f in files[:2 if duplex else 1])
   if messagebox.askyesno('核对顺序',f'共 {len(files)} 面，按文件名排序。第一份为 {teachers}，继续导入？'):
    self.worker(lambda:checked(read_photos(files,stack_paper)),done)
   return
  if scan and guided:
   settings=self.device_settings()
   from core.hanvon_webscan import PROFILE,DRIVER_UI
   if settings.get('scanner_profile') not in (PROFILE,DRIVER_UI) and (not settings.get('scanner_profile') or not Path(settings.get('scanner_exe','')).is_file()):
    if messagebox.askyesno('还没有连接扫描仪','要设置直连吗？选择「否」可返回导入厂商扫描的 PDF 或图片。'):
     self.device_setup()
    else:self.teacher_stack_dialog()
    return
   from core.early_scan import EarlyScan
   from core.answer_sources import instructions
   from core.answers import generate_answers
   progress=lambda msg:self.events.put(('progress',msg))
   config=self.config() if auto else None
   prompt=ANSWER_PROMPT+'\n教师要求：'+self.instructions.get('1.0','end').strip()+subject_hint(self.project)+instructions(source)
   if source=='teacher':prompt+='\n逐题忠实提取教师填写的答案，禁止自行替换。空白或不清时留空并标 needs_context=true。旁注限定范围写入评分规则。'
   layout_key=self.layout_key(config) if config else None
   def generate(inputs,n):
    from core.vision_layout import generate as read
    return read(config,layout_key,prompt,inputs,n,self.record,progress)
   def scan_and_read():
    early=EarlyScan(source,duplex,refs or [],progress,generate if auto and not self.project['context'] else None)
    try:
     stack=self.scan_pages(dict(settings,_notify_pages=early.notify),stack_paper,duplex=duplex)
     early.notify(stack)
     ordered=check_stack_order(stack,progress) if duplex else stack
     templates,answers=early.finish(stack)
     if templates is None:return checked(stack)
     if answers is not None:prefetch.append(answers)
     return templates+ordered[early.faces:] if source=='teacher' else templates+ordered
    finally:
     early.cancelled=True
     early.pool.shutdown(wait=False,cancel_futures=True)
   self.worker(scan_and_read,done,on_error=lambda err:device_help(self.root,err))
   return
  if scan:self.acquire(done,True);return
  path=filedialog.askopenfilename(parent=self.root,filetypes=[('整叠 PDF','*.pdf')])
  if path:
   def load_stack():
    from core.scan_size import measurement
    pages=read_stack_pdf(path,duplex,lambda msg:self.events.put(('progress',msg)))
    if stack_paper:
     for page in pages:
      page.update(measurement([round(n*300/25.4) for n in page['pdf_mm']],stack_paper))
    return checked(pages)
   self.worker(load_stack,done)

 def import_files(self,kind,physical=False,teacher_reference=False):
  if self.locked():return
  paths=filedialog.askopenfilenames(filetypes=[('PDF与图片','*.pdf *.png *.jpg *.jpeg')])
  if not paths:return
  if kind=='blank' and self.project['questions'] and not messagebox.askyesno('重置答案','替换空白卷将清空当前题目与提交，保留历史模型记录。继续？'):return
  paper=self.paper_size()
  is_card=bool(self.project.get('card_mode')) and kind=='blank'
  def job():
   pages=[]
   for p in paths:pages+=load_pages(p)
   if physical:
    from core.reference_pair import mark_blank_reference
    for page in pages:mark_blank_reference(page,paper)
   if not pages:raise ValueError('未读取到有效页面')
   seeded=[]
   if is_card:
    from core.card_layout import detect_card_questions
    self.events.put(('progress','正在本地定位答题卡涂卡区与非选择题…'))
    seeded=detect_card_questions(pages,use_ocr=True,read_teacher_fills=teacher_reference)
   return pages,seeded
  def done(res):
   pages,seeded=res
   if kind=='blank':
    self.project['blank']=pages;self.project['questions']=[];self.project['submissions']=[];self.project['runs']=[];self.project['revision']+=1;self.project.pop('pending_scan',None);self.project['batches']=[];self.project.pop('teacher_layout_approval',None)
    self.teacher_answers.set(teacher_reference)
    self.project.pop('project_id',None)
    if seeded:
     self.project['questions']=seed_layout(seeded)
     for page in self.project['blank']:
      if not page.get('paper_reference') and not page.get('report_teacher_sheet') and not teacher_reference:
       page['clean_reference']={k:v for k,v in page.items() if k!='clean_reference'}
     omr_n=sum(bool(q.get('omr_boxes')) for q in seeded)
     self.status.set(f'已在本地自动定位 {len(seeded)} 题（涂卡 {omr_n} 题 + 非选择 {len(seeded)-omr_n} 题）。可点「② 快速粘贴 / 填答案」免联网录入答案！')
   else:self.project['context']+=pages
   self.refresh();self.checkpoint()
  self.worker(job,done)
 def view_blank(self):
  sel=self.blank_list.curselection()
  if not sel:return
  allp=self.project['blank']+self.project['context'];self.viewer(allp[sel[0]],None)
 def answer_pages(self,pages):
  from core.reference_pair import answer_source_pages
  source=answer_source_pages(pages)
  for i,page in enumerate(source,1):page['tag']=f'空白卷第{i}页'
  for i,page in enumerate(copy.deepcopy(self.project['context']),1):
   page['tag']=f'电子参考答案{i}（仅供匹配）' if page.get('answer_key') else f'补充资料{i}（不是题目）'
   source.append(page)
  return source
 def layout_key(self,config):
  from core.vision_layout import ENDPOINT
  if not self.vision_layout.get():return None
  key=self.mode_flash_key.get().strip()
  if not key and config.get('url','').rstrip('/').removesuffix('/chat/completions')==ENDPOINT:
   key=config.get('key')
  return key
 def analyze(self,prefetched=None):
  if self.locked():return
  from core.scan_size import scan_problem
  if scan_problem(self.project['blank'],teacher=True):self.resolve_teacher_size();return
  if not self.project['blank']:messagebox.showinfo('导入空白卷','请先导入空白卷。');return
  from core.demo_answers import demo_route,read_demo
  from core.omr_pair import card_templates
  demos=[p for p in self.project.get('context',[]) if p.get('teacher_demo')]
  route=demo_route(self.project) if demos and not prefetched else ''
  if route:
   if self.project.get('runs'):
    messagebox.showinfo('示范卡','已有批改结果，请另建作业后再生成答案。');return
   config=dict(model='本地 OMR',_omr_only=True)
   if route=='mixed' and messagebox.askyesno('混合答题卡','涂卡题在本机读取。是否将有其他空题的示范卡整页发给模型？请先遮住个人信息，可能计费。选择否仅本机读取涂卡。'):
    config=self.config()
   project=self.project;qs=copy.deepcopy(project['questions']);blanks=copy.deepcopy(card_templates(project))
   def done_demo(obj):
    if project is not self.project or qs!=project['questions'] or project.get('runs'):return
    project.update(questions=obj['questions'],notes=obj['notes'])
    self.invalidate();self.refresh();self.checkpoint();self.tabs.select(1);self.status.set(obj['notes'])
   self.worker(lambda:read_demo(config,qs,demos,self.record,lambda *_:None,threading.Event(),templates=blanks),
               done_demo,answer_task=True)
   return
  mode=self.project['blank'][0].get('answer_mode')
  if not prefetched and not mode and not messagebox.askyesno('发送到模型','请确认试题及补充资料中已去除学生姓名、学号和其他个人信息。将按页生成答案，可能计费。确认发送？'):return
  if not prefetched and len(self.project['blank'])+len(self.project['context'])>8:
   n=len(self.project['blank'])
   if not messagebox.askyesno('多页作业',f'共 {n} 页模板，预计生成答案 {n} 次请求，另计题框识别及复核。每次最多发送 8 张相关图片，费用以模型用量为准。远距离跨页材料可能缺失，请核对后补答。继续？'):return
  from core.reference_pair import STUDENT_REFERENCE,map_answer_geometry
  from core.teacher_layout import aligned_samples, detects_coloured_answers
  c=self.config();p=copy.deepcopy(self.project['blank']);n=len(p);teacher=self.teacher_answers.get()
  if mode or any(x.get('reference_kind')==STUDENT_REFERENCE for x in p):teacher=False
  elif not teacher and 'teacher_answer_source' not in self.project:teacher=detects_coloured_answers(p)
  project={**self.project,'blank':p}
  answer_pages=self.answer_pages(p)
  from core.subjects import math_work_enabled
  math_work=math_work_enabled(project)
  if math_work:c=dict(c,_math_work=True)
  prompt=ANSWER_PROMPT+'\n教师要求：'+self.instructions.get('1.0','end').strip()+subject_hint(self.project)
  if mode:
   from core.answer_sources import preview,instructions
   if mode=='electronic' and not any(x.get('answer_key') for x in answer_pages):
    messagebox.showerror('缺少参考答案','请重新导入电子答案。');return
   if not prefetched and not preview(self.root,answer_pages,n):return
   prompt+=instructions(mode)
  if teacher:
   prompt+='\n最高优先级任务：这些试题已由教师填写答案。逐题忠实提取教师填写/勾选/连线的答案，严禁自行解题替换。空白或辨认不清则answer为空且needs_context=true，说明原因。rubric记录可执行评分规则，不写“待确认”。若开放题有教师手写的选项范围旁注，列出范围并说明提及其中任一且语义合理即判对，范围外具体物品判错。示例答案不要求逐字一致。'
  layout_key=self.layout_key(c)
  from core.layout_approval import approved
  card=bool(self.project.get('card_mode'))
  reuse=card and bool(self.project['questions']) and (approved(self.project) or any(q.get('omr_boxes') for q in self.project['questions']))
  previous=copy.deepcopy(self.project['questions']) if reuse else []
  if card:
   from core.omr import GUIDE
   prompt+=' 。'+GUIDE+' 没有答案也要列出每道题，label只写印刷题号，缺答案标needs_context。示范卷只取答案，题框只依据空白卡。'
   if reuse:layout_key=None
   prefetched=None
  def job():
   from core.vision_layout import generate,primary_layout
   from core.privacy import masked_card_sources
   outgoing=masked_card_sources(answer_pages,p,c) if card else answer_pages
   obj=prefetched or generate(c,layout_key,prompt,outgoing,n,self.record,lambda text:self.events.put(('progress',text)))
   work=obj.pop('_vision_work',None)
   from core.pdf_reference import apply_native_pages
   from core.table_slots import split_comparison_rows
   obj['questions']=map_answer_geometry(obj['questions'],p)
   progress=lambda msg:self.events.put(('progress',msg))
   if not teacher:
    from core.math_grid import native_pages
    obj['questions']=apply_native_pages(obj['questions'],native_pages(p) if math_work else p)
    obj['questions'],_=split_comparison_rows(obj['questions'],p[:n],progress)
   obj['questions'],obj['layout_report'],summary=primary_layout(obj['questions'],p,work,progress,
    teacher,aligned_samples(project) if teacher else None,**({'math_work':True} if math_work else {}))
   if summary:obj['notes']=(obj.get('notes') or '')+'\n'+summary
   if card:
    from core.card_layout import locate,merge_answers
    from core.geometry import decode
    if reuse:obj['questions']=merge_answers(previous,obj['questions'])
    else:
     for side,page in enumerate(p,1):
      locate(decode(page),[q for q in obj['questions'] if q['page']==side])
    from core.card_layout import check_key
    keys=[x for x in answer_pages[n:] if x.get('teacher_demo')]
    conflicts=[]
    if len(keys)==n or (teacher and not keys):
     for side,page in enumerate(keys or p,1):
      conflicts+=check_key(decode(page),[q for q in obj['questions'] if q['page']==side],external=bool(keys))
    obj['card_conflicts']=conflicts
   self.events.put(('ocr_cache',[x.get('local_ocr') for x in p[:n]]))
   return obj
  def done(obj):
   self.project['drafts'].append({'model':c['model'],'data':copy.deepcopy(obj)})
   self.project['auto_layout_report']=obj.get('layout_report',[])
   if self.project['questions'] and not messagebox.askyesno('替换当前答案？','新模型答案已保留在答案草稿中。是否替换当前工作答案？替换会使旧批改结果失效。',parent=self.root.grab_current() or self.root):self.refresh();self.checkpoint();return
   if obj.get('card_conflicts'):
    messagebox.showinfo('请核对教师填涂','以下题目已按清晰填涂更新参考答案，请核对后确认：'+ '、'.join(obj['card_conflicts']))
   self.project['questions']=seed_layout(obj['questions']);self.project['notes']=obj.get('notes','')
   for target,page in zip(self.project['blank'],p):
    if page.get('native_fields'):target['native_fields']=page['native_fields']
   if teacher:
    self.teacher_answers.set(True)
    for page,prepared in zip(self.project['blank'],p):
     page.pop('paper_reference',None)
     page.update({k:prepared[k] for k in ('teacher_layout','clean_reference') if k in prepared})
     page['report_teacher_sheet']=True
   else:
    for page in self.project['blank']:
     if page.get('paper_reference') or page.get('report_teacher_sheet'):continue
     page['clean_reference']={k:v for k,v in page.items() if k!='clean_reference'}
   self.invalidate();self.refresh()
   if not approved(self.project):self.prompt_layout()
   self.checkpoint()
   if self.tabs.index('current')==0:self.tabs.select(1)
  self.worker(job,done,answer_task=True)
 def invalidate(self):
  self.project['revision']+=1
  self.shell.set_dirty(True)
 def answer_tab(self):
  f=ttk.Frame(self.tabs,padding=(22,16));self.tabs.add(f,text='2 核对答案')
  ttk.Label(f,text='核对参考答案与题框',style='Title.TLabel').pack(anchor='w')
  self.answer_status=tk.StringVar()
  ttk.Label(f,textvariable=self.answer_status,style='Muted.TLabel').pack(anchor='w',pady=(4,8))
  b=ttk.Frame(f);b.pack(fill='x')
  from core.option_locator import run as locate_options
  from core.omr_ui import setup as setup_omr,quick_answers_dialog
  from core.curriculum_ui import backfill_dialog,edit_selected_curriculum
  for t,fn in [
   ('快速粘贴 / 批量填答案',lambda:quick_answers_dialog(self)),
   ('修改选中题',self.edit_question),
   ('查看 / 框选答题区',self.template_editor),
   ('核对涂卡选择题',lambda:setup_omr(self)),
   ('追加参考材料',lambda:self.import_files('context')),
   ('AI 补全选中缺答',self.supplement_answers),
  ]:
   ttk.Button(b,text=t,command=fn).pack(side='left',padx=(0,6))
  more,_=action_menu(b,'更多工具',[
   ('教师裁定并确认选中题',self.override_answers),
   ('新增漏识别小题',self.add_question),
   ('删除选中题',self.delete_question),
   ('补全课标与知识点标签',lambda:backfill_dialog(self)),
   ('查看 / 调整选中题标签',lambda:edit_selected_curriculum(self)),
   ('查看模型答案草稿',self.drafts),
   ('整页查看题框（保留 Max 原框）',self.show_layout_overview),
   ('当前扫描用作空白试题',self.use_current_clean_scan),
   ('用干净 PDF 自动定位',self.import_clean_reference),
   ('只用 Qwen4-Max 校对题框（保留答案，付费）',self.recheck_vision),
   ('讲评卷：定位选择题选项（Qwen4 Max，付费）',lambda:locate_options(self)),
   ('用当前模型局部重识别题组',self.redetect_layout),
  ])
  more.pack(side='right')
  footer=ttk.Frame(f);footer.pack(side='bottom',fill='x',pady=(10,0))
  self.answer_confirm=ttk.Button(footer,text='确认全部可用答案',command=self.bulk_answers)
  self.answer_confirm.pack(side='left',padx=(0,6))
  ttk.Button(footer,text='打开整页题框确认',command=self.template_editor).pack(side='left')
  self.trial_button=ttk.Button(footer,text='先试批一份',command=self.trial_first)
  self.answer_next=ttk.Button(footer,text='下一步：扫卷批改 →',command=self.grade_confirmed_stack)
  self.answer_next.pack(side='right')
  self.answer_detail=tk.StringVar()
  ttk.Label(f,textvariable=self.answer_detail,style='Muted.TLabel',wraplength=920).pack(side='bottom',fill='x')
  self.qtree=self.tree(f,['id','page','type','answer','state','reason'],['题号','页','题型','参考答案','状态','待处理原因'],[100,45,90,330,100,300]);self.qtree.bind('<Double-1>',lambda e:self.edit_question())
  self.qtree.configure(selectmode='extended')
  self.qtree.bind('<<TreeviewSelect>>',self.answer_selected)
  self.qtree.tag_configure('blocked',background=theme.GOLD_BG)
 def supplement_answers(self):
  if self.locked():return
  from core.answers import fill_missing_answers,needs_answer
  ids=self.qtree.selection()
  targets=[q for q in self.project['questions'] if q['id'] in ids and needs_answer(q)]
  if not targets:
   messagebox.showinfo('选择待处理题','请选择缺少资料、参考答案或评分规则的题目。可按住 Ctrl 多选。');return
  if not self.project['context']:
   messagebox.showinfo('缺少参考材料','请先点「追加参考材料」，上传这几题缺少的资料。');return
  if not messagebox.askyesno('仅补选中题',f'会发送题目与补充资料，为选中的 {len(targets)} 道待处理题补答案和评分规则。请确认所有发送页均已去除学生个人信息。此次请求可能计费。继续？'):return
  c=self.config();pages=self.answer_pages(copy.deepcopy(self.project['blank']))
  from core.subjects import math_work_enabled
  if math_work_enabled(self.project):c=dict(c,_math_work=True)
  instructions=self.instructions.get('1.0','end').strip()+subject_hint(self.project);targets=copy.deepcopy(targets)
  if mode:=self.project['blank'][0].get('answer_mode'):
   from core.answer_sources import preview,instructions as source_rules
   if not preview(self.root,pages,len(self.project['blank'])):return
   instructions+=source_rules(mode)
  def done(updates):
   resolved=0
   for q in self.project['questions']:
    change=updates.get(q['id'])
    if not change:continue
    q.update(change)
    if not q['needs_context']:resolved+=1
   if resolved:self.invalidate()
   self.refresh();self.qtree.selection_set(ids);self.answer_selected();self.checkpoint()
   messagebox.showinfo('补答完成',f'{resolved} 道题已补齐，请核对后确认。{len(targets)-resolved} 道题仍待处理。',parent=self.root.grab_current() or self.root)
  self.worker(lambda:fill_missing_answers(c,pages,targets,self.record,instructions),done,answer_task=True)
 def recheck_vision(self):
  if self.locked():return
  if not self.project['questions'] or not self.project['blank']:
   messagebox.showinfo('题框定位','请先导入试题并生成题目。');return
  if self.project['runs']:
   messagebox.showinfo('保留批改记录','这份作业已有批改结果，不再重排题框。可用新作业测试。');return
  from core.answer_sources import preview
  from core.vision_layout import route,_locate,reconcile
  from core.pdf_reference import layout_previews
  config=self.config()
  client=route(config,self.layout_key(config))
  if not client:
   messagebox.showinfo('百炼连接','请配置百炼 Key，并在第 1 步高级选项启用 Qwen4-Max。');return
  templates=self.project['blank']
  inputs=self.answer_pages(templates)[:len(templates)]
  if templates[0].get('answer_mode'):
   if not preview(self.root,inputs,len(inputs)):return
  elif not messagebox.askyesno('校对题框','将按面发送试题给百炼 Qwen4-Max，直接采用匹配的书写框，可能计费。请确认已去除个人信息。'):return
  qs=copy.deepcopy(self.project['questions'])
  progress=lambda text:self.events.put(('progress',text))
  def job():
   client['_cache']={}
   client['_cache_write']=None
   work=_locate(client,inputs,self.record,progress,qs)
   return reconcile(qs,(client,work),self.record,progress,templates,refresh_auto=True)
  def done(summary):
   if qs!=self.project['questions'] and messagebox.askyesno('校对结果',summary+'\n应用候选框并查看整页？参考答案和手动调整框保留，已确认的自动框会重新定位。'):
    self.project['questions']=qs
    self.invalidate();self.refresh();self.checkpoint()
    self.prompt_layout()
   else:
    self.status.set(summary)
    if qs==self.project['questions']:messagebox.showinfo('定位结果',summary+'。未匹配的题目保留原框，请检查。')
  self.worker(job,done)
 def show_layout_overview(self):
  if self.locked() or not self.project['blank']:return
  from core.pdf_reference import layout_previews
  from core.auto_layout import auto_layout
  from core.teacher_layout import aligned_samples, detects_coloured_answers, is_teacher_page
  if any(q.get('layout_source')=='qwen4_direct' for q in self.project['questions']):
   self.page_picker(layout_previews(self.project))
   return
  qs=copy.deepcopy(self.project['questions']);pages=copy.deepcopy(self.project['blank'])
  project={**self.project,'blank':pages}
  def job():
   progress=lambda msg:self.events.put(('progress',msg))
   rebuilt=False
   if not project.get('runs') and any(p.get('student_consensus') for p in pages):
    from core.answer_sources import rebuild_consensus_templates
    rebuilt=rebuild_consensus_templates(project,progress)
    if rebuilt:
     for q in qs:
      if q.get('layout_confirmed') or q.get('layout_source')=='manual':continue
      for k in ('layout_source','write_box','bbox','number_bbox','prompt_bbox',
                'read_region','choice_slot_box','auto_layout_note','anchor','ink_row_y'):
       q.pop(k,None)
   teacher=not pages[0].get('answer_mode') and bool(project.get('teacher_answer_source') or any(map(is_teacher_page,pages)) or
                                                  ('teacher_answer_source' not in project and detects_coloured_answers(pages)))
   result=auto_layout(qs,pages,progress,
                      teacher_answer_source=teacher,teacher_samples=aligned_samples(project) if teacher else None)
   return (*result,teacher,rebuilt)
  def done(result):
   out,report,teacher,rebuilt=result
   changed=rebuilt or out!=self.project['questions'] or any(old.get('teacher_layout')!=new.get('teacher_layout')
      for old,new in zip(self.project['blank'],pages))
   if changed:self.project['questions']=out;self.invalidate();self.project['calibrations']={}
   if teacher:self.teacher_answers.set(True)
   for target,page in zip(self.project['blank'],pages):
    if rebuilt:
     target.pop('image_ref',None)
     if 'image' in page:target['image']=page['image']
    target.update({k:page[k] for k in ('local_ocr','native_fields','teacher_layout','clean_reference','report_teacher_sheet','student_consensus','name') if k in page})
    if teacher:target.pop('paper_reference',None)
   self.project['auto_layout_report']=report;self.refresh();self.checkpoint();self.prompt_layout()
  self.worker(job,done)
 def use_current_clean_scan(self):
  if self.locked() or not self.project['blank']:return
  from core.reference_pair import STUDENT_REFERENCE,physical_scan
  if any(p.get('reference_kind')==STUDENT_REFERENCE for p in self.project['blank']):
   messagebox.showinfo('已按原卷定位','此模板已按学生原卷纸面定位，不需要再设为空白扫描。');return
  if self.project.get('teacher_answer_source') or any(p.get('teacher_layout') for p in self.project['blank']):
   messagebox.showinfo('教师答案卷','请用「整页查看题框（保留 Max 原框）」生成虚拟空白底图。');return
  if not messagebox.askyesno('使用当前题目页','确认当前题目页没有教师或学生手写答案？将直接作为空白参考，不需要PDF原文件。'):return
  pages=self.project['blank'];paper=self.paper_size()
  try:
   # Keep electronic geometry or existing manual frames; the image itself is unchanged.
   checks=[physical_scan(page,paper) for page in pages]
  except ValueError as exc:
   messagebox.showerror('不能作为实物空白稿',str(exc));return
  for page,verified in zip(pages,checks):
   page.update(paper_reference=verified['paper_reference'],pdf_mm=verified['pdf_mm'])
   page.pop('clean_reference',None)
  self.invalidate();self.project['calibrations']={}
  self.checkpoint();self.show_layout_overview()
 def import_clean_reference(self):
  if self.locked():return
  if not self.project['questions'] or not self.project['blank']:messagebox.showinfo('先准备题目','请先导入模板并生成或识别答案。');return
  path=filedialog.askopenfilename(filetypes=[('空白PDF原稿','*.pdf')])
  if not path:return
  from core.pdf_reference import attach_reference
  snapshot=copy.deepcopy(self.project)
  def done(result):
   count=result['mapped_count'];total=len(result['questions'])
   if not messagebox.askyesno('自动定位完成',f'已用PDF真实位置匹配{count}/{total}题，无模型调用。未匹配题保留原框。应用后保留答案和学生扫描页，旧批改结果需重批。是否应用并查看整页？'):return
   self.project['questions']=result['questions'];self.project['reference_report']=result['reference_report']
   for page,ref in zip(self.project['blank'],result['clean_reference']):
    if not page.get('paper_reference'):page['clean_reference']=ref
   self.invalidate();self.refresh();self.checkpoint()
   self.prompt_layout()
  self.worker(lambda:attach_reference(snapshot,path,lambda msg:self.events.put(('progress',msg))),done)
 def redetect_layout(self,ids=None,working_questions=None):
  if self.locked() or not self.project['questions']:return False
  from core.local_layout import redetect_groups,group_jobs
  qs=copy.deepcopy(working_questions if working_questions is not None else self.project['questions']);jobs=group_jobs(qs,ids)
  if not messagebox.askyesno('局部重识别位置',f'将识别{len(jobs)}个题组，每组最多一次模型请求，会计费；不会自动重试。不生成答案，其他组不重识别。完成后可预览，保存后旧批改需重新生成。继续？',parent=self.root.grab_current() or self.root):return False
  c=self.config();pages=copy.deepcopy(self.project['blank'])
  def done(out):
   from core.template_ui import TemplateEditor
   editor=TemplateEditor(self,questions=out)
   if ids:
    index=next((i for i,q in enumerate(out) if q['id'] in ids),0);editor.pick.current(index);editor.choose()
  self.worker(lambda:redetect_groups(c,qs,pages,self.record,lambda msg:self.events.put(('progress',msg)),ids),done,lambda:done(qs))
  return True
 def tree(self,parent,cols,heads,widths):
  frame=ttk.Frame(parent);frame.pack(fill='both',expand=True,pady=8)
  tr=ttk.Treeview(frame,columns=cols,show='headings',selectmode='browse');sc=ttk.Scrollbar(frame,orient='vertical',command=tr.yview);tr.configure(yscrollcommand=sc.set);tr.pack(side='left',fill='both',expand=True);sc.pack(side='right',fill='y')
  for c,h,w in zip(cols,heads,widths):tr.heading(c,text=h);tr.column(c,width=w,minwidth=50)
  return tr
 def answer_selected(self,e=None):
  ids=self.qtree.selection();qs=[q for q in self.project['questions'] if q['id'] in ids]
  self.answer_detail.set('\n'.join(q['label']+'：'+answer_reason(q)+'；模型提醒：'+str(q.get('review_note',''))+'；依据页：'+str(q.get('evidence_pages',[])) for q in qs[:3]))
 def override_answers(self):
  if self.locked():return
  ids=self.qtree.selection();qs=[q for q in self.project['questions'] if q['id'] in ids]
  from core.answers import can_bulk_confirm
  eligible=[q for q in qs if can_bulk_confirm(q,override=True)]
  if not qs:messagebox.showinfo('选择题目','请先选择题目，Ctrl/Shift可多选');return
  if not eligible:messagebox.showinfo('需单题核对','请双击题目，核对资料、参考答案和评分规则后逐题保存并确认。');return
  if messagebox.askyesno('教师裁定',f'确认选中{len(eligible)}题的答案和规则已足够，解除模型缺资料提示？另有{len(qs)-len(eligible)}题答案、规则不完整或资料状态异常，需单独处理。'):
   for q in eligible:
    from core.answers import confirm_rubric
    q['teacher_override_note']=q.get('context_note','');q['needs_context']=False;confirm_rubric(q)
   self.invalidate();self.refresh();self.checkpoint()
 def trial_first(self):
  if self.locked():return
  if not all(q.get('confirmed') for q in self.project['questions']):
   self.bulk_answers(trial=True)
  else:self.grade_confirmed_stack(trial=True)
 def bulk_answers(self,*,trial=False):
  if self.locked():return
  from core.answers import can_bulk_confirm
  qs=self.project['questions'];eligible=[q for q in qs if can_bulk_confirm(q)]
  scope='确认后只试批第一份未批作业。' if trial else ''
  if messagebox.askyesno('批量确认答案',f'{scope}将确认{len(eligible)}题；跳过{len(qs)-len(eligible)}道缺资料或答案不完整的题。请确认已核对答案和规则。继续？'):
   from core.answers import confirm_rubric
   for q in eligible:confirm_rubric(q)
   self.refresh();self.checkpoint()
   if self.project.get('teacher_stack_batch') and qs and all(q.get('confirmed') for q in qs):self.grade_confirmed_stack(trial=trial)
 def grade_confirmed_stack(self,*,trial=False):
  self.tabs.select(2)
  bid=self.project.get('teacher_stack_batch')
  if not bid:return
  from core.spot_check import ungraded
  first=next(iter(ungraded(self.project,bid)),None) if trial else next(
   (i for i,s in enumerate(self.project['submissions']) if s.get('batch_id')==bid and not s.get('excluded')),None)
  if first is None:
   messagebox.showinfo('试批','没有尚未批改的有效作业，请到第 4 步查看已有结果。')
   return
  self.stree.selection_set(str(first));self.stree.see(str(first))
  if trial:self.run_batch(True)
  else:self.status.set('答案已确认，请先在下方选择批改模式（快速 / 精准 / 经济），再点击「批改当前批次」。')
 def edit_question(self):
  if self.locked():return
  s=self.qtree.selection()
  if not s:return
  q=next(x for x in self.project['questions'] if x['id']==s[0]);self.question_dialog(q)
 def question_dialog(self,q,new=False):
  win=tk.Toplevel(self.root);win.title('答案与评分规则');win.transient(self.root)
  win.geometry(f'{min(820,win.winfo_screenwidth()-60)}x{min(730,win.winfo_screenheight()-90)}')
  win.grab_set();fields={}
  form=dialog_ui.form(win,14)
  for label,k in [('题号ID','id'),('所属练习','group'),('模板页码','page'),('题目显示编号','label'),('题型','type')]:
   row=ttk.Frame(form);row.pack(fill='x',pady=2);ttk.Label(row,text=label,width=15).pack(side='left');v=tk.StringVar(value=str(q.get(k,'')));ttk.Entry(row,textvariable=v,width=62,state='normal' if k!='id' or new else 'readonly').pack(side='left',fill='x',expand=True);fields[k]=v
  texts={}
  for label,k in [('题干 / 上下文','prompt'),('参考答案（允许多种合理答案）','answer'),('评分规则 / 缺失资料说明','rubric')]:
   ttk.Label(form,text=label).pack(anchor='w',pady=(6,2));t=tk.Text(form,height=4,wrap='word');t.pack(fill='x');t.insert('1.0',q.get(k,''));texts[k]=t
  missing=tk.BooleanVar(value=q.get('needs_context',False));ttk.Checkbutton(form,text='仍缺少必要资料（不能确认）',variable=missing).pack(anchor='w',pady=(6,2))
  ttk.Label(form,text='AI资料提示：'+q.get('context_note','')+('\n原合并答案：'+q['combined_answer_for_review'] if q.get('combined_answer_for_review') else ''),wraplength=750).pack(anchor='w')
  def save():
   try:
    d=copy.deepcopy(q)
    for k,v in fields.items():d[k]=v.get()
    d['page']=int(d['page'])
    for k,t in texts.items():d[k]=t.get('1.0','end').strip()
    d['needs_context']=missing.get()
    validate_questions({'questions':[d]},len(self.project['blank']))
    if missing.get() or not d['answer'] or not d['rubric']:raise ValueError('请补全答案与评分规则，解决缺失资料后再确认')
    if new and any(x['id']==d['id'] for x in self.project['questions']):raise ValueError('题号ID已存在')
    from core.answers import confirm_rubric
    confirm_rubric(d,individual=True)
    if not d['rubric']:raise ValueError('请填写实际评分规则。')
    if new:self.project['questions'].append(d)
    else:q.clear();q.update(d)
    self.invalidate();self.refresh();self.checkpoint();win.destroy()
   except Exception as e:messagebox.showerror('无法确认',str(e),parent=win)
  bar=dialog_ui.action_bar(win)
  ttk.Button(bar,text='取消',command=win.destroy).pack(side='left')
  ttk.Button(bar,text='保存并确认此题',style='Primary.TButton',command=save).pack(side='right')
 def add_question(self):
  if self.locked() or not self.project['blank']:return
  self.question_dialog({'id':'新增题'+str(len(self.project['questions'])+1),'page':1,'label':'','type':'','prompt':'','answer':'','rubric':'','bbox':[.1,.1,.9,.2],'mark_x':.94,'mark_y':.15,'needs_context':False},True)
 def delete_question(self):
  if self.locked():return
  s=self.qtree.selection()
  if s and messagebox.askyesno('删除','确定删除此题？旧结果将失效。'):self.project['questions']=[q for q in self.project['questions'] if q['id']!=s[0]];self.invalidate();self.refresh();self.checkpoint()
 def drafts(self):
  self.show_text('答案草稿（按模型保留）',json.dumps(self.project['drafts'],ensure_ascii=False,indent=2))
 def legacy_student_tab(self):
  f=ttk.Frame(self.tabs,padding=12);self.tabs.add(f,text='3 学生作业与批改')
  ttk.Label(f,text='每次导入一份提交。可以仅导入某几页；必须指定每张学生页对应哪张模板页。',wraplength=1100).pack(anchor='w')
  ttk.Button(f,text='导入一份学生作业 PDF / 图片',command=self.import_student).pack(anchor='w',pady=8)
  self.stree=self.tree(f,['name','pages','map'],['提交名称','页面数','对应模板页'],[350,100,500])
  bar=ttk.Frame(f);bar.pack(fill='x')
  ttk.Button(bar,text='查看页面',command=self.view_student).pack(side='left');ttk.Button(bar,text='用当前模型批改选中提交',command=self.run_grade).pack(side='left',padx=10)
  ttk.Label(f,text='同一提交可切换模型重复运行，每次结果独立保留。第一版逐份运行，避免批量意外消耗额度。').pack(anchor='w',pady=12)
 def import_student(self):
  if len(self.project['blank'])>2:
   from core.long_work import import_books
   return import_books(self)
  if self.locked():return
  paths=filedialog.askopenfilenames(filetypes=[('PDF与图片','*.pdf *.png *.jpg *.jpeg')])
  if not paths:return
  def job():
   pages=[]
   for path in paths:pages+=load_pages(path)
   if not pages:raise ValueError('未读取到有效页面')
   return pages
  def done(pages):
   win=tk.Toplevel(self.root);win.title('确认提交与页映射');win.transient(self.root);win.grab_set()
   body=dialog_ui.form(win,18)
   ttk.Label(body,text=f'已导入 {len(pages)} 页。请不要把不同学生误合成一份提交。',style='Title.TLabel').pack(anchor='w',pady=(0,10))
   selected=tk.StringVar(value=','.join(str(i+1) for i in range(len(pages))))
   ttk.Label(body,text='使用本次导入的哪些页？（如只取前两页填写 1,2）').pack(anchor='w')
   ttk.Entry(body,textvariable=selected,width=52).pack(fill='x',pady=(2,8))
   name=tk.StringVar(value='提交'+str(len(self.project['submissions'])+1))
   mp=tk.StringVar(value=','.join(str(i+1) for i in range(len(pages))))
   ttk.Label(body,text='提交名称（建议匿名编号）').pack(anchor='w')
   ttk.Entry(body,textvariable=name,width=52).pack(fill='x',pady=(2,8))
   ttk.Label(body,text='对应模板页，逗号分隔（例如学生 2 页对应模板 3、4 页：3,4）').pack(anchor='w')
   ttk.Entry(body,textvariable=mp,width=52).pack(fill='x',pady=(2,4))
   def accept():
    try:
     indices=[int(x.strip())-1 for x in selected.get().replace('，',',').split(',')]
     if not indices or len(set(indices))!=len(indices) or any(i<0 or i>=len(pages) for i in indices):raise ValueError('导入页选择错误')
     chosen=[pages[i] for i in indices]
     mapping=[int(x.strip()) for x in mp.get().replace('，',',').split(',')]
     if len(mapping)!=len(chosen) or len(set(mapping))!=len(mapping) or any(p<1 or p>len(self.project['blank']) for p in mapping):raise ValueError('映射页数、范围或重复值不正确')
     self.project['submissions'].append({'name':name.get(),'pages':chosen,'mapping':mapping});self.refresh();win.destroy()
    except Exception as e:messagebox.showerror('页映射错误',str(e),parent=win)
   bar=dialog_ui.action_bar(win)
   ttk.Button(bar,text='取消',command=win.destroy).pack(side='left')
   ttk.Button(bar,text='确认保存提交',style='Primary.TButton',command=accept).pack(side='right')
  self.worker(job,done)
 def view_student(self):
  s=self.stree.selection()
  if not s:messagebox.showinfo('选择纸张','请先选择列表中的一张纸');return
  selected=int(s[0]);sub=self.project['submissions'][selected]
  indices=[i for i,item in enumerate(self.project['submissions'])
           if item.get('batch_id')==sub.get('batch_id') and item.get('pages')]
  from core.scan_size import dimensions
  sheets=[(item['name'],[(('正面' if side==1 else '背面' if side==2 else f'第{side}面')+' '+dimensions(page),page)
                         for side,page in zip(item['mapping'],item['pages'])])
          for item in (self.project['submissions'][i] for i in indices)]
  if selected in indices:PageViewer(self.root,[],sheets=sheets,start=indices.index(selected))
 def page_picker(self,pages):
  if not pages:messagebox.showinfo('没有纸张','当前没有可查看的扫描页');return
  return PageViewer(self.root,pages)
 def run_grade(self):
  if self.locked():return
  s=self.stree.selection()
  if not s:return
  index=int(s[0]);sub=copy.deepcopy(self.project['submissions'][index]);qs=copy.deepcopy([q for q in self.project['questions'] if q['page'] in sub['mapping']])
  if not qs or any(not q.get('confirmed') for q in qs):messagebox.showerror('答案未确认','请逐题确认此提交涉及的全部参考答案');return
  if any(not any(q['page']==p for q in qs) for p in sub['mapping']):messagebox.showerror('题目不完整','某个映射页没有题目，请检查模板');return
  from core.teacher_layout import is_teacher_page,validate_template_layout_before_batch
  pages=self.project['blank']
  if self.project.get('teacher_answer_source') or any(map(is_teacher_page,pages)):
   issues=validate_template_layout_before_batch(self.project,pages,qs)
   if issues:self.show_layout_block(issues);return
  from core.layout_approval import approved
  if not approved(self.project):self.template_editor();return
  from core.subjects import apply_rules
  qs=apply_rules(self.project,qs)
  pure_omr=bool(qs) and all(q.get('omr_boxes') for q in qs)
  if pure_omr:
   c={'model':'本地涂卡识别','provider':'本地 OMR','_grading_mode':self.grading_mode.get(),'key':''}
   reviewer,scope=None,'issues'
  else:
   try:c,reviewer,scope=self.grade_connections()
   except ValueError as e:
    messagebox.showerror('检查模型设置',str(e));return
  if not pure_omr:
   audit=f'审核：{reviewer["model"]}（{SCOPES[scope]}）' if reviewer else '原模型复读疑点'
   if not messagebox.askyesno('发送学生卷',f'批改：{c["model"]}；{audit}。可能计费，是否继续？'):return
  rev=self.project['revision']
  from core.auto_review import grade_with_review
  from core.omr_pair import card_templates
  blank=copy.deepcopy(card_templates(self.project));paper=self.paper_size()
  def done(run):
   self.project['runs'].append({**run,'submission':index,'model':c['model'],'provider':c['provider'],'revision':rev,'time':time.strftime('%Y-%m-%d %H:%M:%S')});self.refresh();self.checkpoint();self.tabs.select(3)
   summary=run['auto_review_summary']
   self.progress_text.set(f'自动复读 {summary["attempted"]} 题，解决 {summary["resolved"]} 题；剩余 {summary["remaining"]} 题待核对。')
   if summary.get('error'):messagebox.showinfo('初判已保留','自动复核未完成：'+summary['error'])
  self.worker(lambda:grade_with_review(c,qs,blank,sub,paper,self.record,lambda txt:self.events.put(('progress',txt)),
                                      reviewer=reviewer,scope=scope),done)
 def review_tab(self):
  f=ttk.Frame(self.tabs,padding=(14,10));self.tabs.add(f,text='4 核对疑点')
  self.paper=tk.StringVar(value=','.join(map(str,self.equipment['paper'])))
  self.dx=tk.StringVar(value='0');self.dy=tk.StringVar(value='0')
  self.reviewpane=ReviewPane(f,self);self.reviewpane.pack(fill='both',expand=True)
  for v in [self.dx,self.dy,self.paper,self.grading_mode]:v.trace_add('write',self.sync_settings)
 def paper_settings(self):
  if self.locked():return
  win=tk.Toplevel(self.root);win.title('纸张与补偿');win.transient(self.root)
  opts=dialog_ui.form(win,16)
  ttk.Label(opts,text='纸张尺寸（mm）').grid(row=0,column=0,sticky='w',pady=4)
  from core.equipment import paper_picker
  field=ttk.Frame(opts);field.grid(row=0,column=1,sticky='ew',padx=(12,0))
  read_size=paper_picker(field,self.paper_size())
  for row,(label,var) in enumerate([('横向补偿（mm）',self.dx),('纵向补偿（mm）',self.dy)],1):
   ttk.Label(opts,text=label).grid(row=row,column=0,sticky='w',pady=4)
   ttk.Entry(opts,textvariable=var,width=12).grid(row=row,column=1,sticky='ew',padx=(12,0))
  def apply():
   try:size=read_size()
   except ValueError as exc:messagebox.showerror('纸型',str(exc),parent=win);return
   if size!=self.paper_size():
    from core.scan_size import change_stack_paper
    change_stack_paper(self.project,size)
    self.paper.set(','.join(map(str,size)))
    self.refresh();self.checkpoint()
    self.update_print_status()
   win.destroy()
  bar=dialog_ui.action_bar(win)
  ttk.Button(bar,text='取消',command=win.destroy).pack(side='left')
  ttk.Button(bar,text='完成',style='Primary.TButton',command=apply).pack(side='right')
  win.grab_set();win.focus_set()
 def refresh_paper_picker(self,new_run=None):
  from core.batching import review_entries,corner_marks
  entries=review_entries(self.project)
  active=self.reviewpane.run
  if getattr(self,'grading_task',False):
   entries=[e for e in entries if self.project['runs'][e[0]]['submission'] not in getattr(self,'grading_pending',())]
   if new_run and (not active or active['submission'] in self.grading_pending or
     self.project['submissions'][active['submission']].get('batch_id')!=self.grading_bid and self.tabs.index('current')!=3):
    active=new_run
  self.review_run_indices=[i for i,_ in entries]
  self.runbox['values']=[label for _,label in entries]
  if not entries:
   self.runvar.set('');return
  runs=self.project['runs']
  if new_run:corner_marks(self.project,new_run)
  else:
   for i,_ in entries:corner_marks(self.project,runs[i])
  selected=next((j for j,(i,_) in enumerate(entries) if active and runs[i]['submission']==active['submission']),0)
  self.runbox.current(selected)
 def get_run(self):
  i=self.runbox.current()
  if not 0<=i<len(self.review_run_indices):return None
  return self.project['runs'][self.review_run_indices[i]]
 def select_run_index(self,index):
  if index in self.review_run_indices:self.runbox.current(self.review_run_indices.index(index))
 def refresh_results(self):
  self.reviewpane.load(self.get_run())
 def viewer(self,page,r):
  if r is None:return self.page_picker([page])
  win=tk.Toplevel(self.root);win.title('原图与审核' if r else '页面原图');win.transient(self.root)
  win.geometry(f'{min(1150,win.winfo_screenwidth()-50)}x{min(900,win.winfo_screenheight()-80)}')
  left=ttk.Frame(win);can=tk.Canvas(left,bg=theme.CANVAS_BG);sy=ttk.Scrollbar(left,orient='vertical',command=can.yview);can.configure(yscrollcommand=sy.set);sy.pack(side='right',fill='y');can.pack(fill='both',expand=True)
  im=image_pil(page);im.thumbnail((820,1600));photo=ImageTk.PhotoImage(im);can.image=photo;can.create_image(0,0,anchor='nw',image=photo);can.configure(scrollregion=(0,0,im.width,im.height))
  if not r:
   left.pack(side='left',fill='both',expand=True);return
  right_wrap=ttk.Frame(win,padding=12);right_wrap.pack(side='right',fill='y')
  left.pack(side='left',fill='both',expand=True)
  draft=copy.deepcopy(r)
  save_bar=ttk.Frame(right_wrap);save_bar.pack(side='bottom',fill='x',pady=(8,0))
  right=ttk.Frame(right_wrap);right.pack(fill='both',expand=True)
  ttk.Label(right,text=r['id'],font=('',12,'bold')).pack(anchor='w')
  q=next(q for q in self.project['questions'] if q['id']==r['id'])
  ttk.Label(right,text='参考：'+q['answer'],wraplength=270).pack(anchor='w',pady=4)
  ttk.Label(right,text='学生转录（可纠正）').pack(anchor='w');tr=tk.Text(right,height=4,width=32);tr.pack(fill='x');tr.insert('1.0',r['transcription'])
  verdict=tk.StringVar(value=r['verdict']);ttk.Combobox(right,textvariable=verdict,values=['correct','incorrect','needs_review'],state='readonly',width=28).pack(pady=6)
  ttk.Label(right,text='判分说明').pack(anchor='w');reason=tk.Text(right,height=4,width=32);reason.pack(fill='x');reason.insert('1.0',r['reason'])
  ttk.Label(right,text='原始识别提示：'+r.get('note','')+'\n教师痕迹：'+r.get('teacher_marks',''),wraplength=270).pack(pady=6)
  ttk.Label(right,text='点击左侧图像设置该题批注落点。\n可用滚动条查看下半页。',wraplength=270).pack()
  pos=tk.StringVar();ttk.Label(right,textvariable=pos).pack()
  def draw():
   can.delete('mark');x=draft['mark_x']*im.width;y=draft['mark_y']*im.height;can.create_oval(x-7,y-7,x+7,y+7,outline='red',width=2,tags='mark');pos.set(f'落点：{draft["mark_x"]:.3f}, {draft["mark_y"]:.3f}')
  def click(e):
   x=can.canvasx(e.x)/im.width;y=can.canvasy(e.y)/im.height
   if 0<x<1 and 0<y<1:draft['mark_x']=x;draft['mark_y']=y;draw()
  can.bind('<Button-1>',click);draw()
  def save():
   if verdict.get()=='needs_review':messagebox.showerror('未解决','请先判断正确或错误，再标记审核完成',parent=win);return
   draft['transcription']=tr.get('1.0','end').strip();draft['verdict']=verdict.get();draft['reason']=reason.get('1.0','end').strip();draft['reviewed']=True;r.clear();r.update(draft);self.refresh_results();win.destroy()
  ttk.Button(save_bar,text='取消',command=win.destroy).pack(side='left')
  ttk.Button(save_bar,text='保存并标记已审核',style='Primary.TButton',command=save).pack(side='right')
 def export_pdf(self,preview):
  if self.locked():return
  run=self.get_run()
  if not run:return
  try:
   if run['revision']!=self.project['revision']:raise ValueError('答案已变更，请重新批改')
   sub=self.project['submissions'][run['submission']];w,h=map(float,self.paper.get().split(','))
   if not preview and sub.get('batch_id'):
    messagebox.showinfo('使用分面打印','批次请到第5步导出，确保移除纸张、首份确认和正反顺序一致。');return
   path=filedialog.asksaveasfilename(defaultextension='.pdf',initialfile='预览_勿补印.pdf' if preview else '仅红色批注.pdf',filetypes=[('PDF','*.pdf')])
   if not path:return
   run_copy=copy.deepcopy(run);sub_copy=copy.deepcopy(sub)
   blanks=self.project['blank'];bid=sub.get('batch_id')
   from core.print_reframe import print_frames,sheet_projection
   card_mode=self.project.get('card_mode')
   frames={s:print_frames(self.project,bid,s).get(sub.get('id')) for s in sub['mapping']}
   offsets={side:offset_for(self.project,bid,side) for side in sub['mapping']}
   from core.print_calibration import saved_calibration
   cals={side:(None if preview else saved_calibration(self.device_settings(),side,[w,h])) for side in sub['mapping']}
   marks=copy.deepcopy(self.mark_options)
   layout={'questions':copy.deepcopy(self.project.get('questions',[]))}
   def job():
    from core.engine import draw_overlay_pages
    from core.print_geometry import prepare_print_pdf
    with fitz.open() as doc:
     for idx,side in enumerate(sub_copy['mapping']):
      self.events.put(('progress',f'正在生成第 {idx+1}/{len(sub_copy["mapping"])} 页 PDF…'))
      projection,by_scan=sheet_projection(blanks[side-1],run_copy,sub_copy,side,[w,h],card_mode,frames[side])
      rows=[r for r in run_copy['results'] if r['page']==side]
      rows=classic_output_rows(rows,layout,marks,[w,h],run_copy)
      bgs=[run_copy.get('review_pages',{}).get(str(side),sub_copy['pages'][idx])] if preview else None
      if preview and projection is not None:bgs=[sub_copy['pages'][idx]]
      draw_overlay_pages(doc,rows,[side],w,h,*offsets[side],backgrounds=bgs,marks=marks,calibration=cals[side],projection=projection)
     prepare_print_pdf(doc,[w,h]);Path(path).write_bytes(doc.tobytes())
    return path
   self.worker(job,lambda out:self.status.set('已导出：'+out+'。打印选择实际大小100%，核对纸张与页序。'))
  except Exception as e:messagebox.showerror('不能导出',str(e))
 def compare_tab(self):
  win=tk.Toplevel(self.root);self.comparison_window=win
  win.withdraw();win.title('模型对照与调用记录')
  win.geometry(f'{min(900,win.winfo_screenwidth()-60)}x{min(630,win.winfo_screenheight()-90)}')
  win.transient(self.root);win.protocol('WM_DELETE_WINDOW',win.withdraw)
  f=ttk.Frame(win,padding=14);f.pack(fill='both',expand=True)
  row=ttk.Frame(f);row.pack(fill='x')
  ttk.Button(row,text='刷新比较',command=self.compare).pack(side='left')
  self.compare_scope=tk.StringVar(value='测试组合')
  choose=ttk.Combobox(row,textvariable=self.compare_scope,values=['测试组合','正式批改','全部结果'],state='readonly',width=12)
  choose.pack(side='left',padx=5);choose.bind('<<ComboboxSelected>>',lambda e:self.compare())
  self.compare_differences=tk.BooleanVar(value=True)
  ttk.Checkbutton(row,text='只列异常和分歧题',variable=self.compare_differences,command=self.compare).pack(side='left',padx=6)
  foot=ttk.Frame(f);foot.pack(side='bottom',fill='x',pady=(6,0))
  ttk.Button(foot,text='导出诊断记录（无密钥、无卷面图片）',command=self.export_diagnostics).pack(side='left',padx=(0,8))
  ttk.Button(foot,text='查看详细调用记录（无密钥）',command=lambda:self.show_text('调用记录',json.dumps(self.project['records'],ensure_ascii=False,indent=2))).pack(side='left')
  ttk.Button(foot,text='关闭',command=win.withdraw).pack(side='right')
  body=ttk.Frame(f);body.pack(fill='both',expand=True,pady=8)
  self.comparison=tk.Text(body,wrap='word');scroll=ttk.Scrollbar(body,command=self.comparison.yview)
  self.comparison.configure(yscrollcommand=scroll.set);scroll.pack(side='right',fill='y');self.comparison.pack(side='left',fill='both',expand=True)
 def show_comparison(self):
  self.compare()
  self.comparison_window.deiconify();self.comparison_window.lift()
 def export_diagnostics(self):
  path=filedialog.asksaveasfilename(defaultextension='.json',initialfile='GradeDesk_诊断记录.json',filetypes=[('JSON','*.json')])
  if not path:return
  from core.privacy import diagnostics
  Path(path).write_text(json.dumps(diagnostics(self.project['records']),ensure_ascii=False,indent=2),encoding='utf-8')
  messagebox.showinfo('已导出','已导出诊断记录，不含API密钥、卷面图片或模型答案正文。')
 def compare(self):
  from core.dual_review import comparison_text
  text=comparison_text(self.project,self.compare_scope.get(),self.compare_differences.get())
  self.comparison.delete('1.0','end');self.comparison.insert('1.0','\n'.join(text))
 def show_text(self,title,text):
  w=tk.Toplevel(self.root);w.title(title);w.transient(self.root)
  w.geometry(f'{min(950,w.winfo_screenwidth()-60)}x{min(700,w.winfo_screenheight()-90)}')
  bar=dialog_ui.action_bar(w)
  def copy_all():
   w.clipboard_clear();w.clipboard_append(text)
  ttk.Button(bar,text='复制全文',command=copy_all).pack(side='left')
  ttk.Button(bar,text='关闭',style='Primary.TButton',command=w.destroy).pack(side='right')
  frame=ttk.Frame(w,padding=8);frame.pack(fill='both',expand=True)
  t=tk.Text(frame,wrap='word');sc=ttk.Scrollbar(frame,command=t.yview)
  t.configure(yscrollcommand=sc.set);sc.pack(side='right',fill='y');t.pack(side='left',fill='both',expand=True)
  t.insert('1.0',text)
 def refresh(self):
  scan_window=getattr(self,'batch_scan_window',None)
  if scan_window and scan_window.winfo_exists():
   project,pending,page_count=scan_window.scan_context
   if project is not self.project or pending is not self.project.get('pending_scan') or len(self.project['blank'])!=page_count:
    scan_window.destroy()
  selected=self.stree.selection();runindex=self.runbox.current()
  self.blank_list.delete(0,'end')
  from core.scan_size import dimensions
  for i,p in enumerate(self.project['blank']):self.blank_list.insert('end',f'模板 {i+1}：'+p['name']+'  '+dimensions(p))
  for i,p in enumerate(self.project['context']):self.blank_list.insert('end',f'参考 {i+1}：'+p['name'])
  self.update_setup_actions()
  self.notes.delete('1.0','end');self.notes.insert('1.0',self.project['notes'])
  self.qtree.delete(*self.qtree.get_children())
  questions=self.project['questions'];pending=sum(not q.get('confirmed') for q in questions)
  ready=bool(questions) and not pending
  self.answer_status.set(f'{len(questions)-pending} / {len(questions)} 题已确认。双击题目可修改答案和判分规则。'
   if questions else '请先在第 1 步导入试题并识别答案。')
  guided=bool(self.project.get('teacher_stack_batch'))
  from core.spot_check import ungraded
  if guided and questions and ungraded(self.project,self.project['teacher_stack_batch']):
   self.trial_button.pack(side='right',padx=6)
  else:self.trial_button.pack_forget()
  self.answer_confirm.configure(style='Primary.TButton' if pending else 'TButton',state='normal' if pending else 'disabled',
   text='确认可用答案并批改整叠' if guided else '确认全部可用答案')
  self.answer_next.configure(style='Primary.TButton' if ready else 'TButton',state='normal' if ready else 'disabled',
   text='开始批改这叠作业 →' if guided else '下一步：扫卷批改 →')
  for q in self.project['questions']:self.qtree.insert('','end',iid=q['id'],values=(q['id'],q['page'],q['type'],q['answer'],'已确认' if q.get('confirmed') else ('需处理' if q.get('needs_context') or not q.get('answer') or not q.get('rubric') else '可确认'),answer_reason(q)),tags=('blocked',) if not q.get('confirmed') and (q.get('needs_context') or not q.get('answer') or not q.get('rubric')) else ())
  self.stree.delete(*self.stree.get_children())
  classes={b['id']:b.get('classroom') for b in self.project.get('batches',[])}
  from core.scan_size import scan_problem,paper_status
  if scan_problem(self.project['blank'],teacher=True):
   self.repair_teacher.pack(side='right',padx=6)
  else:self.repair_teacher.pack_forget()
  for i,s in enumerate(self.project['submissions']):self.stree.insert('','end',iid=str(i),values=(s['name'],self.paper_class_label(s,classes.get(s.get('batch_id'))),len(s['pages']),paper_status(s)))
  self.refresh_paper_picker()
  if selected and self.stree.exists(selected[0]):self.stree.selection_set(selected)
  elif self.stree.get_children():self.stree.selection_set(self.stree.get_children()[0])
  self.refresh_batch_class()
  self.refresh_results();self.compare();self.refresh_print_batches()
  self.shell.refresh_title();self.shell.refresh_navigation()
 def save(self):
  if self.locked():return
  if self.path:return self.save_to(self.path)
  if getattr(self,'workspace_folder',None) and 'workspace_class_id' in self.project and has_content(self.project):
   return self.save_to(new_assignment_path(self.workspace_folder,self.project))
  return self.save_as()
 def save_as(self):
  if self.locked():return
  path=filedialog.asksaveasfilename(defaultextension='.gradedesk.json',initialfile=Path(self.path).name if self.path else '作业项目.gradedesk.json')
  if path:return self.save_to(path)
 def save_to(self,path):
  if Path(path).resolve()==self.autosave_path.resolve():
   messagebox.showerror('请选择其他文件名','这个位置用于恢复草稿。');return False
  try:
   old_path=self.path
   old_base=getattr(self,'_review_file_baseline',None)
   same_path=bool(old_path and Path(old_path).resolve()==Path(path).resolve())
   self.sync_settings(redraw=False);project_id(self.project)
   sidecar=getattr(self,'_review_sidecar_baseline',None) if same_path else None
   saved=write_project(path,self.project,expected_base=old_base if same_path else None,expected_sidecar=sidecar)
   clear_review_edits_if_matches(path,sidecar)
   if old_path and not same_path:
    clear_merged_review_edits(old_path,self.project,old_base)
   self.path=path;self._review_file_baseline=saved;self._review_sidecar_baseline=None
   clear_draft(self.autosave_path,self.project);self.status.set('项目已保存。')
   if shell:=getattr(self,'shell',None):
    shell.set_dirty(False);shell.remember(path)
    if shell.home and has_content(self.project):shell.activate(0)
   return True
  except (OSError,ValueError) as e:messagebox.showerror('保存失败',str(e))
  return False
 def recover_draft(self):
  if self.path or has_content(self.project) or not self.autosave_path.exists():return
  try:
   notices=[]
   data,before,sidecar=_read_snapshot(self.autosave_path,notices)
   if has_content(data) and messagebox.askyesno('恢复草稿','找到上次未正式保存的项目。现在恢复？'):
    verify_review_snapshot(self.autosave_path,data,before,sidecar)
    self.load_into_app(data,None)
    self.status.set(notices[-1] if notices else '草稿已恢复。请点击「保存」选择正式项目文件。')
  except (OSError,ValueError) as e:messagebox.showerror('无法恢复草稿',str(e))
 def load_into_app(self,data,path,*,baseline=None,sidecar=None):
  from core.answers import confirm_rubric
  for q in data.get('questions',()):
   if q.get('confirmed'):confirm_rubric(q)
  try:self.local_preferences.inherit_devices(data.get('settings'))
  except (OSError,ValueError):self.status.set('设备设置未能保存到本机，当前项目仍可使用原配置。')
  from core.review_cleanup import repair_saved_review
  fixed,_=repair_saved_review(data)
  self._review_file_baseline=baseline if path else None
  self._review_sidecar_baseline=sidecar if path else None
  self.reviewpane.history.clear()
  scan_window=getattr(self,'batch_scan_window',None)
  if scan_window and scan_window.winfo_exists():scan_window.destroy()
  self.close_print_calibration();self.close_stat_sheet();self.project=data;self.refresh_subject();seed_layout(self.project['questions']);self.path=path;self.reviewpane.run=None;self.teacher_answers.set(bool(data.get('teacher_answer_source')));self.restore_settings();self.refresh()
  if path or has_content(self.project):self.shell.activate(0)
  else:self.shell.show_welcome()
  self.shell.set_dirty(bool(fixed or (path and Path(path).with_name(Path(path).name+'.review.json').exists())))
  if fixed:self.status.set(f'已解除 {fixed} 处已有明确证据的旧核对提示。')
 def save_before_replacing(self):
  if not has_content(self.project):return True
  if 'workspace_class_id' in self.project:return bool(self.save())
  choice=messagebox.askyesnocancel('保存当前项目','是否先保存当前项目？',parent=self.root)
  if choice is True:return bool(self.save())
  return choice is False
 def open(self):
  if self.locked():return
  initial={'initialdir':self.workspace_folder} if self.workspace_folder.is_dir() else {}
  path=filedialog.askopenfilename(filetypes=[('GradeDesk项目','*.json')],**initial)
  if path:return App.open_project(self,path)
 def open_project(self,path):
  if self.locked():return
  try:
   notices=[]
   data,before,sidecar=_read_snapshot(path,notices)
   if self.save_before_replacing():
    selected=Path(path).resolve()
    if self.path and Path(self.path).resolve()==selected:
     notices.clear();data,before,sidecar=_read_snapshot(path,notices)
    # “保存当前项目”对话框可能长时间停留。安装数据前再核验，绝不将旧内容绑定到新摘要。
    baseline=verify_review_snapshot(path,data,before,sidecar)
    template=data.pop('card_template',False)
    if template:data.pop('project_id',None)
    self.load_into_app(data,None if template or selected==self.autosave_path.resolve() else path,
                       baseline=baseline,sidecar=None if notices else sidecar)
    if self.path and getattr(self,'shell',None):self.shell.remember(self.path)
    if notices:self.status.set(notices[-1])
  except FileNotFoundError:messagebox.showerror('找不到项目','请同步到本机，或点击「打开」选择项目的新位置。')
  except ImageAssetError as e:messagebox.showerror('无法读取项目资源',str(e))
  except OSError as e:messagebox.showerror('打开失败',str(e))
  except Exception as e:messagebox.showerror('打开失败','请使用本程序保存的可信项目文件。'+str(e))
 def new(self):
  if self.locked():return
  if self.save_before_replacing():
   data=new_project()
   data.setdefault('settings',{})['paper']=self.equipment['paper'][:]
   self.load_into_app(data,None);self.refresh_subject(True);self.tabs.select(0)
 def close(self):
  if getattr(self,'feed_cancel',None) is not None:
   self.feed_cancel.set()
   self.status.set('正在停止扫描，请等进纸停止后再退出。')
   return
  if self.root.state()=='iconic':self.root.deiconify()
  if self.scan_busy:
   if not getattr(self,'close_after_scan',False) and messagebox.askyesno('扫描进行中','扫描或导入返回后先保存草稿，再退出 GradeDesk？',parent=self.root):
    if self.scan_busy:
     self.close_after_scan=True;self.status.set('扫描或导入结束后将退出')
    else:self.root.after_idle(self.close)
   return
  if self.busy and not messagebox.askyesno('任务进行中','关闭会丢失尚未保存结果，已发出的请求仍可能计费。确定关闭？',parent=self.root):return
  if not self.busy and not self.save_before_replacing():return
  self.exiting=True
  for timer in (self.poll_id,getattr(self,'heartbeat_id',None)):
   if timer:self.root.after_cancel(timer)
  self.root.destroy()
 def help(self):self.show_text('使用说明',(ROOT/'先读这里.md').read_text(encoding='utf-8'))

def run_classic():
 theme.enable_windows_dpi()
 root=tk.Tk();application=App(root)
 if sys.platform=='darwin':
  try:root.createcommand('::tk::mac::Quit',application.close)
  except tk.TclError:pass
  if not root.tk.call('info','commands','::tk::unsupported::MacWindowStyle'):
   root.createcommand('::tk::unsupported::MacWindowStyle',lambda *args:None)
  root.after_idle(lambda:(root.lift(),root.focus_force()))
 root.mainloop()

if __name__=='__main__':run_classic()
