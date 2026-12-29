"""同版空白卡与已配准的教师卡、学生卡共用的逐格证据。"""
from typing import NamedTuple

import cv2
import numpy as np

from core.marks import valid_box


class Reading(NamedTuple):
    text: str
    levels: list
    reason: str
    empty: bool = False


def blank_source(page):
    """来源由导入流程标记，不能仅凭图片看似干净就把学生卡或示范卡当底图。"""
    return bool((page.get('paper_reference') == 'physical_blank_v093' or page.get('blank_card_template'))
                and not any(page.get(k) for k in (
                    'student_card_template', 'student_consensus', 'reference_kind', 'teacher_layout',
                    'report_teacher_sheet', 'teacher_demo', 'answer_key', 'answer_mode', 'card_paper')))


def card_templates(project):
    """老版 PDF 空白卡未写来源标记，仅在明确的卡模式与涂卡版式下补入运行副本。"""
    from core.omr import rect
    pages = project.get('blank', [])
    rows = project.get('questions', [])
    def is_printed(q):
        cells = q.get('omr_boxes')
        return (q.get('layout_source') == 'card_print' and cells and all(map(valid_box, cells))
                and valid_box(q.get('write_box'))
                and max(abs(a-b) for a,b in zip(rect(cells), q['write_box'])) < 1e-4)
    if (project.get('card_mode') and not project.get('teacher_answer_source')
            and not project.get('student_answer_source') and rows
            and (all(q.get('omr_boxes') for q in rows) or any(map(is_printed, rows)))):
        return [dict(p, blank_card_template=True) if blank_source(dict(p, blank_card_template=True))
                else p for p in pages]
    return pages


def registered(reg):
    return (reg.get('accepted') is True and reg.get('alignment_checked') is True
            and reg.get('mode') != 'ai_local' and not reg.get('print_frame')
            and not reg.get('paper_frame_warning') and not reg.get('alignment_failed')
            and all(isinstance(reg.get(k, 0), (int, float)) and 0 <= reg.get(k, 0) <= 5
                    for k in ('residual_px', 'heldout_p95_px')))


def _pixels(box, w, h):
    return tuple(round(a*b) for a, b in zip(box, (w, h, w, h)))


def _matching_number(ref, scan, number, shift):
    """同一位置有同样多的黑点仍可能是另一个题号，须比较数字笔形。"""
    h, w = ref.shape
    x, y, u, v = _pixels(number, w, h)
    dx, dy = shift
    if min(x, y, w-u, h-v) < max(7, abs(dx)+2, abs(dy)+2) or min(u-x, v-y) < 3:
        return False
    digit = ref[y-1:v+1, x-1:u+1]
    window = scan[y+dy-2:v+dy+2, x+dx-2:u+dx+2]
    if (digit < 165).sum() < 8 or digit.std() < 25:
        return False
    return cv2.matchTemplate(window, digit, cv2.TM_CCOEFF_NORMED).max() >= .80


def _align_row(scan, ref, bounds, size):
    # 横排、竖排均用整组选项的外接框作一次局部平移，题号沿用同一纸面偏移。
    h, w = scan.shape
    x, y, u, v = bounds
    space = min(x, y, w-u, h-v)
    radius = min(14, round(.33*size), space-2)
    pad = min(round(.24*size), space-radius)
    target = 255-ref[y-pad:v+pad, x-pad:u+pad]
    s = pad+radius
    window = 255-scan[y-s:v+s, x-s:u+s]
    _, _, _, (a,b) = cv2.minMaxLoc(cv2.matchTemplate(window, target, cv2.TM_CCORR_NORMED))
    return a-radius, b-radius


def _shaded(scan, bounds, dx, dy, size):
    x, y, u, v = bounds
    pad = min(round(.25*size), y+dy, scan.shape[0]-v-dy)
    return pad < 2 or any(np.median(scan[j:j+pad, x+dx:u+dx]) < 170 for j in (y+dy-pad, v+dy))


