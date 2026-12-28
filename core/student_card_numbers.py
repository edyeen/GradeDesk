"""Keep a printed question number bound to its own row, never the row index."""
from collections import Counter
import re
from statistics import median
import unicodedata

import cv2

from core.marks import valid_box


def _digit(text):
    match = re.fullmatch(r'\s*[(\[]?(\d{1,3})[.、)\]:]?\s*', unicodedata.normalize('NFKC', str(text)))
    if match and 1 <= int(match[1]) <= 999:
        return int(match[1])


def _same_line(box, word):
    x, y, _, b = box
    l, t, r, v = word
    h = b-y
    return (l < x and -.003 <= x-r < .09 and v-t <= min(.045, 1.8*h)
            and abs((t+v-y-b)/2) <= .52*h and min(b,v)-max(y,t) >= min(h,v-t)*.42)


def _vertical_rule(gray, x, y, r, b):
    """在候选框上下继续找竖边。单凭字窄不能把印刷数字 1 当作边框。"""
    height = b-y
    if height < 6 or not 0 < r-x <= max(3,.35*height):
        return False
    extra = max(3,round(.35*height))
    if y < extra or b+extra > len(gray):
        return False
    drift = max(1,round(.08*height))
    strip = gray[y-extra:b+extra,max(0,x-drift):r+drift] < 165
    return bool(strip.any(axis=1).all())


def _cue(q, words):
    """只排除与本行相邻的说明，不用一个页眉关键词遮掉整片题区。"""
    x, y, r, b = q['write_box']
    for word in words:
        if not re.search('填涂示例|涂卡示例|填涂样例|填涂样式|填涂提示|填涂方法|正确填涂|错误填涂|正确涂法|错误涂法|填涂范例|示范填涂|涂卡样例|样例|示例', word['text'].replace(' ', '')):
            continue
        i, j, u, v = word['box']
        if abs((j+v-y-b)/2) < .8*(b-y) and max(i-r,x-u) < .13:
            return True
    return False


def _isolated_example(q, numbered):
    # 没有题号的示意行与下方同列、等距且有印刷号的题组明显分离。
    x, y, r, b = q['write_box']
    if y > .45 or q.get('number_bbox') or q.get('_number_conflict'):
        return False
    starts = sorted(p['write_box'][1] for p in numbered
                    if abs(p['write_box'][0]-x) < .035 and abs(p['write_box'][2]-r) < .035)
    if len(starts) < 3 or starts[0] <= y:
        return False
    pitch = median(j-i for i, j in zip(starts, starts[1:]))
    return starts[0]-y > max(2.5*(b-y), 1.65*pitch)


def _recover_digits(gray, rows):
    """Second local read of small, tightly bounded number crops missed by page OCR."""
    from core.auto_layout import recognize_number_crops
    h, w = gray.shape
    targets, crops = [], []
    for q in rows:
        if not q.get('number_bbox') or q.get('_printed_number') or q.get('_number_conflict'):
            continue
        x,y,r,b = (round(dim*v) for dim,v in zip((w,h,w,h),q['number_bbox']))
        crop = gray[max(0,y-2):b+2, max(0,x-2):r+2]
        if not crop.size or b-y < 6:
            continue
        scale = min(4., 56/crop.shape[0])
        crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        crops.append(cv2.cvtColor(crop, cv2.COLOR_GRAY2BGR))
        targets.append(q)
    if crops:
        for q, (text, confidence) in zip(targets, recognize_number_crops(crops)):
            if confidence >= .97 and (number := _digit(text)):
                q['_printed_number'] = number


def bind_bubbles(gray, bubbles, words, *, read_crops=False):
    words = [w for w in words if w.get('score', 0) >= .8 and valid_box(w.get('box')) and w.get('text')]
    digits = [(w['box'], _digit(w['text'])) for w in words if w['score'] >= .90 and _digit(w['text'])]
    if gray is not None and digits:
        # 整页识别也可能把表格竖边报成数字。先排除实证贯通的边线再核对冲突。
        h,w = gray.shape
        digits = [(box,n) for box,n in digits if not _vertical_rule(
            gray, *(round(v*d) for v,d in zip(box,(w,h,w,h))))]
    for q in bubbles:
        hits = [(box,n) for box,n in digits if _same_line(q['write_box'], box)]
        if len(hits) == 1:
            q['number_bbox'], q['_printed_number'] = hits[0]
        elif hits:
            q['_number_conflict'] = True
    if read_crops:
        _recover_digits(gray, bubbles)
    numbered = [q for q in bubbles if q.get('number_bbox')]
    retained = []
    for q in bubbles:
        if _cue(q, words):
            if not q.get('_printed_number'):
                continue
            q['_number_conflict'] = True
        if not _isolated_example(q, numbered):
            retained.append(q)
    bubbles[:] = retained


_CN = '一二三四五六七八九十百'
_ID = rf'([{_CN}]{{1,4}}|\d{{1,3}})'
_MAJOR = re.compile(rf'^(?:第{_ID}大题|[（(]?([{_CN}]{{1,4}})[、.．:：)）])')
_TASK = re.compile(rf'^(?:任务|task)[(（:：]?{_ID}',re.I)


def _section_id(value):
    # 任务 1 / 任务一采用同一种显示，不能把“二·任务二”缩成“二”。
    if value.isdigit() and 1 <= int(value) <= 10:
        return _CN[int(value)-1]
    return value


def _heading(text):
    text = re.sub(r'\s+', '', unicodedata.normalize('NFKC', str(text)))
    major = _MAJOR.match(text)
    task = _TASK.match(text[major.end():] if major else text)
    return (_section_id(major[1] or major[2]) if major else '',
            _section_id(task[1]) if task else '')


