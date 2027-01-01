"""Prepare reviewed class records, summarize them, and export practice sheets."""
from collections import Counter, defaultdict
import csv
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import re

from core.batching import latest_runs
from core.project_stats import _cell, check_batch_class, confirmed_student_id, score_issue
from core.project_store import project_id
from core.learning_atoms import analyze_spelling_error, atom_evidence


SPELLING = '拼写与形近疏漏'
GRAMMAR = '词形变化与语法迁移错误'
CONTEXT = '语境语义误读'
FORMAT = '审题遗漏与书写规范'
UNVERIFIED = '错因待核'
UNANSWERED = '未作答'
PARTIAL_FORMAT='书写规范（分词/空格）'
PARTIAL_CHOICE='多选漏选'
PARTIAL_GRAMMAR='语法扣分'
PARTIAL_GENERIC='部分得分'
ERROR_TAGS = (SPELLING, GRAMMAR, CONTEXT, FORMAT, UNVERIFIED)
PARTIAL_TAGS=(PARTIAL_FORMAT,PARTIAL_CHOICE,PARTIAL_GRAMMAR,PARTIAL_GENERIC)
REVIEW_TAGS=(*ERROR_TAGS,*PARTIAL_TAGS)
PAPER_SIZES = {'16K': (195,270), 'A4': (210,297)}


def partial_tag(q,r):
    """依据实际答题证据细分半对，不从题型推测扣分原因。"""
    from core.choice_stats import selected
    from core.engine import grammar_half_rule, has_grammar_evidence
    from core.spelling import spelling_spec, split_word_verdict
    raw=' '.join(str(r.get('transcription') or '').split())
    if not raw or r.get('is_blank') or r.get('uncertain'):
        return PARTIAL_GENERIC
    if re.search('多选|多项选择',q.get('type') or ''):
        key=set(selected(q,{'transcription':q.get('answer')}))
        actual=set(selected(q,r))
        if actual and actual<key:
            return PARTIAL_CHOICE
    spec=spelling_spec(q)
    if spec and split_word_verdict(q,raw,spec)=='partial':
        return PARTIAL_FORMAT
    if grammar_half_rule(q) and has_grammar_evidence(r,r):
        return PARTIAL_GRAMMAR
    return PARTIAL_GENERIC


def learning_row(record):
    """旧版曾给全部半对附上分词标签。只修正展示副本，不改库和教师记录。"""
    row=dict(record)
    if (row['verdict']=='partial' and row.get('error_tag')==PARTIAL_FORMAT and not row.get('manual_tag')):
        q=dict(type=row.get('question_type') or '',confirmed=True,
               answer=row.get('expected') or '',prompt=row.get('prompt') or '')
        row['error_tag']=partial_tag(q,row)
    return row


def initial_error_tag(q,r):
    if r['verdict']=='partial':return partial_tag(q,r)
    if r['verdict']!='incorrect':return ''
    if r.get('is_blank') or re.search(r'多选|多填|涂改不明|审题|书写规范',r.get('reason') or ''):
        return FORMAT
    kind=' '.join(str(q.get(k) or '') for k in ('type','slot_name','rubric'))
    if re.search(r'词形|语法|比较级|最高级|单复数|时态|变形|适当形式|grammar|tense|plural|comparative',kind,re.I):
        return GRAMMAR
    if re.search(r'拼写|形近|默写|首字母|spelling|dictation',kind,re.I):
        return SPELLING
    if re.search(r'词义|选词|完形|语义|阅读|判断|选择|完句|cloze|choice|reading',kind,re.I):
        return CONTEXT
    return SPELLING if r.get('spelling_checked') else FORMAT


def initial_spelling(q):
    kind=' '.join(str(q.get(key) or '') for key in ('type','group','rubric'))
    return bool(re.search(r'拼写|默写|首字母|spelling|dictation',kind,re.I))


def assignment_snapshot(project,batch,classroom,name,day):
    check_batch_class(batch,classroom)
    name=name.strip()
    if not name:raise ValueError('请输入作业名称。')
    try:day=date.fromisoformat(day.strip()).isoformat()
    except ValueError:raise ValueError('请按 年-月-日 输入有效日期。') from None
    bid=batch['id'];cid=classroom['id'];pid=project_id(project)
    roster={s['id']:s['name'] for s in classroom['students']}
    from core.learning_source import archive_questions, is_card
    from core.learning_profile import english_subject
    subject=(project.get('subject_pack') or {}).get('name')
    card=is_card(project)
    questions={q['id']:(i,q) for i,q in enumerate(archive_questions(project),1)}
    # 只用批改时的题目版本检查同班各批次是否共用相同答案。归档标注可逐批更新。
    signature_rows=[tuple(q.get(k) for k in ('id','page','type','prompt','answer','rubric'))
                    for q in project['questions']]
    signature=sha256(json.dumps(signature_rows,ensure_ascii=False).encode()).hexdigest()
    assignment={'assignment_id':sha256(f'{pid}:{cid}'.encode()).hexdigest(),'class_id':cid,
                'project_id':pid,'name':name,'date':day,'total_questions':len(questions),
                'source_summary':f'GradeDesk 项目 {pid[:12]} · 题目 {signature}'}
    rows=[]; seen=set(); counts=Counter()
    runs=latest_runs(project,bid)
    for index,sub in enumerate(project['submissions']):
        if sub.get('batch_id')!=bid or sub.get('excluded'):continue
        student=confirmed_student_id(sub)
        if student not in roster:
            counts['unbound']+=1
            if sub.get('student_id') in roster:counts['unconfirmed']+=1
            continue
        if student in seen:raise ValueError('同一学生有多份卷，请先更正配对。')
        seen.add(student)
        run=runs.get(index,{})
        results={r['id']:r for r in run.get('results',())}
        for qid,(i,q) in questions.items():
            r=results.get(qid)
            if score_issue(q,r,run,sub):
                counts['pending']+=1
                continue
            row={'student_id':student,'student_name':roster[student],'question_id':r['id'],'ordinal':i,
                 'question_type':q.get('type') or '未标题型','prompt':q.get('prompt') or '',
                 'expected':q.get('answer') or '','transcription':r.get('transcription') or '',
                 'is_blank':int(bool(r.get('is_blank'))),'verdict':r['verdict'],'error_tag':initial_error_tag(q,r)}
            # 没有学科包的旧作业沿用原课标。已明确其他学科时不再凭题型套用英语标签。
            target=q.get('learning_target')
            topic_subject=(target or {}).get('subject') or subject
            legacy_english=not topic_subject or english_subject(topic_subject)
            if row['verdict']=='incorrect' and (card or topic_subject):
                if row['is_blank']:
                    row['error_tag']=UNANSWERED
                elif card or not legacy_english:
                    row['error_tag']=UNVERIFIED
            if not legacy_english and row['error_tag'] in (PARTIAL_FORMAT,PARTIAL_GRAMMAR):
                row['error_tag']=PARTIAL_GENERIC
            row['atom_evidence']=([] if not legacy_english or q.get('_learning_unlabelled') else
                                  atom_evidence(q,row,spelling=row['error_tag']==SPELLING or initial_spelling(q)))
            if target:
                from core.learning_profile import target_atom
                row['atom_evidence'].append(target_atom(target['subject'],target['domain'],target['skill'],row))
            rows.append(row)
    return assignment,rows,counts


