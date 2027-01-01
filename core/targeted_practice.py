"""Generate anonymous targeted exercises and printable local exports."""
from html import escape
import json
from pathlib import Path
import re

import fitz

from core import engine
from core.curriculum import DOMAINS, LEVELS, TAG_CHOICES, canonical_word, tidy
from core.learning_atoms import weak_atoms, weighted_mastery


def _metadata(target):
    tags={k:target[k] for k in TAG_CHOICES if target.get(k)}
    if tags:
        tags['cognitive_level']=LEVELS[1]
    return dict(curriculum_tags=tags,knowledge_atoms=[{
        'atom_type':target['atom_type'],'atom_key':target['atom_key'],'label':target['atom_label'],
        'target_word':target.get('target_word',''),'distractor_traps':{},
        'dictation_hint':target.get('dictation_hint','')} ])


def dictation_items(masteries, limit):
    items=[]
    for target in weak_atoms(masteries,{'word_spelling'}):
        word=canonical_word(target.get('target_word') or target['expected'])
        if not word:
            continue
        hint=re.sub(r"[A-Za-z]+(?:[-'][A-Za-z]+)*",'',target.get('dictation_hint','')).strip(' ·，,')
        items.append(dict(prompt=hint or '听写教师朗读的单词', answer=word, explanation='按标准拼写核对。',
                          type='单词默写',**_metadata(target)))
    return items[:limit]


def practice_targets(masteries):
    return weak_atoms(masteries,{'grammar_point','reading_clue'})[:3]


def practice_prompt(targets,count):
    if not 5<=count<=10 or not 1<=len(targets)<=3:
        raise ValueError('需要 1–3 个薄弱考点，题量为 5–10 道。')
    scope=[dict(atom_key=t['atom_key'],label=t['atom_label'],grade_band=t.get('grade_band',''),
                errors=dict(t['error_counts'].most_common(4))) for t in targets]
    return (f'按所给英语知识点出 {count} 道变式练习，每个知识点至少一题，使用新语境。'
            '题面包含全部必要语篇及选项，一题只要求一项简短作答。题面不含答案和解析。'
            '答案可确定并与题面相符，解析说明所用语法或文中线索。'
            '只返回 JSON 对象 items。每项含 atom_key（从输入原样复制）、type、prompt、answer、explanation。\n'
            '匿名考点和错因分布：'+json.dumps(scope,ensure_ascii=False))


def generate_practice(config,targets,count,record):
    raw,rec=engine.call_model(config,practice_prompt(targets,count),[])
    rec['stage']='靶向变式练习';record(rec)
    found=engine.parse_json(raw,rec).get('items')
    known={t['atom_key']:t for t in targets}
    if not isinstance(found,list) or len(found)!=count:
        raise ValueError(f'模型未返回完整的 {count} 道练习，请重新生成。')
    out=[]
    seen_prompts=set()
    for item in found:
        key=item.get('atom_key') if isinstance(item,dict) else None
        if not isinstance(key,str) or key not in known:
            raise ValueError('模型返回了未指定的考点。')
        values={k:tidy(item.get(k),max_chars) for k,max_chars in
                (('prompt',2200),('answer',350),('explanation',850),('type',35))}
        if not all(values[k] for k in ('prompt','answer','explanation')):
            raise ValueError('练习缺少题干、答案或解析。')
        prompt_key=values['prompt'].casefold()
        if prompt_key in seen_prompts:
            raise ValueError('模型生成了重复题面，请重新生成。')
        seen_prompts.add(prompt_key)
        out.append({**_metadata(known[key]),**values,'type':values['type'] or '变式练习','requires_answer_review':True})
    if {r['knowledge_atoms'][0]['atom_key'] for r in out}!=set(known):
        raise ValueError('模型漏掉了指定考点。')
    return out


