"""应用题整块含题干。只优化已确定的纸面批注，不参与读题、判分或解锁。"""
from decimal import Decimal
import re
import unicodedata

import cv2
import numpy as np

from core.geometry import check_box, decode
from core.marks import CHECK_VERDICTS, DECIDED, valid_box


def _crop(image, box):
    h, w = image.shape[:2]
    l, t, r, b = box
    return image[int(t*h):int(np.ceil(b*h)), int(l*w):int(np.ceil(r*w))]


def _lower_content(image, area):
    """未给笔迹框时只为避让印刷和手写寻找占用范围，不据此认定学生答案。"""
    l, t, r, b = area
    y = t+.45*(b-t)
    patch = _crop(image, [l, y, r, b])
    dark = patch < 175
    if dark.ndim == 3:
        dark = dark.any(axis=2)
    rows, cols = np.nonzero(dark)
    if len(rows) < 10:
        return None
    h, w = image.shape[:2]
    return [l+int(cols.min())/w, y+int(rows.min())/h,
            l+(int(cols.max())+1)/w, y+(int(rows.max())+1)/h]


def _tick(area, ink, paper, image):
    w, h = paper
    l, t, r, b = area
    x, y, u, v = ink
    # 先找过程两侧。局部比作答框宽时，沿着同一行向外让开。
    def clear(box):
        margin = [box[0]-.5/w, box[1]-.5/h, box[2]+.5/w, box[3]+.5/h]
        return image is None or not np.any(_crop(image, margin) < 195)

    for mm in (14, 11, 8, 6):
        dx, dy = mm/(2*w), .72*mm/(2*h)
        if r-l < 2*dx or b-t < 2*dy:
            continue
        for gap in (1.8, 4, 7):
            right, left = u+gap/w+dx, x-gap/w-dx
            centers = [(cx, y+(v-y)*f) for f in (.60, .82, .35) for cx in (right, left)]
            centers.append(((x+u)/2, v+gap/h+dy))
            for cx, cy in centers:
                cx = min(r-dx, max(l+dx, cx))
                cy = min(b-dy, max(t+dy, cy))
                box = check_box([cx, cy], paper, mm)
                if not (box[0] >= u+.7/w or box[2] <= x-.7/w or box[1] >= v+.7/h):
                    continue
                if clear(box):
                    return box, mm
        # 多列列式可能只有外包框内部留白。必须有图像证据才能落在框内。
        if image is not None:
            for fx in (.9, .1, .7, .3, .5):
                for fy in (.75, .55, .9):
                    cx = min(r-dx, max(l+dx, x+(u-x)*fx))
                    cy = min(b-dy, max(t+dy, y+(v-y)*fy))
                    box = check_box([cx, cy], paper, mm)
                    if clear(box):
                        return box, mm
    return None