def recover_headings(gray, words):
    """A narrow 一、 is sometimes outside the bounding box of the heading text."""
    from core.auto_layout import recognize_number_crops
    hits = [w for w in words if valid_box(w.get('box')) and w['box'][0]<.38 and w.get('score',0)>=.78]
    margins = [w['box'][0] for w in hits if any(_heading(w.get('text','')))]
    if not margins:
        return words
    h, width = gray.shape
    margin = min(margins)
    clips, boxes = [], []
    for w in hits:
        x,y,u,v = w['box']
        if not (margin-.01 < x < margin+.095 and .006 < v-y < .04
                and u-x > .085 and not any(_heading(w['text']))):
            continue
        if any(abs(other['box'][1]-y)<.006 and any(_heading(other['text'])) for other in hits):
            continue
        pad = (v-y)*.12
        i, j = max(0,round((margin-.006)*width)),max(0,round((y-pad)*h))
        block = gray[j:round((v+pad)*h), i:round((margin+.17)*width)]
        if block.size:
            clips.append(cv2.cvtColor(block,cv2.COLOR_GRAY2BGR))
            boxes.append([margin,y,u,v])
        if len(clips)>=24:
            break
    if not clips:
        return words
    result = list(words)
    for box,(text,score) in zip(boxes,recognize_number_crops(clips)):
        if score >= .90 and any(_heading(text)):
            result.append(dict(text=text,score=score,box=box))
    return result


def bind_sections(rows, words):
    """Read the heading above each block. Never retain OCR text outside the identifiers."""
    headings = []
    for w in words:
        box = w.get('box')
        if not valid_box(box) or box[0] > .38 or w.get('score',0) < .78:
            continue
        major,task = _heading(w.get('text',''))
        if major or task:
            headings.append(((box[1]+box[3])/2, box[0],major,task))
    headings.sort()
    for q in rows:
        box = q['write_box']
        major = task = ''
        for y,x,m,t in headings:
            if y >= (box[1]+box[3])/2:
                break
            if m:
                major,task = m,''
            if t:
                task = t
        if major or task:
            q['group'] = '·'.join(s for s in (major,'任务'+task if task else '') if s)


def number_candidates(questions):
    """Uniqueness is scoped to the printed section and task, not the whole card."""
    sections = {}
    for q in questions:
        sections.setdefault(q.get('group',''),[]).append(q)
    if not any(sections):
        return _number_section(questions)
    out = []
    for index, group in enumerate(sorted(sections.values(),key=lambda qs:min(
            (q['page'],q['write_box'][1],q['write_box'][0]) for q in qs)),1):
        out.extend(_number_section(group, prefix=f'G{index}-'))
    # A missing section cannot borrow an otherwise unique answer from another task.
    labels = Counter(q['label'] for q in out)
    for q in out:
        if not q.get('group') and labels[q['label']] > 1:
            q.update(card_number_pending=True,card_number_note='请核对所属大题和任务')
    return out


def _number_section(questions, prefix=''):
    """Keep readable labels even when another row is missing, repeated or ambiguous."""
    numbers = [q.pop('_printed_number', None) for q in questions]
    counts = Counter(n for n in numbers if n is not None)
    gaps = {b:a for a,b in zip(sorted(counts),sorted(counts)[1:]) if b != a+1}
    flagged = {}
    # 同列上下印刷号倒序时先提示。不要先排序把 OCR 错位掩盖掉。
    last = {}
    for q, n in sorted(zip(questions,numbers), key=lambda item: item[0]['write_box'][1]):
        if not n or not q.get('omr_boxes'):
            continue
        x = q['write_box'][0]
        column = next((k for k in last if k[0] == q['page'] and abs(k[1]-x) < .025), (q['page'],x))
        if column in last and last[column] > n:
            flagged[n] = flagged[last[column]] = '同列印刷题号顺序异常，请核对'
        last[column] = n
    items = []
    for i, (q,n) in enumerate(zip(questions,numbers), 1):
        conflict = q.pop('_number_conflict', False)
        note = ''
        if conflict:
            note = '题号有冲突或靠近填涂示例，请核对'
        elif not n:
            note = '未读清印刷题号，请核对并删除多余示例框'
        elif counts[n] > 1:
            note = '印刷题号重复，请核对题号和大题'
        elif n in flagged:
            note = flagged[n]
        elif n in gaps:
            note = f'第 {gaps[n]} 题到第 {n} 题之间有跳号，请检查漏框'
        elif n == min(counts) and n > 1:
            note = f'最小印刷题号为 {n}，请核对起始题号'
        # 没有任何可读号时保留按位置的编辑建议，但绝不作为配答案的依据。
        label = str(n) if n else (str(i) if not counts else f'待核{i}')
        title = '/'.join(q.get('option_letters', [])) or q['type']
        key = str(n) if n and counts[n] == 1 else f'candidate{i}'
        q.update(id=f"P{q['page']}:P{q['page']}-{prefix}Q{key}", label=label,
                 prompt=f'第 {label} 题（{title}）' if label.isdigit() else f'题号待核对（{title}）',
                 answer='', rubric='', confirmed=False, needs_context=True, layout_confirmed=False,
                 card_number_source='printed' if n else 'pending')
        if note:
            q.update(card_number_pending=True, card_number_note=note)
        items.append(q)
    if items and all(numbers) and len(counts)==len(items):
        items.sort(key=lambda q: int(q['label']))
    return items