def _has_trace(ref, scan, size, *, secondary=False):
    # 扫描插值、印刷字母边缘增粗和孤立噪点不能当作笔迹。空白须另查连续淡笔。
    pad = max(1, round(size * .04))
    mask = cv2.erode(ref, None, iterations=pad) < 220
    delta = cv2.subtract(ref, scan)
    delta[mask] = 0
    if secondary:
        # 主选项已有强证据，排除越过格线的少量边缘墨迹。
        margin = max(1, round(.17 * size))
        delta = delta[:, margin:-margin]
        scan = scan[:, margin:-margin]
    trace = (delta > 17) & (scan < 237)
    stats = cv2.connectedComponentsWithStats(trace.astype(np.uint8))[2][1:]
    if secondary:
        return (stats[:, 2:4].max(initial=0) >= max(4, .24*size)
                or stats[:, 4].max(initial=0) >= max(5, .025*size**2)
                or (delta > 60).sum() > .02*size**2)
    return (stats[:, 2:4].max(initial=0) >= max(4, .24*size)
            or stats[:, 4].max(initial=0) >= max(5, .012*size**2)
            or (delta > 40).sum() > .045*size**2)


def _column_trace(ref, scan, cells, picked, dx, dy, size):
    """单格取样会内缩。补查竖排格间的连续笔迹，避开已选格本身。"""
    margin = max(2, round(.14*size))
    for i, (a, b) in enumerate(zip(cells, cells[1:])):
        x, u = max(a[0], b[0]), min(a[2], b[2])
        y = a[3] if 'ABCDEFGH'[i] in picked else a[3]-margin
        v = b[1] if 'ABCDEFGH'[i+1] in picked else b[1]+margin
        if y < v and _has_trace(ref[y:v, x:u], scan[y+dy:v+dy, x+dx:u+dx], size):
            return True
    return False


def _pencil(base, seen, gain):
    """浅色整格填涂应有均匀覆盖及铅笔颗粒。纸张平滑变灰、窄划线都不算。"""
    if (gain > 40).mean() < .88 or np.median(gain) < 75:
        return False
    clear = cv2.erode(base, None, iterations=2) >= 220
    if clear.sum() < 48:
        return False
    delta = cv2.subtract(base, seen)
    if np.ptp(np.percentile(delta[clear], (10,90))) < 30:
        return False
    for a, b in zip(np.array_split(clear, 2), np.array_split(delta, 2)):
        for mask, patch in zip(np.array_split(a, 2, axis=1), np.array_split(b, 2, axis=1)):
            if mask.sum() < 8 or (patch[mask] > 40).mean() < .68:
                return False
    detail = cv2.absdiff(cv2.GaussianBlur(seen, (5,5), 1.2), seen)[clear]
    return np.median(detail) >= 3 and np.percentile(detail, 90) >= 10


def _residue(base, seen, size, main, gain):
    """强单选旁的一格残迹。不能用来判空、确认弱主格或增删多选项。"""
    if main < max(145, 3.5*gain.mean(), gain.mean()+125) or size < 16:
        return False
    ink = base < 165
    if not ink.any() or (cv2.erode(seen, None)[ink] > 185).mean() > .08:
        return False
    clear = cv2.erode(base, None, iterations=max(1,round(.04*size))) >= 220
    delta = cv2.subtract(base, seen)
    trace = (delta > 20) & clear
    if clear.sum() < 48:
        return False
    # 先用未扩张的印刷掩膜检查完整笔画，避免字母旁的划线被去底纹切成短点。
    height, width = base.shape
    strokes = cv2.connectedComponentsWithStats(((delta > 85) & (base >= 205)).astype(np.uint8))[2][1:]
    if any(w >= .5*width or h >= .9*height or (h >= .5*height and .2*width < x+w/2 < .8*width)
           for x,y,w,h,area in strokes):
        return False
    # 大片灰痕仅在主格几乎涂满、另一格灰度远低且斑驳时才视作擦除。
    # 均匀的浅涂、连贯的深色笔画、暗部面积明显的第二处填涂都保留复核。
    if main >= 185 and (delta[clear] > 17).mean() > .60:
        low, high = np.percentile(delta[clear], (10,90))
        dark = ((delta > 105) & clear)
        strokes = cv2.connectedComponentsWithStats(dark.astype(np.uint8))[2][1:]
        return (low < 30 and high < 90 and high-low > 40 and dark.mean() < .015
                and strokes[:,2:4].max(initial=0) < .22*base.shape[0])
    # 小片边缘残墨不能贯穿中央，主格很深时才允许多个分散小点。
    margin = round(.30*base.shape[1])
    center = trace[:,margin:-margin]
    stats = cv2.connectedComponentsWithStats(center.astype(np.uint8))[2][1:]
    if stats[:, 2:4].max(initial=0) >= .30*base.shape[0] or center.sum() > .03*base.size:
        return False
    blobs = cv2.connectedComponentsWithStats(trace.astype(np.uint8))[2][1:]
    flecks = sum(min(w,h) >= .12*size and area >= .025*base.size for x,y,w,h,area in blobs)
    scattered = main >= 200 and flecks >= 2 and blobs[:,4].max(initial=0) < .13*base.size
    return (flecks > 0 and trace.mean() <= (.33 if scattered else .18)
            and ((delta > 65) & clear).mean() <= (.18 if scattered else .13))