def _last_line_error(row, lines):
    """只核对已有判因，不用计算所得的标准答案反推错误行。"""
    def compact(value):
        return ''.join(unicodedata.normalize('NFKC', str(value or '')).split())

    if len(lines) < 2 or row.get('math_read_conflict'):
        return False
    number = r'[-+]?\d+(?:\.\d+)?%?'
    unit = r'[a-zA-Z一-龥]{1,5}'

    def value(text):
        # 只忽略单位外的括号，不忽略正负号、小数点、百分号或不同单位。
        match = re.fullmatch(rf'({number})(?:\(({unit})\)|({unit}))?', text)
        return (match[1], match[2] or match[3]) if match else None

    end = compact(lines[-1])
    result = value(end[1:]) if end.startswith('=') else None
    evidence = compact(row.get('last_line'))
    if evidence and (not evidence.startswith('=') or value(evidence[1:]) != result):
        return False
    reason = compact(row.get('reason'))
    if not result or re.search(r'不确定|疑似|可能|不清|无法|并非|不是|(?:列式|前面步骤|关系式)(?:错误|不正确)', reason):
        return False
    step = r'(?:最后一步|末步|末行)'
    correct_setup = re.search(r'(?:列式|关系式|前面步骤)[-+×÷*/°%=().\d]{0,80}(?:均|都|方向)?正确', reason)
    if not correct_setup and not re.match(rf'^(?:仅)?{step}', reason):
        return False
    prefix = rf'(?:^|[,。;])(?:但|属|仅)?(?:学生)?{step}'
    # “末步…计算错误”中若带算式，必须是转录的前一行，且末答有独立佐证。
    previous = compact(lines[-2]).lstrip('=')
    confirmed = bool(evidence or row.get('math_read_verified') is True)
    stated = re.search(rf'{prefix}(?:算成|写成|算得|写为)([^,。;]+)', reason)
    if stated:
        actual = value(stated[1])
        if not actual or actual[0] != result[0] or (actual[1] and actual[1] != result[1]):
            return False
        if not re.search(r'[,。;](?:按(?:照)?(?:评分)?规则)?(?:最终)?结果错误(?:判错)?(?:且|$|[,。;])', reason):
            return False
        # 首次落笔可能早于独读。须有完整末答和相邻算式，或明确对举同单位的两种读数。
        expected = re.search(r'[,。;]正确结果应为([^,。;]+)', reason)
        if expected:
            other = value(expected[1])
            if (not other or other[1] != result[1] or other[0].endswith('%') != result[0].endswith('%')
                    or Decimal(other[0].rstrip('%')) == Decimal(result[0].rstrip('%'))):
                return False
        cited = previous and re.search(rf'(?:^|[,。;]){re.escape(previous)}应为', reason)
        contrasted = (correct_setup and expected and expected.start() == stated.end()
                      and actual[1] and 'math_read_verified' not in row)
        return bool(confirmed or (actual == result and (cited or contrasted)))
    error = re.search(rf'{prefix}([-+×÷*/%=().\d]{{0,80}})(?:计算|运算)?(?:错误|算错)(?=$|[,。;])', reason)
    return bool(error and (not error[1] or (confirmed and error[1] == previous)))


def _follow_edge(strip):
    """从与识别框重合的一行向外跟笔，遇到空隙或无关联的文字即停。"""
    if not strip[0].any():
        return 0, True
    for i in range(1, len(strip)):
        if not strip[i].any():
            return i-1, True
        previous = strip[i-1]
        near = previous.copy()
        near[1:] |= previous[:-1]
        near[:-1] |= previous[1:]
        if not (near & strip[i]).any():
            return i-1, False
    return len(strip)-1, False


def _complete_ink(ink, image, paper, bounds):
    """仅为绘图补齐原框截断的字，不改答案坐标。返回补齐框及边沿是否停在空隙。"""
    h, w = image.shape[:2]
    x, y, u, v = ink
    l, t, r, b = bounds
    # 多行算式的等号可能已在原框外，按整组列式共用的列投影补左右，不跨空列。
    left = max(int(l*w), int(x*w)-round(8*w/paper[0]))
    right = min(int(r*w), int(np.ceil(u*w))+round(8*w/paper[0]))
    top = min(int(y*h), max(int(t*h), int(y*h)-round(4*h/paper[1])))
    # 框上移时，末行可能只覆盖字的上半部。仅沿连续笔画跟到空行，仍受本题下沿约束。
    bottom = min(int(b*h), int(np.ceil(v*h))+round(8*h/paper[1]))
    i, j = int(x*w)-left, int(np.ceil(u*w))-left
    start, cut = int(y*h)-top, int(np.ceil(v*h))-top
    patch = image[top:bottom, left:right]
    if not (0 <= i < j <= patch.shape[1] and 0 <= start < cut <= len(patch)):
        return ink, False
    dark = patch < 175
    if dark.ndim == 3:
        dark = dark.any(axis=2)
    cols = dark[start:cut].any(axis=0)
    if cols[i]:
        while i > 0 and cols[i-1]:
            i -= 1
    if cols[j-1]:
        while j < len(cols) and cols[j]:
            j += 1
    complete = not ((i == 0 and cols[i]) or (j == len(cols) and cols[j-1]))
    dark = dark[:, i:j]
    up, before = _follow_edge(dark[start::-1])
    down, after = _follow_edge(dark[cut-1:])
    return [(left+i)/w, (top+start-up)/h, (left+j)/w, (top+cut+down)/h], complete and before and after


