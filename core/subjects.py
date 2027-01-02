"""Data-only rubric presets. Existing projects without a preset retain their grading rules."""
import json
import re
from pathlib import Path

def preset(name, rule, version='1.0'):
    return dict(schema=1,name=name,version=version,rule=rule)


LEGACY_PRESETS = [
    preset('语文','区分默写与阅读理解。默写逐字核对，阅读按要点接受合理同义表达。'),
    preset('数学','区分结果题与过程题。接受等值表达，核对单位和题目要求，不确定等价性时交教师。'),
]


def is_preset(project, name, version):
    pack=project.get('subject_pack')
    return any(p['name']==name and p['version']==version and p==pack for p in BUILTINS)


def math_work_enabled(project):
    return not project.get('card_mode') and is_preset(project, '数学', '1.2')


def available_packs(prefs):
    """已安装的自定义包与新增预设重名时，保留原包及原默认选项。"""
    packs={title(p):p for p in BUILTINS}
    custom=prefs.get('subject_packs')
    for raw in custom if isinstance(custom,list) else []:
        try:pack=validate(raw)
        except ValueError:continue
        key=title(pack)
        if key not in packs or packs[key] in _SHARED:
            packs[key]=pack
    return packs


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

# 只加载随程序交付的指定文件，用户自定义包仍通过显式导入处理。
def _bundled_presets():
    folder=Path(__file__).resolve().parent.parent/'subjects'
    for stem,name,version in (('chinese','语文','1.2'),('math','数学','1.2'),
                              ('history','历史','1.2'),('civics','道德与法治','1.0')):
        pack=load(folder/(stem+'.gradedesk-subject.json'))
        if pack['name']!=name or pack['version']!=version:
            raise ValueError(f'内置{name}规则包版本不匹配，请重新安装。')
        yield pack


SUBJECT_PRESETS=list(_bundled_presets())
# 旧项目按原快照发送一次共享规则，仍保留原有的比较符号转录提示。
_MATH_11=load(Path(__file__).resolve().parent.parent/'subjects/math-v1.1.gradedesk-subject.json')
LEGACY_PRESETS.append(_MATH_11)
_SHARED=SUBJECT_PRESETS+[_MATH_11]
BUILTINS=[preset('英语',''),preset('通用','按题干要求和教师标准判分，不额外要求英文拼写。'),
          *SUBJECT_PRESETS,*LEGACY_PRESETS]


def hint(project):
    pack=project.get('subject_pack')
    if not pack:return ''
    obj=validate(pack)
    return ('\n学科规则（服从本题教师要求）：'+obj['name']+' · '+obj['rule']) if obj['rule'] else ''

def uses_shared_rules(project):
    """单题复核与批改按项目快照使用同一规则，包含旧版内置数学。"""
    return project.get('subject_pack') in _SHARED

def apply_rules(project,questions):
    extra=hint(project)
    # 项目文件中的同名字段一律不作为指令。标记只在本次批改的题目副本间传递。
    metadata=('_grading_preset','_grading_suffix')
    if any(any(k in q for k in metadata) for q in questions):
        questions=[{k:v for k,v in q.items() if k not in metadata} for q in questions]
    pack=project.get('subject_pack')
    if uses_shared_rules(project):
        return [dict(q,_grading_preset=title(pack)) for q in questions]
    if not extra:return questions
    out=[]
    for q in questions:
        rubric=q.get('rubric') or ''
        if not rubric.endswith(extra):
            rubric+=extra
        out.append(dict(q,rubric=rubric,_grading_suffix=extra))
    return out

def title(pack):
    return pack['name']+' v'+pack['version']


def question_hint(q):
    key=q.get('_grading_preset')
    if not key:return ''
    pack=next((p for p in _SHARED if title(p)==key),None)
    return hint({'subject_pack':pack}) if pack else ''


def reading_hint(questions):
    """转录阶段仅提示观察要点，不给出参考答案和评分规则。"""
    hints=[]
    for q in questions:
        key=q.get('_grading_preset')
        kind=q.get('type') or ''
        if key in ('数学 v1.1','数学 v1.2') and re.search('比较|大小|填符号|比一比|关系符号|不等号',kind):
            hints.append('比较题按本空手写的尖端方向和横线条数转录 <、>、=，不可根据算式推测。笔画不全或涂改难辨时标 uncertain。')
        if key=='数学 v1.2' and re.search('应用|解决问题|解答|计算|列式|简算|竖式|口算|填空',kind):
            hints.append('数学只转录本题手写。先看末行，按笔画逐位辨认答案末位、符号和单位，再从上到下原样记录，算错也照抄，不可用算式推测结果。分数线只表示分数。留意右侧、下方另写的答句及第二问。排除印刷题干、旁题、明确作废的过程。写过有效步骤就不算空白。关键量、末位、必需步骤、作答归属不清或可能截断时标 uncertain，说明具体位置。仅重复的非关键叙述字迹潦草、工整度或靠近图边，不影响明确的有效作答时无需标疑。')
        if key=='数学 v1.2' and q.get('layout_source')=='math_problem':
            if '开放' in kind or '自拟' in kind or '提出一个' in str(q.get('prompt','')):
                hints.append('自拟问题要同时转录手写问题和解答，留意开头的汉字二、三与符号的区别。问句与答句冲突时重新看笔画，不能确定时标 uncertain。')
            hints.append('本题从印刷主编号开始。图边可能带上前题末笔或下一题印刷行，勿计入。只在本题明确另写了整份新答案时标 replaced，约分、取消某个中间步骤、单位描粗不是整题改写。')
        if key=='语文 v1.2':
            if re.search('作文|习作|写话|写作',kind):
                hints.append('按书写顺序逐字转录保留的正文，保留标点，不补写，不抄作废文字。明显缺页、关键涂改难辨时在 note 注明。')
            if '拼音' in kind:
                hints.append('逐音节保留学生写下的拼音和声调位置，不按英文拼写纠正。')
    return ' '.join(dict.fromkeys(hints))


def grading_prompt(base,questions,data):
    """共享学科要求在每次请求中只出现一次，保留逐题评分细则及末行 JSON。"""
    by_id={q['id']:q for q in questions}
    hints=[question_hint(by_id[row['id']]) for row in data]
    if any(hints):
        shared=hints[0] if len(set(hints))==1 else ''
        base+=shared
        data=[{**row,'type':by_id[row['id']].get('type',''),
               **({'subject_rule':rule} if rule and not shared else {})}
              for row,rule in zip(data,hints)]
    return base+'\n'+json.dumps(data,ensure_ascii=False)

def mount(app,parent):
    from tkinter import ttk,filedialog,messagebox
    from core.local_preferences import _read_dict
    opts=_read_dict(app.local_preferences.path)
    packs=available_packs(opts)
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