def trends(records):
    groups=defaultdict(list)
    for row in records:
        if row['reviewed']:
            groups[(row['date'],row['assignment_name'],row['assignment_id'])].append(row)
    baseline={}
    for (day,name,_),rows in sorted(groups.items()):
        errors=Counter(r['error_tag'] for r in rows if r['verdict']=='incorrect')
        for row in rows:
            if row['verdict']=='partial':
                tag=row.get('error_tag')
                errors[tag if tag in PARTIAL_TAGS else PARTIAL_GENERIC]+=.5
        tags=(*ERROR_TAGS,*(tag for tag in (UNANSWERED,*PARTIAL_TAGS) if tag in errors or tag in baseline))
        for tag in tags:
            rate=errors[tag]/len(rows)
            baseline.setdefault(tag,rate)
            first=baseline[tag]
            yield day,name,tag,errors[tag],len(rows),rate,(first-rate)/first if first else None


def write_learning_csv(path,records,scope='当前选择'):
    with Path(path).open('w',encoding='utf-8-sig',newline='') as fp:
        writer=csv.writer(fp)
        writer.writerow(['范围','日期','作业','错因','错误题次','已审核题次','错误率','相对首份降幅'])
        for values in trends(records):
            day,name,tag,wrong,n,rate,change=values
            writer.writerow([_cell(scope),day,_cell(name),tag,wrong,n,f'{rate:.2%}','' if change is None else f'{change:.2%}'])
        summary=Counter((r['question_type'],r['error_tag']) for r in records
                        if r['reviewed'] and r['verdict']=='incorrect')
        partial=sum(bool(r['reviewed'] and r['verdict']=='partial') for r in records)
        if partial:
            writer.writerow([])
            writer.writerow(['半对题数','折合失分题次（每题 0.5）'])
            writer.writerow([partial,partial*.5])
        writer.writerow([])
        writer.writerow(['题型','错因','错误题次'])
        for (kind,tag),count in sorted(summary.items()):
            writer.writerow([_cell(kind),_cell(tag),count])


def write_error_book(path,records,student_name,paper):
    import fitz
    from core.stat_sheet import Canvas,wrap

    rows=[r for r in records if r['reviewed'] and r['verdict']=='incorrect']
    if not rows:raise ValueError('该生目前没有已归档的错题。')
    width,height=(mm*72/25.4 for mm in paper)
    margin=32;end=height-margin
    with fitz.open() as pdf:
        font=fitz.Font('china-s')
        canvas=None
        y=end
        def next_page():
            nonlocal canvas,y
            if canvas:canvas.finish()
            canvas=Canvas(pdf.new_page(width=width,height=height),font)
            canvas.text(margin,margin+13,'个人错题集',16)
            for i,line in enumerate(wrap(student_name,font,10,width-2*margin)[:2]):
                canvas.text(margin,margin+31+i*14,line,10)
            canvas.text(width-margin-28,end+15,str(len(pdf)),9)
            y=margin+57
        def write(text,size=10):
            nonlocal y
            for line in wrap(text,font,size,width-2*margin):
                if y+16>end:next_page()
                canvas.text(margin,y+11,line,size);y+=15
        for r in rows:
            if y+145>end:next_page()
            write(f"{r['date']}  {r['assignment_name']}  第 {r['ordinal']} 题 · {r['question_type']}",11)
            write('题干  '+(r['prompt'] or '原项目未保存题干'))
            write('原错答  '+('未作答' if r['is_blank'] else r['transcription'] or '原项目未保存转录'))
            write('错因  '+r['error_tag'])
            if y+58>end:next_page()
            write(f"第 {r['ordinal']} 题订正")
            for _ in range(2):
                y+=16
                canvas.page.draw_line((margin,y),(width-margin,y),color=(.72,.76,.80),width=.45)
            y+=16
        canvas.finish()
        try:pdf.subset_fonts()
        except (RuntimeError,ValueError,ImportError):pass
        pdf.save(path,deflate=True,garbage=3)
