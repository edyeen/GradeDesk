"""用有限份已填学生卡提取待核对版面。模板仅供显示和配准，不能用作判空基准。"""
from copy import deepcopy
import re

import cv2
import numpy as np

from core.card_layout import detect_card_questions, _match_printed_number, _overlap_box, _section_is_multi_choice
from core.geometry import decode, encode
from core.layout import seed_layout
from core.marks import valid_box
from core.scan_size import scan_problem
from core.student_card_numbers import _vertical_rule, bind_bubbles, bind_sections, number_candidates, recover_headings
from core.student_card_grid import clear_fills, merge_rows, restore_rows
from core.student_card_fill import recover_fill_rows
from core.card_side import print_quality


_SAMPLES = 5
_MEASUREMENTS = ('pdf_mm', 'scan_px', 'scan_dpi', 'scan_mm', 'scan_policy')


def _pixels(box, shape):
    h, w = shape[:2]
    return tuple(round(v * dim) for v, dim in zip(box, (w, h, w, h)))


def _looks_like_writing(gray, cells):
    """Two handwritten loops on a long answer line can look like tiny A/B cells."""
    if len(cells) != 2:
        return False
    x, top, r, b = cells[0][0], min(c[1] for c in cells), cells[-1][2], max(c[3] for c in cells)
    if r-x >= .036 or b-top >= .012:
        return False
    h,w = gray.shape
    strip = gray[round(b*h):round((b+.012)*h), round(max(0,x-.009)*w):round((r+.095)*w)]
    if strip.shape[1] < .10*w or not strip.size:
        return False
    ink = cv2.dilate((strip < 170).astype('uint8'),np.ones((max(3,round(.0025*h)),1),np.uint8))
    return bool(ink.mean(axis=1).max() > .97)


def _layout(gray):
    """不做 OCR、不读取教师填涂。孤立双格很容易来自学号或页眉文字。"""
    from core.omr import _is_sample_group
    from core.student_card_grid import horizontal_pairs

    # 连排方格中间一格涂满时会吞掉两条分隔线。仅去掉大块深色内核，
    # 留下外缘供既有检测器定位。后续仍在原图验证，不按相邻行外推。
    probe = gray.copy()
    depth = cv2.distanceTransform((gray < 175).astype('uint8'), cv2.DIST_L2, 5)
    probe[depth > max(2, round(min(gray.shape)*.003))] = 255
    try:
        rows = detect_card_questions([probe], use_ocr=False, read_teacher_fills=False)
    except (ValueError, cv2.error):
        return []
    groups = []
    for row in rows:
        cells = row.get('omr_boxes') or []
        if (not valid_box(row.get('write_box')) or not 2 <= len(cells) <= 8
                or not all(valid_box(b) for b in cells) or _looks_like_writing(gray, cells)):
            continue
        # 每格必须有印迹，且至少有一格能看到留白，排除整排实心定位块。
        ratios = []
        for cell in cells:
            x, y, r, b = _pixels(cell, gray.shape)
            if r > x and b > y:
                ratios.append(float((gray[y:b, x:r] < 185).mean()))
        if len(ratios) == len(cells) and min(ratios) > .035 and min(ratios) < .65:
            groups.append(row)
    out = []
    for q in groups:
        x, y, r, b = q['write_box']
        peers = [p for p in groups if p is not q and len(p['omr_boxes']) == len(q['omr_boxes'])
                 and abs(p['write_box'][0] - x) < .025 and abs(p['write_box'][2] - r) < .025]
        # 去掉深色内核会把示例左侧的实心块也挖空，孤立行用原图复核一次。
        if peers or (len(q['omr_boxes']) >= 3 and y > .21 and not _is_sample_group(gray, q['omr_boxes'])):
            out.append(q)
    horizontal_pairs(gray, groups, out)
    return restore_rows(gray, out)


def _support(rows, other):
    """近似同位置且选项数一致才算支持，允许小幅偏移，绝不跨卷拷贝坐标。"""
    if not rows or not other:
        return 0
    boxes = np.array([q['write_box'] for q in other])
    counts = np.array([len(q['omr_boxes']) for q in other])
    return sum(bool(np.any((counts == len(q['omr_boxes'])) &
                           (np.max(np.abs(boxes-q['write_box']), axis=1) < .027)))
               for q in rows)