def _last_step(row, ink, image, paper):
    # 不凭题号、数值差异或末行位置猜测错误。图上行数一致且末行独立才截取。
    lines = [s.strip() for s in str(row.get('transcription') or '').splitlines() if s.strip()]
    if not _last_line_error(row, lines):
        return None
    h, w = image.shape[:2]
    dark = _crop(image, ink) < 175
    if dark.ndim == 3:
        dark = dark.any(axis=2)
    active = dark.sum(axis=1) >= max(2, round(.2*w/paper[0]))
    runs = np.flatnonzero(np.diff(np.r_[0, active, 0])).reshape(-1, 2)
    if len(runs) != len(lines):
        return None
    a, b = map(int, runs[-1])
    gap = a-int(runs[-2, 1])
    if (gap*paper[1]/h < .8 or (b-a)*paper[1]/h < 2
            or np.min(runs[:, 1]-runs[:, 0]) < .45*(b-a)):
        return None
    yy, xx = np.nonzero(dark[(a-gap//2):])
    if not len(xx) or np.ptp(xx) < .25*dark.shape[1]:
        return None
    x0, y0 = int(ink[0]*w), int(ink[1]*h)+a-gap//2
    return [(x0+int(xx.min()))/w, (y0+int(yy.min()))/h,
            (x0+int(xx.max())+1)/w, (y0+int(yy.max())+1)/h], y0/h


def _clear_ellipse(image, target, box, paper, *, whole=False):
    """椭圆内含完整末行，线宽加少量余量不擦笔，且不圈入邻近的其他笔迹。"""
    l, t, r, b = box
    x, y, u, v = target
    if not whole and not (l < x < u < r and t < y < v < b):
        return False
    h, w = image.shape[:2]
    margin = .3  # 毫米，默认红圈线宽为 0.4 毫米
    sample = [l-margin/paper[0], t-margin/paper[1], r+margin/paper[0], b+margin/paper[1]]
    patch = _crop(image, sample)
    dark = patch < 195
    if dark.ndim == 3:
        dark = dark.any(axis=2)
    yy, xx = np.nonzero(dark)
    px = (xx+int(sample[0]*w)+.5)/w
    py = (yy+int(sample[1]*h)+.5)/h
    own = (px >= x) & (px <= u) & (py >= y) & (py <= v)
    if not whole and not own.all():
        # 分行仍只看深笔画。仅接纳紧贴末行深笔画的一像素抗锯齿边，
        # 不跨白缝、不沿灰色扩散，灰边也必须完整处在圈线内侧。
        strong = patch[yy, xx] < 175
        if strong.ndim == 2:
            strong = strong.any(axis=1)
        seed = np.zeros(dark.shape, np.uint8)
        seed[yy, xx] = own & strong
        own |= ~strong & (cv2.dilate(seed, None)[yy, xx] != 0)
    radius = np.hypot((2*px-l-r)/(r-l), (2*py-t-b)/(b-t))
    clearance = margin*2/min((r-l)*paper[0], (b-t)*paper[1])
    return own.any() and np.all(radius[own] < 1-clearance) and np.all(radius[~own] > 1+clearance)


def _whole_circle(image, ink, paper, bounds):
    """上下受题干和邻题限制时，横向留量并稍移圆心，保留整个过程。"""
    x, y, u, v = ink
    l, t, r, b = bounds
    original = None
    for pad in (.22, .34, .46, .58, .70):
        dx = max(1.4/paper[0], pad*(u-x))
        dy = max(1.1/paper[1], pad*(v-y))
        for offset in (0, .12, -.12):
            shift = offset*(u-x)
            box = [max(l, x-dx+shift), max(t, y-dy), min(r, u+dx+shift), min(b, v+dy)]
            if image is None or _clear_ellipse(image, ink, box, paper, whole=True):
                return box
            if original is None:
                original = box
            # 识别框本身可能留有空白。只撤回额外纵向留量，不能裁进笔迹框。
            for top, bottom in ((y, box[3]), (box[1], v), (y, v)):
                if box[1] <= top < bottom <= box[3]:
                    tight = [box[0], top, box[2], bottom]
                    if _clear_ellipse(image, ink, tight, paper, whole=True):
                        return tight
    return original


def adjust_mark(row, question, paper, image, *, paper_ink=None):
    if (row.get('verdict') not in DECIDED or any(row.get(k) for k in
            ('is_blank', 'manual_mark', 'teacher_position', 'position_pending', 'geometry_review',
             'uncertain', 'crop_suspect', 'source_location_conflict',
             'final_source_conflict', 'model_request_failed', 'incomplete_review_hold'))):
        return
    # 有 print_frame 时 answer_bbox 已转为纸面坐标，ink_bbox 仍可能在模板空间。
    ink = row.get('final_answer_bbox') or row.get('answer_bbox') or paper_ink or row.get('ink_bbox')
    area = question.get('write_box')
    if not valid_box(area):
        return
    w, h = paper
    l, t, r, b = area
    number = question.get('number_bbox')
    if valid_box(number):
        t = max(t, number[3])
    bounds = [max(l, .003)+.6/w, t+.6/h, min(r, .997)-.6/w, b-.6/h]
    l, t, r, b = bounds
    if not valid_box(bounds):
        return
    if isinstance(image, dict):
        image = decode(image)
    fallback = row.get('template_mark_fallback')
    if fallback:
        if image is None or row['verdict'] not in CHECK_VERDICTS:
            return
        ink = _lower_content(image, bounds)
    if not valid_box(ink):
        return
    x, y, u, v = ink
    if not (l < (x+u)/2 < r and t < (y+v)/2 < b):
        return
    if row['verdict'] in CHECK_VERDICTS:
        result = _tick(bounds, ink, paper, image)
        if result:
            box, mm = result
            row.update(mark_box=box, check_mm=mm, geometry_note='应用题在本题作答旁落勾')
            if fallback:
                row['math_clearance'] = [area[:], list(paper), row['verdict']]
                row['mapping_note'] = row['geometry_note'] = '未定位具体笔迹，批注放在本题下部留白'
        elif not fallback:
            # 无可核验的空白，缩小后仍留在本题，避免旧勾越过页边或落入邻题。
            mm = min(6., (r-l)*w, (b-t)*h/.72)
            dx, dy = mm/(2*w), .72*mm/(2*h)
            cx = max(l+dx, min(r-dx, u))
            cy = max(t+dy, min(b-dy, v))
            row.update(mark_box=check_box([cx, cy], paper, mm), check_mm=mm,
                       geometry_note='应用题留白不足，已缩小至本题作答边缘')
        return

    last = None
    if image is not None and not row.get('revision_state'):
        ink, complete = _complete_ink(ink, image, paper, bounds)
        if complete and not row.get('teacher_verdict') and not row.get('teacher_transcription'):
            last = _last_step(row, ink, image, paper)
    if last:
        target, limit = last
        left, top, right, bottom = target
        for pad in (.22, .28, .34, .42):
            dx, dy = max(1.4/w, pad*(right-left)), max(1.1/h, pad*(bottom-top))
            box = [max(l, left-dx), max(t, limit, top-dy), min(r, right+dx), min(b, bottom+dy)]
            if _clear_ellipse(image, target, box, paper):
                row.update(mark_box=box, geometry_note='应用题末步计算错误')
                return
    box = _whole_circle(image, ink, paper, bounds)
    if valid_box(box):
        row.update(mark_box=box, geometry_note='应用题作答范围留边')