def _practice_document(items,paper,title,include_answers=False):
    from core.stat_sheet import Canvas, wrap
    if not items:
        raise ValueError('当前范围没有可出的练习。')
    w,h=[mm*72/25.4 for mm in paper]
    pdf=fitz.open()
    font=fitz.Font('china-s')
    margin=33
    y=h
    canvas=None
    questions=[]
    def new_page(heading,teacher=False):
        nonlocal canvas,y
        if canvas is not None:
            canvas.finish()
        canvas=Canvas(pdf.new_page(width=w,height=h),font)
        canvas.text(margin,margin+14,heading,17)
        if not teacher:
            canvas.text(margin,margin+34,'姓名：________________    学号：________',11)
        y=margin+(43 if teacher else 61)
    def write(lines,x):
        nonlocal y
        for line in lines:
            if y+16>h-margin:
                new_page(title)
            canvas.text(x,y,line,11)
            y+=16
    for i,item in enumerate(items,1):
        lines=wrap(item['prompt'],font,11,w-2*margin-22)
        if margin+61+16*len(lines)+36>h-margin:
            pdf.close()
            raise ValueError(f'第 {i} 题题干超过一页，请减少题干长度后重新生成。')
        if y+16*len(lines)+36>h-margin:
            new_page(title)
        number_page=len(pdf)
        number_y=y
        canvas.text(margin,y,f'{i}.',11)
        write(lines,margin+22)
        y+=5
        line_y=y+14
        canvas.page.draw_line((margin+22,line_y),(w-margin-10,line_y),color=(.5,.55,.60),width=.6)
        box=[(margin+22)/w,(line_y-17)/h,(w-margin-10)/w,(line_y+3)/h]
        nbox=[margin/w,(number_y-12)/h,(margin+21)/w,(number_y+3)/h] if number_page==len(pdf) else None
        questions.append(dict(id=f'Q{i}',label=str(i),group=title,page=len(pdf),type=item['type'],
                              prompt=item['prompt'],answer=item['answer'],rubric=item['explanation'],
                              needs_context=False,confirmed=not item.get('requires_answer_review',False),
                              layout_confirmed=True,layout_source='manual',
                              bbox=box,write_box=box,number_bbox=nbox,
                              curriculum_tags=item['curriculum_tags'],knowledge_atoms=item['knowledge_atoms']))
        y=line_y+13
    if include_answers:
        new_page('参考答案与解析',teacher=True)
        for i,item in enumerate(items,1):
            if y+16>h-margin:
                new_page('参考答案与解析',teacher=True)
            for line in wrap(f"{i}. {item['answer']}　{item['explanation']}",font,11,w-2*margin):
                if y+16>h-margin:
                    new_page('参考答案与解析',teacher=True)
                canvas.text(margin,y,line,11)
                y+=16
            y+=8
    canvas.finish()
    try:pdf.subset_fonts()
    except (RuntimeError,ValueError,ImportError):pass
    try:return pdf.tobytes(deflate=True,garbage=3),questions
    finally:pdf.close()


def write_practice_pdf(path,items,paper,title,include_answers=False):
    data,_=_practice_document(items,paper,title,include_answers)
    Path(path).write_bytes(data)


def _project_from_pdf(data,questions,paper,title):
    """题框和页码由排版器提供。项目只保存学生卷，不保存教师版。"""
    from core.project_store import new_project
    project=new_project()
    blank=engine.pdf_pages(data,title+'.pdf')
    project.update(blank=blank,questions=questions,
                   settings={'paper':list(paper),'printer_offset':[0,0],'batch_offsets':{}},layout_engine_version=86)
    return project


def write_practice_project(path,items,paper,title):
    from core.project_store import write_project,clear_review_edits
    data,questions=_practice_document(items,paper,title)
    project=_project_from_pdf(data,questions,paper,title)
    first=project['blank'][0]
    width,height=first['native_size']
    first['header_box']=[30/width,52/height,(width-30)/width,76/height]
    write_project(path,project)
    clear_review_edits(path)


def write_profile_html(path,student,rows,masteries):
    from core.learning_profile import english_profile_rows
    from core.learning_atoms import atom_mastery
    english = english_profile_rows(rows)
    if len(english) != len(rows):
        rows = english
        masteries = atom_mastery(rows)
    sections=[]
    def section(title,items):
        lines=''.join(f'<li>{escape(item)}</li>' for item in items)
        sections.append(f'<h2>{title}</h2>'+ (f'<ul>{lines}</ul>' if lines else '<p>暂无记录</p>'))
    for title,field,labels in (('能力维度','skill_domain',DOMAINS),('认知层次','cognitive_level',LEVELS)):
        stats=weighted_mastery(rows,field)
        section(title,[f"{name} · {stats[name]['rate']:.0%} · {stats[name]['status']}（{stats[name]['count']} 题）"
                       if name in stats else f'{name} · 暂无数据' for name in labels])
    fundamentals=weighted_mastery(rows,'sub_skill')
    section('核心薄弱项', [f'{name} · {item["rate"]:.0%}' for name,item in
            sorted(((k,v) for k,v in fundamentals.items() if v['status']=='核心薄弱项'),key=lambda p:p[1]['rate'])[:3]])
    for title,group in (('未攻克错词', [r for r in masteries if r['mastery_status']=='weak' and r['atom_type']=='word_spelling']),
                        ('未攻克语法与知识点',[r for r in masteries if r['mastery_status']=='weak' and r['atom_type']!='word_spelling']),
                        ('近期已攻克',[r for r in masteries if r['mastery_status']=='mastered'][:20])):
        section(title,[f"{r['atom_label']} · 累计错 {r['error_count']} 题 · 最近错答 {r['actual'] or '未作答'}（{r['last_error_date']}）"+
                       (f" · {r['error_subtype']}" if r['error_subtype'] else '') for r in group])
    Path(path).write_text('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>个人英语学情档案</title>'
                          '<style>body{font:16px/1.65 sans-serif;max-width:50em;margin:3em auto;color:#0f172a}h2{color:#0f766e}</style>'
                          f'<h1>个人英语学情档案</h1><p>{escape(student)} · 基于已审核归档作业</p>'
                          +''.join(sections)+'</html>',encoding='utf8')