def _align(reference, sample):
    """只合成同版小幅平移/偏转的样本。拟合失败时不用该份补图。"""
    h, w = reference.shape
    if abs((sample.shape[1] / sample.shape[0]) / (w / h) - 1) > .03:
        return None
    scale = min(1., 850 / max(h, w))
    size = (round(w * scale), round(h * scale))
    def edges(image):
        small = cv2.resize(image, size, interpolation=cv2.INTER_AREA)
        # 边缘比实心涂痕更稳定，避免依据不同学生的深色填涂对齐。
        return cv2.Canny(small, 40, 110)
    try:
        score, transform = cv2.findTransformECC(
            edges(reference), edges(sample), np.eye(2, 3, dtype=np.float32),
            cv2.MOTION_EUCLIDEAN, (cv2.TERM_CRITERIA_COUNT | cv2.TERM_CRITERIA_EPS, 40, 1e-5),
            None, 9)
    except cv2.error:
        return None
    if not (score > .65 and abs(transform[1, 0]) < .07
            and np.max(np.abs(transform[:, 2]) / size) < .06):
        return None
    transform[:, 2] /= scale
    sample = cv2.resize(sample, (w, h), interpolation=cv2.INTER_AREA)
    return cv2.warpAffine(sample, transform, (w, h), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
                          borderMode=cv2.BORDER_REPLICATE)


