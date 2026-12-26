"""Split independently scored comparative/superlative cells using measured grid lines."""
import copy
import re

from core.marks import valid_box

LABELS = ('比较级', '最高级')
HEADER_KEYS = (('comparative', '比较级'), ('superlative', '最高级'))
SOURCE = 'table_cell_v090'


def measure_rows(rows, lines, verticals):
    result = []
    for left_header in rows:
        text = left_header['text'].lower()
        if left_header['score'] < .8 or not any(key in text for key in HEADER_KEYS[0]):
            continue
        a = left_header['box']
        cy = (a[1] + a[3]) / 2
        rights = [r['box'] for r in rows if r['score'] >= .8 and r['box'][0] > a[2]
                  and abs((r['box'][1]+r['box'][3])/2-cy) < .012
                  and any(key in r['text'].lower() for key in HEADER_KEYS[1])]
        if len(rights) != 1:
            continue
        b = rights[0]
        xs = []
        for x,y,end in sorted(verticals):
            if y <= cy <= end and not any(abs(x-old[0]) < .01 for old in xs):
                xs.append((float(x), float(end)))
        left = [z for z in xs if z[0] < a[0]]
        middle = [z for z in xs if a[2] <= z[0] <= b[0]]
        right = [z for z in xs if z[0] > b[2]]
        if len(left) < 2 or len(middle) != 1 or not right:
            continue
        outer, col1, col2, end = left[-2], left[-1], middle[0], right[0]
        edges = sorted(l[1] for l in lines if l[0] <= outer[0]+.012 and l[2] >= end[0]-.012
                       and cy < l[1] <= min(z[1] for z in (outer,col1,col2,end))+.007)
        for r in rows:
            label = r['text'].strip().lower()
            box = r['box']
            y = (box[1] + box[3])/2
            if r['score'] < .8 or not re.fullmatch(r'[a-z][a-z -]{1,25}', label):
                continue
            if not (outer[0] <= box[0] < box[2] <= col1[0] and cy < y):
                continue
            top = max((edge for edge in edges if edge < y), default=-1)
            bottom = min((edge for edge in edges if edge > y), default=-1)
            if not .009 < bottom-top < .08:
                continue
            cells = [[start+.003,top+.002,stop-.003,bottom-.002]
                     for start,stop in ((col1[0],col2[0]),(col2[0],end[0]))]
            if all(valid_box(cell) for cell in cells):
                result.append((label, y, cells))
    return result


def native_comparison_rows(page):
    """Reuse the PDF's ruled cells when both columns and the row are identified."""
    size=page.get('native_size')
    if not size:return []
    rows={}
    for f in page.get('native_fields',[]):
        if f.get('kind')!='table_cell' or not f.get('lines'):continue
        label=f.get('row_text','').strip().lower()
        col=f.get('column_text','').lower()
        which=[i for i,keys in enumerate(HEADER_KEYS) if any(key in col for key in keys)]
        if not label or len(which)!=1:continue
        b=f['lines'][0];w,h=size
        box=[b[0]/w,b[1]/h,b[2]/w,b[3]/h]
        if valid_box(box):
            key=f.get('table_row_key') or round((b[1]+b[3])/2/h,4)
            rows.setdefault((label,key),[]).append((which[0],box))
    return [(label,sum((b[1]+b[3])/2 for _,b in cells)/2,[p[1] for p in sorted(cells)])
            for (label,_),cells in rows.items()
            if len(cells)==2 and {p[0] for p in cells}=={0,1}]


def options(answer):
    parts = re.split(r'\s*(?:/|或)\s*', answer.strip().lower())
    if parts and all(re.fullmatch(r"[a-z]+(?:[ -][a-z]+)*", s) for s in parts):
        return parts
    return []


