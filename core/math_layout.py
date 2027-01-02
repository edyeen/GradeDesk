"""Use printed problem starts, not individual teacher strokes, to bound multistep work."""
import re
from collections import Counter
from difflib import SequenceMatcher
from statistics import median
import unicodedata

from core.marks import valid_box


SOURCE = 'math_problem'
START = re.compile(r'^\s*(\d{1,3})\s*(?:[.．](?!\d)|、)')
HEADING = re.compile(r'^\s*(?:【|\[|[一二三四五六七八九十]+[、.．]|考点[一二三四五六七八九十])')
PROBLEM = re.compile('应用|解决问题|解答题|实际问题|问题解决|文字题|行程问题|工程问题|开放提问|自拟问题')
OTHER = re.compile('选择|判断|填空|比较符号|填符号|连线|涂卡|作图|画图|口算|表格')


def _number(q):
    label = unicodedata.normalize('NFKC', str(q.get('label') or '')).strip()
    match = re.fullmatch(r'(?:[一二三四五六七八九十]+[.、-])?(?:[左右](?:栏|列)?[·:、.\s-]*)?'
                         r'(?:第\s*)?(\d{1,3})\s*(?:题|[.、])?', label)
    return int(match[1]) if match else None


def is_problem(q):
    kind = str(q.get('type') or '')
    text = str(q.get('prompt') or '')
    return (not OTHER.search(kind) and not q.get('omr_boxes') and not q.get('answer_slot')
            and not q.get('choice_slot_box') and _number(q) is not None
            and (PROBLEM.search(kind) or (len(text) >= 16 and PROBLEM.search(str(q.get('group') or ''))
                                         and re.search('[?？]', text))))


def _protected(q):
    return (q.get('confirmed') or q.get('layout_confirmed') or q.get('layout_source') in ('manual','table_cell_v090','native_pdf_v084')
            or q.get('native_binding_conflict') or q.get('native_multi_review') or q.get('answer_slot')
            or q.get('omr_boxes') or q.get('card_number_source'))


def _letters(text):
    return ''.join(re.findall('[\u4e00-\u9fff]',text))[:36]


def _starts(rows):
    result = []
    for row in rows:
        text, box = row.get('text',''), row.get('box')
        if not isinstance(text,str) or not valid_box(box):
            continue
        match = START.match(text)
        if match and len(_letters(text)) >= 3 and box[2]-box[0] >= .08:
            result.append((int(match[1]), box, _letters(text)))
    return result


def _locate(q, starts):
    """A repeated label in another column must agree in content and position."""
    label = _number(q)
    number = q.get('number_bbox')
    if not valid_box(number) or number[2]-number[0] > .095 or number[3]-number[1] > .055:
        number = None
    prompt = _letters(str(q.get('prompt') or ''))
    matches = []
    shifted = []
    for n, box, text in starts:
        if n != label:
            continue
        if number and abs(number[0]-box[0]) > .085:
            continue
        common = SequenceMatcher(None,prompt,text).find_longest_match()
        if number and abs(number[1]-box[1]) > .05:
            # 标题或分区图示常使模型纵坐标偏到上一段空白。只接受同栏唯一的印刷
            # 题号和强题干前缀，不跨过另一道印刷题，不挪动老师手动编辑过的框。
            if (common.size>=8 and max(common.a,common.b)<=3
                    and common.size>=.6*min(len(prompt),len(text))):
                shifted.append(box)
            continue
        if common.size >= (3 if number else 5):
            matches.append(box)
    if not matches and shifted:
        if len(shifted)!=1:
            return None
        candidate=shifted[0]
        top,bottom=sorted((number[1],candidate[1]))
        if (bottom-top>.12 or abs(number[0]-candidate[0])>.06 or
                any(abs(b[0]-candidate[0])<.06 and top-.005<=b[1]<=bottom+.005 and b is not candidate
                    for _,b,_ in starts)):
            return None
        matches.append(candidate)
    if len(matches)>1:
        return None
    if matches:
        x,y,u,v = matches[0]
        # Most OCR engines report the entire printed line as one word.
        # The printed number must stay tight, including when there is no separate glyph.
        width = min(.055, max(.012, (v-y)*(.55*len(str(label))+.4)))
        if number and abs(number[0]-x)<.018 and abs(number[1]-y)<.018:
            width = min(width, max(.012,number[2]-x))
        return [x,y,min(u,x+width),v]
    # If OCR missed the label, use an explicit model number box only if
    # the other printed starts corroborate the column.
    if number and any(n!=label and abs(b[0]-number[0])<.045 for n,b,_ in starts):
        if any(n==label and abs(b[0]-number[0])<.06 for n,b,_ in starts):
            return None
        if any(abs(number[0]-b[0])<.055 and abs(number[1]-b[1])<.02 for n,b,_ in starts):
            return None
        return number
    return None


def _apply(q,b,number,source=SOURCE):
    q.update(layout_source=source,number_bbox=number[:],write_box=b,bbox=b[:],read_region=b[:],
             anchor=[(b[0]+b[2])/2,(b[1]+b[3])/2],layout_confirmed=False)
    for key in ('ink_row_y','auto_layout_note','geometry_note','candidate_bbox','vision_candidate',
                'read_padding','prompt_bbox','choice_slot_box','slot_box'):
        q.pop(key,None)