def _number_box(gray, q):
    """提取紧邻选项的数字候选，带点和不带点均交本机 OCR 核实。"""
    h, w = gray.shape
    x, y, r, b = _pixels(q['omr_boxes'][0], gray.shape)
    height = b - y
    left, right = max(0, x - round(2.6 * (r - x))), x - max(2, height // 8)
    if right <= left or height < 10:
        return None
    ink = (gray[y:b, left:right] < 165).astype('uint8')
    parts = cv2.connectedComponentsWithStats(ink)[2][1:]
    parts = sorted((int(i), int(j), int(i+a), int(j+d)) for i,j,a,d,n in parts if n >= 3)
    # 首列搜索带会碰到左外框。只剔除与后续字形分离、上下贯通的左端竖线，
    # 不能把紧邻的十位数字裁掉，也不据此推断题号。
    if parts:
        i,j,u,v = parts[0]
        if ((j == 0 or v == height) and _vertical_rule(gray,left+i,y,left+u,b)
                and (len(parts) == 1 or parts[1][0]-u >= .50*height)):
            parts = parts[1:]
    if not 1 <= len(parts) <= 4:
        return None
    dot = parts[-1]
    has_dot = dot[1] > height*.48 and max(dot[2]-dot[0], dot[3]-dot[1]) < height*.24
    digits = parts[:-1] if has_dot else parts
    if not 1 <= len(digits) <= 3:
        return None
    for idx, (i,j,u,v) in enumerate(digits):
        if not (.36*height <= v-j <= .96*height and u-i < .68*height
                and (idx+1 == len(parts) or 0 <= parts[idx+1][0]-u < .33*height)
                and abs(v-dot[3]) < .2*height):
            return None
    return [round(a / dim, 6) for a, dim in (
        (left + parts[0][0], w), (y + min(p[1] for p in parts), h),
        (left + dot[2], w), (y + max(p[3] for p in parts), h))]


def _printed_rows(gray, bubbles):
    """仅在本机已有模型时读取印刷题号。临时 OCR 行（可能包含学生信息）不存入项目。"""
    from core.auto_layout import ocr_rows
    from core.ocr_setup import find_local_models
    from core.student_card_fill import bubble_owns_number
    from core.student_card_numbers import _same_line
    for q in bubbles:
        number = _number_box(gray, q)
        if number:
            q['number_bbox'] = number
    words = []
    scratch = None
    try:
        if len(find_local_models()) >= 3:
            image = gray.copy()
            image[:int(len(image)*.10)] = 255
            scratch = encode(image)
            words = recover_headings(gray, ocr_rows(scratch))
    except (OSError, ImportError, ValueError, cv2.error):
        scratch = None
    bind_bubbles(gray, bubbles, words, read_crops=scratch is not None)
    bind_sections(bubbles, words)
    for q in bubbles:
        if _section_is_multi_choice(q['write_box'][1], words):
            q['type'] = '涂卡多选'
    try:
        numbers = [w for w in words if w['score'] >= .90 and valid_box(w['box'])
                   and re.fullmatch(r'\s*\d{1,3}[.．、)）]?\s*', w['text'])
                   and not bubble_owns_number(w['box'], bubbles)]
        if not numbers:
            return []
        # 只补有明确印刷题号的书写区，不把答题区内的学生笔迹当作题号。
        extra = [q for q in detect_card_questions([scratch]) if not q.get('omr_boxes')]
    except (OSError, ImportError, ValueError, cv2.error):
        return []
    written = []
    for q in extra:
        box = q['write_box']
        if not q.get('omr_boxes') and (box[1] < .14 or any(
                _overlap_box(box, other['write_box']) > .10 for other in bubbles + written)):
            continue
        # 断开的外框顶边也可能像下划线。单行填空只能用紧邻本行左侧的印刷号。
        nearby = [w for w in numbers if _same_line(box, w['box'])] if q['type'] == '填空题' else numbers
        num, nbox = _match_printed_number(box, nearby)
        if not num or nbox[2] > box[0]+.003 or nbox[3]-nbox[1] > .045:
            continue
        q['_printed_number'] = num
        q['number_bbox'] = nbox
        written.append(q)
    bind_sections(written, words)
    recover_fill_rows(gray, written, bubbles, words)
    return written


def _mask_header(rgb, cut):
    """Clear the name band but retain the solid corner bars even if one extends into it."""
    h, w = rgb.shape[:2]
    limit = min(cut, round(.12*h))
    if not limit:
        return
    band = rgb[:limit]
    bars = []
    width = round(.18*w)
    for x0 in (0, w-width):
        mask = (cv2.cvtColor(band[:, x0:x0+width], cv2.COLOR_RGB2GRAY) < 110).astype('uint8')
        _, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
        for k,(x,y,a,b,area) in enumerate(stats[1:], 1):
            if (0 < x and x+a < width and 0 < y and y+b < limit
                    and .007*w <= a <= .10*w and .003*h <= b <= .04*h
                    and .60 <= a/b <= 6.6 and area >= .78*a*b):
                bars.append((x0+x, y, labels[y:y+b,x:x+a] == k))
    rgb[:cut, round(.08*w):round(.92*w)] = 255
    rgb[limit:cut] = 255
    for x,y,solid in bars:
        b,a = solid.shape
        band[y:y+b,x:x+a][solid] = 0


def _clean(rgb, gray, questions, count=1):
    """只修改派生模板，不将模板用作学生判空的依据。"""
    from core.student_card_clean import clean_writing
    h = rgb.shape[0]
    top = min((q['write_box'][1] for q in questions), default=.15)
    cut = max(0, round(min(.28, top - .01) * h))
    _mask_header(rgb, cut)
    clear_fills(rgb, gray, questions)
    clean_writing(rgb, gray, questions, count)


def _samples(pool):
    # 先按原顺序均匀取样。仅遇到近空白页时才补抽，不让透印参与提亮。
    first = np.linspace(0, len(pool)-1, min(_SAMPLES, len(pool)), dtype=int).tolist()
    fallback = None
    count = 0
    for i in first + [j for j in range(len(pool)) if j not in first]:
        page = pool[i]
        gray = cv2.cvtColor(decode(page), cv2.COLOR_RGB2GRAY)
        scale = min(1., 2000 / max(gray.shape))
        if scale < 1:
            gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        if print_quality(gray) == 'faint':
            if fallback is None:
                fallback = page, gray
            continue
        yield page, gray
        count += 1
        if count >= _SAMPLES:
            return
    if not count and fallback is not None:
        yield fallback


def _side(pages, side, progress):
    visible = [p for p in pages if not p.get('card_scan_faint')]
    usable = [p for p in visible if not scan_problem([p], teacher=True)]
    candidates = [(page, gray, _layout(gray)) for page, gray in _samples(usable or visible or pages[:1])]
    # 优先选多份一致的版面，避免被少量混入的其他试卷、密集表格误导。
    def score(item):
        groups = item[2]
        votes = sum(_support(groups, other) for _, _, other in candidates if other is not groups)
        return votes, len(groups), sum(len(q['omr_boxes']) for q in groups)
    page, ref, rows = max(candidates, key=score)
    light = ref.copy()
    count = 1
    for _, gray, _ in candidates:
        if gray is ref:
            continue
        aligned = _align(ref, gray)
        if aligned is not None:
            # 容忍一个像素的配准误差，减少细框被最亮值擦断。
            np.maximum(light, cv2.erode(aligned, np.ones((3,3), np.uint8)), out=light)
            count += 1
    incompatible = False
    if count > 1:
        combined = _layout(light)
        rows = merge_rows(rows, combined)
    elif sum(bool(qs) for _, _, qs in candidates) > 1 and not any(
            _support(rows, other) for _, _, other in candidates if rows is not other):
        # 多张均有格但互相无法定位，宁可让教师手调，也不随意选择一套题框。
        rows = []
        incompatible = True
    if not incompatible:
        progress(f'正在核对第 {side} 面的印刷题号')
        rows.extend(_printed_rows(light, rows))
    rgb = decode(page)
    _clean(rgb, light, rows, count)
    template = encode(rgb, f'学生卡定位模板第 {side} 面')
    template.update({k:deepcopy(page[k]) for k in _MEASUREMENTS if k in page})
    template['student_card_template'] = True
    progress(f'第 {side} 面采用 {count} 份样本，检出 {len(rows)} 道题。请核对题号和选项，漏检可手动补框。')
    return template, rows


def build_student_card_layout(pages, duplex, progress=lambda message: None):
    """学生原页按正背交替输入。只创建独立模板和待核对题目，不消耗任何学生卷。"""
    faces = 2 if duplex else 1
    if not pages or len(pages) % faces:
        raise ValueError('请至少提供一份完整学生卡，双面需正背交替并保留空白背面。')
    templates, questions = [], []
    for side in range(1, faces+1):
        progress(f'正在本机提取学生卡第 {side} 面的选项框')
        template, rows = _side(pages[side-1::faces], side, progress)
        templates.append(template)
        for q in rows:
            q['page'] = side
            questions.append(q)
    return templates, seed_layout(number_candidates(questions))