def _surround(q, peers, w, h, size):
    """查格间及格外旁写，不把相邻行正常填涂计入本题。"""
    x, y, u, v = _pixels(q['write_box'], w, h)
    margin = round(1.4*size)
    left, top, right, bottom = x-margin, y-margin, u+margin, v+margin
    for other in peers:
        if other.get('page') != q.get('page') or other.get('id') == q.get('id'):
            continue
        if not valid_box(other.get('write_box')):
            continue
        i, j, a, b = _pixels(other['write_box'], w, h)
        if i < u and a > x:
            if b <= y:
                top = max(top, (b+y)//2)
            elif j >= v:
                bottom = min(bottom, (j+v)//2)
            elif other.get('omr_boxes'):
                return None
        elif j < v and b > y:
            if a <= x:
                left = max(left, (a+x)//2)
            elif i >= u:
                right = min(right, (i+u)//2)
    return left, top, right, bottom


def compare(q, scan, ref, peers=(), *, multi=False):
    """配准后小范围校正，逐格只量印刷字母以外新增的笔迹。"""
    from core.omr import _cell_metrics, rect
    from core.omr_marks import _number

    boxes = q['omr_boxes']
    bad = Reading('', [], '同版选项框或印刷内容未核实，请核对页序和题框')
    if (ref is None or scan.ndim != 2 or ref.shape != scan.shape
            or not 2 <= len(boxes) <= 8 or not all(valid_box(b) for b in boxes)
            or not valid_box(q.get('write_box'))
            or max(abs(a-b) for a, b in zip(rect(boxes), q['write_box'])) >= 1e-4):
        return bad
    h, w = ref.shape
    cells = [_pixels(b, w, h) for b in boxes]
    size = min(min(u-x, v-y) for x, y, u, v in cells)
    if size < 10 or any(min(x, y, w-u, h-v) < 5 for x, y, u, v in cells):
        return bad
    # 手工分格未另存方向。只认按原顺序从上到下的同一列，不排序修复错序框。
    vertical = all(b[1] >= a[3] for a, b in zip(boxes, boxes[1:]))
    if vertical:
        # 检查整列两侧，防止逐格偏斜累计到相邻列。
        left, _, right, _ = zip(*cells)
        letters = 'ABCDEFGH'[:len(cells)]
        if (any(max(edge)-min(edge) > .2*size for edge in (left, right))
                or q.get('option_letters') not in (None, letters, list(letters))):
            return bad
    elif any(b[0] < a[2]-1 or abs(b[1]-a[1]) > .35*size for a, b in zip(cells, cells[1:])):
        return bad
    area = _surround(q, peers, w, h, size)
    if not area:
        return bad
    bounds = rect(cells)
    dx, dy = _align_row(scan, ref, bounds, size)
    numbers = _number({'reviewed': True}, q, boxes)
    if vertical and q.get('number_bbox'):
        # 沿用横排的单格高度上限，防止按整列放大后圈入邻题。旧版新建时可没有题号框。
        height = max(b[3]-b[1] for b in boxes)
        if (not numbers or numbers[0][3]-numbers[0][1] > max(.04, 2*height)
                or not boxes[0][1] <= (numbers[0][1]+numbers[0][3])/2 <= boxes[-1][3]):
            return bad
    if numbers and not _matching_number(ref, scan, numbers[0], (dx, dy)):
        return Reading('', [], '本题印刷题号与空白卡不符，请核对页序和位置')
    levels, marked, _ = _cell_metrics(scan, boxes, offset=(dx, dy))
    _, printed, _ = _cell_metrics(ref, boxes)
    if not printed or not marked:
        return bad
    picked = []
    main_gain = 0.
    letters_printed = True
    others = []
    for letter, base, seen, (x,y,u,v) in zip('ABCDEFGH', printed, marked, cells):
        # 同一格的框线/字母应仍在；只剩背景、大片擦白或底图已涂黑均不能作为证据。
        original = ref[y:v, x:u]
        actual = scan[y+dy:v+dy, x+dx:u+dx]
        ink = original < 165
        if (ink.sum() < max(6, .025*original.size)
                or (cv2.erode(actual, None)[ink] > 185).mean() > .12):
            return bad
        if vertical:
            # 将格间方向归一到左右，沿用横排的边缘残墨与第二处笔迹判据。
            base, seen = base.T, seen.T
        white = base >= 205
        if white.mean() < .40:
            return bad
        letters_printed &= (base < 165).sum() >= max(5, .025*base.size)
        gain = cv2.subtract(base, seen)[white]
        strong = (gain > 77) & (seen[white] < 152)
        dense = (strong.mean() >= .42 and (gain > 40).mean() >= .52
                 and np.percentile(seen[white], 15) <= 96)
        if dense or (not multi and _pencil(base, seen, gain)):
            picked.append(letter)
            main_gain = float(gain.mean()) if dense and strong.mean() >= .60 else 0.
        else:
            others.append((base, seen, gain))
    if len(picked) > 1 and not multi:
        return Reading('', levels, '多个选项有墨迹，请检查擦除或多涂')
    residual = False
    for a, b, gain in others:
        if ((gain > 65).mean() > .12 or gain.mean() > 22
                or (picked and _has_trace(a, b, size, secondary=True))):
            if not multi and picked and not residual and _residue(a, b, size, main_gain, gain):
                residual = True
                continue
            return Reading('', levels, '选项内有浅涂、擦痕或阴影，请核对')
    if picked:
        if vertical and _column_trace(ref, scan, cells, picked, dx, dy, size):
            return Reading('', levels, '选项之间有笔迹，请核对')
        # 上下查贯穿题框的暗带。竖排另查每个实涂格左右，防止横向阴影只盖住一格。
        if (_shaded(scan, bounds, dx, dy, size)
                or (vertical and any(_shaded(scan.T, (y, x, v, u), dy, dx, size)
                                     for c, (x, y, u, v) in zip('ABCDEFGH', cells) if c in picked))):
            return Reading('', levels, '选项周围有阴影或缺损，请核对')
        reason = '本机比对空白卡，主选项填涂明确，另一格仅见残迹' if residual else '本机逐格比对空白卡，确认填涂'
        return Reading(''.join(picked), levels, reason)
    # 未读出填涂并不代表空白。还要核验可圈的题号、印刷字母及本题周围。
    l, t, r, b = area
    if (numbers and letters_printed and not multi and min(l, t, w-r, h-b) >= max(5, abs(dx), abs(dy))
            and all(cv2.matchTemplate(b, a, cv2.TM_CCOEFF_NORMED)[0,0] >= .75 for a,b,_ in others)
            and not _has_trace(ref[t:b, l:r], scan[t+dy:b+dy, l+dx:r+dx], size)):
        return Reading('', levels, '与空白卡印刷一致，选项内及周围均未见作答', True)
    return Reading('', levels, '未能确认填涂或空白，请检查题号、浅涂和旁写')
