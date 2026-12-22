"""Data-only rubric presets. Existing projects without a preset retain their grading rules."""
import json
import re
from pathlib import Path

def preset(name, rule):
    return dict(schema=1,name=name,version='1.0',rule=rule)

BUILTINS=[preset('英语',''),preset('通用','按题干要求和教师标准判分，不额外要求英文拼写。'),
          preset('语文','区分默写与阅读理解。默写逐字核对，阅读按要点接受合理同义表达。'),
          preset('数学','区分结果题与过程题。接受等值表达，核对单位和题目要求，不确定等价性时交教师。')]

def validate(obj):
    if (not isinstance(obj,dict) or set(obj)!={'schema','name','version','rule'} or
        type(obj['schema']) is not int or obj['schema']!=1 or
        not all(isinstance(obj[k],str) for k in ('name','version','rule')) or
        not re.fullmatch(r'[\w· -]{1,32}',obj['name']) or not obj['name'].strip() or
        not re.fullmatch(r'\d{1,4}(?:\.\d{1,4}){1,2}',obj['version']) or
        len(obj['rule'])>1200 or any(ord(c)<32 and c!='\n' for c in obj['rule'])):
        raise ValueError('学科包格式错误，请使用版本 1 的规则模板。')
    return obj.copy()

def load(path):
    with Path(path).open('rb') as f:
        raw=f.read(16385)
    if len(raw)>16384:raise ValueError('学科规则包不能超过 16 KB。')
    return validate(json.loads(raw.decode('utf-8-sig')))

def hint(project):
    pack=project.get('subject_pack')
    if not pack:return ''
    obj=validate(pack)
    return ('\n学科规则（服从本题教师要求）：'+obj['name']+' · '+obj['rule']) if obj['rule'] else ''

def apply_rules(project,questions):
    extra=hint(project)
    if not extra:return questions
    out=[]
    for q in questions:
        rubric=q.get('rubric') or ''
        out.append(dict(q,rubric=rubric) if extra in rubric else dict(q,rubric=rubric+extra))
    return out

def title(pack):
    return pack['name']+' v'+pack['version']

def mount(app,parent):
    from tkinter import ttk,filedialog,messagebox
    from core.local_preferences import _read_dict
    opts=_read_dict(app.local_preferences.path)
    packs={title(p):p for p in BUILTINS}
    for p in opts.get('subject_packs',[]) if isinstance(opts.get('subject_packs'),list) else []:
        try:packs.setdefault(title(validate(p)),p)
        except ValueError:continue
    default=opts.get('default_subject')
    if not isinstance(default,str) or default not in packs:default=title(BUILTINS[0])
    row=ttk.Frame(parent);row.pack(fill='x',pady=4)
    ttk.Label(row,text='本次学科').pack(side='left')
    box=ttk.Combobox(row,state='readonly',width=23)
    box.pack(side='left',padx=8)
    def refresh(new=False):
        if new:app.project['subject_pack']=packs[default].copy()
        p=app.project.get('subject_pack')
        box.configure(values=list(packs))
        box.set(title(p) if p else '原项目规则')
    def choose(p):
        nonlocal default
        if app.locked() or app.project.get('questions') or app.project.get('runs'):
            refresh()
            messagebox.showinfo('学科已锁定','为保留已有答案和批改结果，请在新作业识别前选择学科。')
            return
        key=title(p)
        if key in packs and packs[key]!=p:raise ValueError('同名同版本已有不同规则，请提高版本号。')
        saved={**packs,key:p}
        app.local_preferences._update(default_subject=key,subject_packs=[x for x in saved.values() if x not in BUILTINS])
        default=key
        packs.update(saved)
        refresh(True)
        if app.path:app.checkpoint()
    def select(event):
        try:choose(packs[box.get()])
        except (OSError,ValueError) as exc:
            refresh();messagebox.showerror('学科设置失败',str(exc))
    def import_pack():
        path=filedialog.askopenfilename(filetypes=[('学科包','*.gradedesk-subject.json')])
        if not path:return
        try:
            p=load(path)
            if messagebox.askyesno('核对规则后导入',title(p)+'\n'+p['rule']+'\n规则将用于联网判分。设为默认学科？'):choose(p)
        except (OSError,ValueError) as exc:messagebox.showerror('导入失败',str(exc))
    box.bind('<<ComboboxSelected>>',select)
    ttk.Button(row,text='导入学科规则',command=import_pack).pack(side='left')
    app.refresh_subject=refresh
    refresh(True)
