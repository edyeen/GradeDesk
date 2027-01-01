"""Keep actual selections separate from marks, including older projects."""
import re
import unicodedata
from core.choices import choice_key,choice_letters,scoring_question

def options(q):
    if q.get('omr_boxes'):return tuple('ABCDEFGH'[:len(q['omr_boxes'])])
    q=scoring_question(q)
    choices=q.get('option_letters') or q.get('report_letters')
    if isinstance(choices,str):choices=re.findall('[A-Z①-⑳]',choices.upper())
    if choices and isinstance(choices,(list,tuple)) and all(re.fullmatch('[A-Z①-⑳]',str(x)) for x in choices):
        return tuple(dict.fromkeys(choices))
    if choice_key(q):return choice_letters(q)
    if re.search('多选|多项选择',str(q.get('type'))):
        return tuple('ABCD') if not re.search('[①-⑳]',str(q.get('answer'))) else tuple('①②③④')
    return ()

def selected(q,r):
    if r.get('is_blank'):return []
    raw=str(r.get('transcription') or '').upper()
    if not re.search('[①-⑳]',raw):raw=unicodedata.normalize('NFKC',raw)
    raw=re.sub(r'[\s,，、()（）.。;；]+','',raw)
    keys=list(dict.fromkeys(raw))
    if not keys or not all(k in options(q) for k in keys):return []
    if len(keys)>1 and not re.search('多选|多项选择',str(q.get('type'))):return []
    return keys

def reference_choices(q):
    """讲评只显示已确认且能逐项核实的选项符号，绝不传递原始答案。"""
    if (not q.get('confirmed') or q.get('needs_context') or q.get('card_number_pending')
            or q.get('accepted_answers') or q.get('context_status_error')):
        return []
    if not (q.get('omr_boxes') or re.search(r'选择|单选|多选|判断|正误|对错',str(q.get('type')))):
        return []
    raw = q.get('answer')
    if not isinstance(raw,str) or not raw.strip():
        return []
    return selected(q, {'transcription':raw})

def record_choices(questions,run):
    lookup={q['id']:q for q in questions if options(q)}
    for row in run['results']:
        if row['id'] in lookup:row['student_choices']=selected(lookup[row['id']],row)
    return run


def capture_options(q):
    """Presentation metadata only. Never feed box guesses into scoring."""
    from core.marks import model_normalized_box
    raw=q.pop('option_boxes',None)
    letters=q.pop('report_letters',None)
    if not isinstance(letters,list) or not 2<=len(letters)<=10:return
    if not all(isinstance(k,str) and re.fullmatch('[A-HFT①-⑳]',k) for k in letters):return
    if len(set(letters))!=len(letters):return
    q['report_letters']=letters
    if not isinstance(raw,dict):return
    boxes={k:model_normalized_box(raw.get(k)) for k in letters}
    if all(b and b[2]-b[0]<.09 and b[3]-b[1]<.06 for b in boxes.values()):
        q['option_boxes']=boxes

def _start(q):
    from core.marks import valid_box
    return next((q[k] for k in ('number_bbox','write_box','bbox') if valid_box(q.get(k))),None)


def _report_rows(template):
    from core.auto_layout import ocr_rows
    try:return ocr_rows(template if template.get("report_only") else dict(template))
    except (ImportError,RuntimeError,ValueError,OSError):return []


def _in_order(boxes,axis=0):
    """A single row (axis 0) or column (axis 1), in printed order."""
    return (all(a[axis+2]<=b[axis] for a,b in zip(boxes,boxes[1:]))
            and max(b[1-axis] for b in boxes)<min(b[3-axis] for b in boxes))


def _implicit_letters(q):
    return (not any(q.get(k) for k in ('option_letters','report_letters','omr_boxes','option_boxes'))
            and choice_key(scoring_question(q)) in ('A','B','C') and '配图' not in q.get('type',''))


def _option_hits(rows,keys,top,bottom):
    from core.marks import valid_box
    hits={k:[] for k in keys}
    for row in rows:
        b=row.get('box')
        if not valid_box(b) or not top<=(b[1]+b[3])/2<bottom or row.get('score',0)<.75:continue
        m=re.match(r'^\s*([A-HFT①-⑳])(?:[.．、:：)）]|\s|$)',row['text'])
        if m and m[1] in hits:
            hits[m[1]].append([b[0],b[1],min(b[2],b[0]+.015),b[3]])
    return hits


