"""在学生卡多列填空区找回被书写干扰的下划线和印刷题号。"""
import cv2
import numpy as np

from core.card_layout import _overlap_box
from core.marks import valid_box
from core.student_card_numbers import _cue, _digit, _recover_digits, _same_line, bind_sections


def bubble_owns_number(number_box, bubbles):
    """一个印刷号只能绑定一处。只比纸面范围，不按数字去掉其他任务的同号题。"""
    for bubble in bubbles:
        bound = bubble.get('number_bbox')
        if (valid_box(bound) and _same_line(bubble['write_box'], bound)
                and _overlap_box(number_box, bound) > .5):
            return True
    return False


def _baselines(ink, seed):
    """按行检查连续横线，不按连通域总高度过滤穿过横线的笔迹。"""
    h, w = ink.shape
    x, top, u, bottom = seed
    pad = round(.012*w)
    a, b = round(x*w), round(u*w)
    i, j = round(max(.16, top-.10)*h), round(min(.95, bottom+.10)*h)
    if i >= j or a < pad or b+pad >= w:
        return
    # 垂直容忍轻微倾斜，水平方向不跨越列间的空隙。外框跨过整列，不能算作横线。
    hit = ink[i:j, a+pad:b-pad].mean(axis=1) > .93
    walls = i + np.flatnonzero(hit & (ink[i:j, a-pad] > 0) & (ink[i:j, b+pad] > 0))
    anchor = round((bottom-.006)*h)
    edges = np.flatnonzero(np.diff(np.r_[False, hit, False]))
    for first, last in edges.reshape(-1, 2):
        if last-first > .014*h:
            continue
        y = int(i + (first+last-1)//2)
        if np.any((walls > min(anchor, y)) & (walls < max(anchor, y))):
            continue
        line = ink[y]
        if line[a-pad] or line[b+pad]:
            continue
        starts = np.flatnonzero(line[a-pad:a+pad])
        ends = np.flatnonzero(line[b-pad:b+pad])
        if not len(starts) or not len(ends):
            continue
        left, right = a-pad+int(starts[0]), b-pad+int(ends[-1])
        dy = max(3, round(.015*h))
        # 同宽的表格也有长横边，但两端都有延续的竖线。
        if any(all(ink[t:t+dy, p-2:p+3].max(axis=1).mean() > .9 for p in (left, right))
               for t in (y-dy, y)):
            continue
        yield [left/w, y/h-.023, (right+1)/w, y/h+.006]


def _number_ink(gray, box, seed):
    """只在同列印刷号所在的窄条取字。空白、外框竖线和格内手写都不作为题号。"""
    h, w = gray.shape
    x, _, _, v = box
    sx, _, _, sv = seed['write_box']
    l, t, r, b = seed['number_bbox']
    left = max(0, round((x+l-sx-.007)*w))
    right = round(min(x-.002, x+r-sx+.007)*w)
    top, bottom = round((v+t-sv-.006)*h), round(min(v-.003, v+b-sv+.006)*h)
    if right <= left or bottom <= top:
        return
    strip = (gray[top:bottom, left:right] < 175).astype('uint8')
    parts = cv2.connectedComponentsWithStats(strip)[2][1:]
    digits = [(i, j, i+a, j+d) for i, j, a, d, area in parts
              if .48*(b-t)*h < d < min(.026, 1.55*(b-t))*h and .12*d < a < 1.1*d and area >= 5]
    if not 1 <= len(digits) <= 3:
        return
    return [(left+int(min(z[0] for z in digits)))/w, (top+int(min(z[1] for z in digits)))/h,
            (left+int(max(z[2] for z in digits)))/w, (top+int(max(z[3] for z in digits)))/h]


def _other_column(seed, q):
    x, _, u, v = seed['write_box']
    l, _, r, b = q['write_box']
    return (q.get('group') == seed.get('group') and abs(v-b) < .105
            and (r < x or l > u) and abs((r-l)-(u-x)) < .065)


def _same_column(q, other):
    a, b = q['write_box'], other['write_box']
    return (q.get('group') == other.get('group') and abs(a[1]-b[1]) < .11
            and max(abs(a[k]-b[k]) for k in (0, 2)) < .018)


def recover_fill_rows(gray, written, bubbles, words):
    """仅补同一任务内有横线、有题号墨迹的格子。没有读清的号码交给教师核对。"""
    seeds = [q for q in written if q['type'] == '填空题' and valid_box(q.get('number_bbox'))
             and .12 <= q['write_box'][2]-q['write_box'][0] <= .48 and q.get('_printed_number')]
    seeds = [seed for seed in seeds if any(_other_column(seed, q) for q in seeds)]
    if not seeds:
        return
    h, w = gray.shape
    ink = cv2.dilate((gray < 175).astype('uint8'), np.ones((2*round(h*.0015)+1, 1), np.uint8))
    ink = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, np.ones((1, 2*round(w*.002)+1), np.uint8))
    digits = [(z['box'], _digit(z['text'])) for z in words
              if z.get('score', 0) >= .90 and valid_box(z.get('box')) and _digit(z.get('text'))]
    found = []
    for seed in seeds:
        v = seed['write_box'][3]
        for box in _baselines(ink, seed['write_box']):
            if any(_overlap_box(box, q['write_box']) > .10 for q in bubbles + written + found):
                continue
            if any(min(v, box[3]) < q['write_box'][1] < max(v, box[3]) for q in bubbles):
                continue
            q = dict(type='填空题', write_box=box, bbox=box[:], layout_source='card_print',
                     ink_row_y=(box[1]+box[3])/2, context_note='请录入或导入本题参考答案')
            bind_sections([q], words)
            if not _same_column(q, seed) or _cue(q, words):
                continue
            nbox = _number_ink(gray, box, seed)
            if not nbox or not _same_line(box, nbox) or bubble_owns_number(nbox, bubbles):
                continue
            q['number_bbox'] = nbox
            hits = {n for b, n in digits if _overlap_box(b, nbox) > .45 and b[2] <= box[0]+.003}
            if len(hits) == 1:
                q['_printed_number'] = hits.pop()
            elif hits:
                q['_number_conflict'] = True
            found.append(q)
    # 共用已加载的本机识别器，单批复读纯数字窄图。绝不按行列序号回填。
    _recover_digits(gray, found)
    for q in found:
        # 即使没读清，也把待核框放回本列，不把它排到其他任务末尾。
        column = [(i, other) for i, other in enumerate(written) if _same_column(q, other)]
        y, n = q['write_box'][1], q.get('_printed_number')
        if n and any(other.get('_printed_number') and
                     (other['_printed_number']-n)*(other['write_box'][1]-y) < 0 for _, other in column):
            q['_number_conflict'] = True
        pos = next((i for i, other in column if other['write_box'][1] > y), column[-1][0]+1)
        written.insert(pos, q)