def _problem_page(items, originals, rows):
    starts = _starts(rows)
    anchors = []
    for q in items:
        orig = originals.get(q['id'],q)
        if is_problem(orig) and (b := _locate(orig, starts)):
            anchors.append((q,b))
    if len(anchors)<2:
        return 0
    # Only use clean, repeated starts within a column. No assumption of monotonic
    # numbering across headers or of equal spacing between successive exercises.
    columns=[]
    for q,b in sorted(anchors,key=lambda a:a[1][0]):
        if not columns or b[0]-columns[-1][0][1][0]>.075:
            columns.append([])
        columns[-1].append((q,b))
    if len(columns)>2 or any(len(col)<2 for col in columns):
        return 0
    origins = [median(b[0] for q,b in col) for col in columns]
    if origins[0]>.25 or (len(columns)==2 and not .32<=origins[1]-origins[0]<=.62):
        return 0
    # A missing column cannot license expansion across the other half of a sheet.
    if len(columns)==1 and (any(b[0]>.41 for _,b,_ in starts)
            or any(valid_box(o.get('number_bbox')) and o['number_bbox'][0]>.43
                   for o in originals.values())):
        return 0
    split = .5
    if len(columns)==2:
        left_ends = [b[2] for _,b,_ in starts if abs(b[0]-origins[0])<.06 and b[2]<origins[1]]
        if not left_ends:
            return 0
        split = (max(left_ends)+origins[1])/2
    changed = 0
    for i,col in enumerate(columns):
        col.sort(key=lambda a:a[1][1])
        gaps = [nxt[1]-b[1] for (_,b),(_,nxt) in zip(col,col[1:])]
        if min(gaps)<.052 or median(gaps)>.32:
            continue
        counts = Counter(_number(q) for q,_ in col)
        margin = max(.008, min(.04, origins[0] * .4))
        left = split if i else min(margin,min(b[0] for _,b in col))
        right = split if i+1<len(columns) else 1-margin
        for j,(q,number) in enumerate(col):
            orig = originals.get(q['id'],q)
            if _protected(q) or _protected(orig) or counts[_number(q)]>1:
                continue
            y = number[1]
            if j+1<len(col) and _number(col[j+1][0])>_number(q)+1:
                # Do not swallow an undetected intervening question.
                continue
            stop = [b[1] for n,b,_ in starts if abs(b[0]-origins[i])<.06 and b[1]>y+.02]
            if j+1<len(col):
                stop.append(col[j+1][1][1])
            for row in rows:
                b = row.get('box')
                if (valid_box(b) and left<=b[0]<right and b[1]>y+.035 and
                        HEADING.match(str(row.get('text') or ''))):
                    stop.append(b[1])
            for other in items:
                if other is q:
                    continue
                ref=originals.get(other['id'],other)
                b=ref.get('number_bbox')
                if valid_box(b) and left<=b[0]<right and b[1]>y+.028:
                    if not any(other is peer for peer,_ in col):
                        stop.append(b[1])
            # Last on the page: take in the entire remaining writing space only
            # for a sequence that reaches the footer. A short extract gets a cap.
            last = min(.987,y+min(.29,max(.11,median(gaps)*1.4)))
            bottom = min(stop) if stop else last
            if not .05 <= bottom-y <= .32:
                continue
            if bottom-y > median(gaps)*1.8 and len(gaps)>2:
                continue
            b = [left, max(0,y-.001),right,min(1,bottom-.001)]
            if not valid_box(b) or number[2]>right:
                continue
            _apply(q,b,number)
            if len(columns)==1 and j+1<len(col):
                # 有些末行的单位、括号写进下一行印刷字的上沿。只给读图留约一毫米，
                # 不移动判分区、批注区或题号。分区标题、单独的模型猜框不能作边界。
                following=col[j+1][1]
                if abs(following[1]-bottom)<.0001 and any(
                        n==_number(col[j+1][0]) and abs(p[0]-following[0])<.001
                        and abs(p[1]-following[1])<.001 for n,p,_ in starts):
                    more=min(.0045,.18*(following[3]-following[1]))
                    q['read_region']=[left,b[1],right,min(following[3],b[3]+more)]
            if len(columns)==2:
                # 窄栏中末行答句易写到下一题印刷行上。扩展的只是读图区，
                # 不能移动分栏线或把下题的解答空间并入本题的批注框。
                limit=b[3]
                if j+1<len(col):
                    following=col[j+1][1]
                    if abs(following[1]-bottom)<.005:
                        limit=min(following[3],b[3]+.019)
                q['read_region']=[left if i else max(0,left-.008),b[1],
                                  right+.008 if i and right<=.992 else right,limit]
            changed+=1
    return changed


def refine(questions, raw, pages):
    """Called at initial math analysis only. Never renumber, combine or drop items."""
    from core.auto_layout import ocr_rows
    changed=0
    for side,page in enumerate(pages,1):
        items=[q for q in questions if q.get('page')==side]
        original={o['id']:o for o in raw if o.get('page')==side}
        if page.get('native_math_grid'):
            from core.math_grid import apply_grid
            changed+=apply_grid(items,original,page['native_math_grid'])
        if sum(bool(is_problem(o)) for o in original.values())<2:
            continue
        try:
            rows=ocr_rows(page)
        except Exception:
            continue  # OCR is optional. Retain the existing candidates on failure.
        changed+=_problem_page(items,original,rows)
    return changed