def shared_picture_bank(template,previous_items,current_items):
    """Link a trailing group of picture questions to standalone labels on the following page."""
    from core.marks import valid_box
    if not previous_items or not current_items:return [],{}
    last=previous_items[-1]['question']
    group=last.get('group')
    if not group or last.get('type')!='配图选择题' or not isinstance(last.get('page'),int):return [],{}
    bank=[i for i in previous_items if i['question'].get('group')==group]
    if len(bank)<2 or bank!=previous_items[-len(bank):]:return [],{}
    for item in bank:
        q=item['question']
        if (q.get('type')!='配图选择题' or q.get('omr_boxes') or q.get('option_boxes')
                or not all(k in (item.get('choice_counts') or {}) for k in 'ABCD')
                or options(q)!=tuple('ABCD') or q.get('page')!=last.get('page')):
            return [],{}
    if not any(re.search('背面|反面|下一?页',i['question'].get('prompt') or '') for i in bank):
        return [],{}
    if any(i['question'].get('page')!=last['page']+1 for i in current_items):return [],{}
    if not _start(current_items[0]['question']):return [],{}
    limit=min(b[1] for i in current_items if (b:=_start(i['question'])))
    boxes={}
    for row in _report_rows(template):
        b=row.get('box')
        if not valid_box(b) or b[3]>=limit:continue
        match=re.fullmatch(r'\s*([A-H])\s*[.．、:：)）]?\s*',row['text'])
        if not match:continue
        key=match[1]
        if (key in boxes or key not in 'ABCD' or row.get('score',0)<.75
                or b[2]-b[0]>.08 or b[3]-b[1]>.05):return [],{}
        boxes[key]=b
    if len(boxes)!=4:return [],{}
    ordered=[boxes[k] for k in 'ABCD']
    if not _in_order(ordered):return [],{}
    return bank,{k:boxes[k] for k in 'ABCD'}


def locate_options(template,items):
    from core.marks import valid_box
    found={}
    pending=[]
    starts=[_start(i['question']) for i in items]
    for i in items:
        if not i.get('choice_counts'):continue
        q=i['question']
        keys=options(q)
        boxes=dict(zip(keys,q['omr_boxes'])) if q.get('omr_boxes') else q.get('option_boxes') or {}
        if keys and isinstance(boxes,dict) and all(valid_box(boxes.get(k)) for k in keys):
            found[q['id']]={k:boxes[k] for k in keys}
        elif _start(q):pending.append(q)
    if pending:
        rows=_report_rows(template)
        for q in pending:
            anchor=_start(q)
            top=anchor[1]-.006
            end=min((b[1] for b in starts if b and b[1]>anchor[1]+.017),default=float('inf'))
            keys=options(q)
            hits=_option_hits(rows,keys,top,min(end-.003,top+.18))
            if keys and all(len(v)==1 for v in hits.values()):
                found[q['id']]={k:v[0] for k,v in hits.items()}
            elif _implicit_letters(q) and not hits['D']:
                # Dense three-option worksheets can touch the next answer box.
                # Use disjoint bands so a boundary row cannot be counted twice.
                hits=_option_hits(rows,keys,anchor[1],min(end,anchor[1]+.18))
                if hits['D'] or any(len(hits[k])!=1 for k in 'ABC'):continue
                boxes=[hits[k][0] for k in 'ABC']
                if _in_order(boxes) or _in_order(boxes,axis=1):
                    found[q['id']]=dict(zip('ABC',boxes))
    # Shared banks and duplicate regions cannot carry per-question tallies.
    all_boxes=[(qid,b) for qid,mapping in found.items() for b in mapping.values()]
    bad=set()
    for j,(qid,b) in enumerate(all_boxes):
        for other,c in all_boxes[:j]:
            if min(b[2],c[2])>max(b[0],c[0]) and min(b[3],c[3])>max(b[1],c[1]):
                bad.update((qid,other))
    return {k:v for k,v in found.items() if k not in bad}