def split_comparison_rows(questions, pages, progress=lambda text: None):
    from core.auto_layout import answer_lines, ocr_rows
    from core.structured_layout import verticals

    out = copy.deepcopy(questions)
    count = 0
    used_ids = {q['id'] for q in out}
    for side,page in enumerate(pages,1):
        qs = [q for q in out if q['page'] == side and q.get('layout_source') not in ('manual', SOURCE)
              and not (q.get('layout_source')=='native_pdf_v084' and q.get('answer_slot'))]
        if not qs:
            continue
        try:
            progress(f'第{side}面：在本地测量表格答题格')
            measured = native_comparison_rows(page)
            if not measured:
                measured = measure_rows(ocr_rows(page),answer_lines(page),verticals(page))
        except Exception:
            continue
        replacements = {}
        for q in qs:
            box = q.get('write_box') or q.get('bbox')
            cy = (box[1]+box[3])/2 if valid_box(box) else None
            stem = q.get('label','').strip().lower()
            prompt = q.get('prompt','').lower()
            # OCR can drop an edge letter (e.g. fast -> ast). Require a
            # nearby existing row box and an explicit base-form prompt for that fallback.
            candidates = []; nearby_candidates = []
            for label,y,cells in measured:
                nearby = cy is not None and abs(y-cy)<.016
                exact = label == stem or bool(re.search(r'(?<![a-z])'+re.escape(label)+r'(?![a-z])',prompt))
                edge_drop = (nearby and 'base form' in prompt and len(stem)>=4 and
                             label in (stem[1:],stem[:-1]))
                if exact or edge_drop:
                    candidate=(label,cells,edge_drop)
                    candidates.append(candidate)
                    if nearby:nearby_candidates.append(candidate)
            if len(nearby_candidates)==1:candidates=nearby_candidates
            if len(candidates)!=1:
                continue
            label,cells,edge_drop=candidates[0]
            answer=q.get('answer','')
            parts=[s.strip() for s in re.split(r'[;；,，\n]',answer) if s.strip()]
            named=re.fullmatch(r'\s*(?:比较级|comparative)\s*[:：]\s*(.+?)\s*[;；,，\n]?\s*(?:最高级|superlative)\s*[:：]\s*(.+?)\s*',answer,re.I|re.S)
            if named:parts=list(named.groups())
            unsafe=False
            text=q.get('label','')+' '+q.get('prompt','')
            named_columns=tuple(i for i,keys in enumerate(HEADER_KEYS) if any(k in text.lower() for k in keys))
            if len(named_columns)!=1 and len(parts)==2 and all(options(s) for s in parts) and not q.get('needs_context'):
                indices=(0,1)
                ids=[q['id']+f'-cell{i+1}' for i in indices]
                if any(i in used_ids for i in ids):
                    continue
                used_ids.update(ids)
                count+=1
            else:
                # Newly generated rows may already have one question per cell.
                indices=named_columns
                if len(indices)==1:
                    parts=[answer,answer];ids=[q['id']]
                elif (valid_box(box) and box[0] < cells[0][2]-.015
                      and box[2] > cells[1][0]+.015):
                    # Measured two answer spaces, but no reliable correspondence
                    # between the old combined answer and its two cells.
                    unsafe=True
                    indices=(0,1);parts=['','']
                    ids=[q['id']+f'-cell{i+1}' for i in indices]
                    if any(i in used_ids for i in ids):
                        continue
                    used_ids.update(ids);count+=1
                else:
                    continue
            updated=[]
            for i,qid in zip(indices,ids):
                child=copy.deepcopy(q)
                for field in ('anchor','auto_layout_note','pdf_answer_lines','pdf_layout_note','geometry_note','prompt_bbox'):
                    child.pop(field,None)
                b=cells[i]
                root=stem if edge_drop and re.fullmatch(r'[a-z -]+',stem) else label
                child.update(id=qid,label=f'{root} · {LABELS[i]}',
                             prompt=f'{root}：填写{LABELS[i]}（只看本格）',answer=parts[i],
                             rubric=f'仅按此格{LABELS[i]}的可接受拼写判分',
                             bbox=b[:],write_box=b[:],read_region=[b[0],max(0,b[1]-.004),b[2],min(1,b[3]+.004)],number_bbox=None,
                             layout_source=SOURCE,layout_confirmed=False,answer_slot=i+1,
                             slot_name=LABELS[i],literal_options=options(parts[i]))
                if q.get('curriculum_tags') or q.get('knowledge_atoms'):
                    from core.curriculum import canonical_word, normalize_atoms
                    target=canonical_word(parts[i])
                    key=('comparative_adjectives','superlative_adjectives')[i]
                    child['knowledge_atoms']=normalize_atoms([dict(atom_type='grammar_point',atom_key=f'grammar:{key}',
                                                                      label=LABELS[i],target_word=target)])
                    if q.get('curriculum_tags'):
                        child['curriculum_tags'].update(skill_domain='语法结构',sub_skill=LABELS[i])
                if unsafe:
                    child.update(confirmed=False,needs_context=True,
                                 context_note='已识别两个独立答题格，但原参考答案不能可靠分配到各格，请核对后填写本格答案。',
                                 combined_answer_for_review=answer)
                    if child.get('context_status_error'):
                        child['context_note']=child['context_status_error']+' '+child['context_note']
                updated.append(child)
            replacements[q['id']]=updated
        out=[child for q in out for child in replacements.get(q['id'],[q])]
    return out,count


def literal_verdict(q,t):
    # Re-parse the current teacher-approved answer; edits must never use stale options.
    expected=options(q.get('answer','')) if q.get('literal_options') and q.get('rubric')==f"仅按此格{q.get('slot_name')}的可接受拼写判分" else []
    if not expected:
        return None
    raw=' '.join(t.get('transcription','').lower().split())
    if t.get('uncertain') or (not raw and not t.get('is_blank')):
        verdict,reason='needs_review','本格手写不清楚或未能确认是否留空'
    elif t.get('is_blank'):
        verdict,reason='incorrect','此格未作答'
    elif not options(raw) or len(options(raw)) != 1:
        verdict,reason='needs_review','此格可能包含多个答案或其他符号，请人工核对'
    else:
        ok=raw in expected
        verdict,reason=('correct','本格拼写正确') if ok else ('incorrect','本格拼写与参考答案不符')
    return {'id':q['id'],'verdict':verdict,'reason':reason,'suggested_answer':q['answer']}
