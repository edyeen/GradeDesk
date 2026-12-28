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


_SAMPLES = 5
_MEASUREMENTS = ('pdf_mm', 'scan_px', 'scan_dpi', 'scan_mm', 'scan_policy')


def _pixels(box, shape):
    h, w = shape[:2]
    return tuple(round(v * dim) for v, dim in zip(box, (w, h, w, h)))


def _layout(gray):
    """不做 OCR、不读取教师填涂。孤立双格很容易来自学号或页眉文字。"""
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
        if not valid_box(row.get('write_box')) or not 2 <= len(cells) <= 8 or not all(valid_box(b) for b in cells):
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
        if peers or (len(q['omr_boxes']) >= 3 and y > .21):
            out.append(q)
    return out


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
    """仅采信左边紧邻、确有数字形状和句点的印刷连通块，缺失时不给估算框。"""
    h, w = gray.shape
    x, y, r, b = _pixels(q['omr_boxes'][0], gray.shape)
    height = b - y
    left, right = max(0, x - round(2.6 * (r - x))), x - max(2, height // 8)
    if right <= left or height < 10:
        return None
    ink = (gray[y:b, left:right] < 165).astype('uint8')
    parts = cv2.connectedComponentsWithStats(ink)[2][1:]
    parts = sorted((int(i), int(j), int(i+a), int(j+d)) for i,j,a,d,n in parts if n >= 3)
    if not 2 <= len(parts) <= 4:
        return None
    dot = parts[-1]
    if not (dot[1] > height*.48 and max(dot[2]-dot[0], dot[3]-dot[1]) < height*.24):
        return None
    for idx, (i,j,u,v) in enumerate(parts[:-1]):
        if not (.36*height <= v-j <= .9*height and u-i < .61*height
                and 0 <= parts[idx+1][0]-u < .33*height and abs(v-dot[3]) < .2*height):
            return None
    return [round(a / dim, 6) for a, dim in (
        (left + parts[0][0], w), (y + min(p[1] for p in parts), h),
        (left + dot[2], w), (y + max(p[3] for p in parts), h))]


def _printed_rows(gray, bubbles):
    """仅在本机已有模型时读取印刷题号。临时 OCR 行（可能包含学生信息）不存入项目。"""
    from core.auto_layout import ocr_rows
    from core.ocr_setup import find_local_models
    try:
        if len(find_local_models()) < 3:
            return []
        image = gray.copy()
        image[:int(len(image)*.10)] = 255
        scratch = encode(image)
        words = ocr_rows(scratch)
        numbers = [w for w in words if w['score'] >= .90 and valid_box(w['box'])
                   and re.fullmatch(r'\s*\d{1,3}[.．、)）]?\s*', w['text'])]
        if not numbers:
            return []
        # 只补有明确印刷题号的书写区，不把答题区内的学生笔迹当作题号。
        extra = [q for q in detect_card_questions([scratch]) if not q.get('omr_boxes')]
    except (OSError, ImportError, ValueError, cv2.error):
        return []
    written = []
    for q in bubbles + extra:
        box = q['write_box']
        if not q.get('omr_boxes') and (box[1] < .14 or any(
                _overlap_box(box, other['write_box']) > .10 for other in bubbles + written)):
            continue
        num, nbox = _match_printed_number(box, numbers)
        if not num or nbox[2] > box[0]+.003 or nbox[3]-nbox[1] > .045:
            continue
        q['_printed_number'] = num
        q.setdefault('number_bbox', nbox)
        if not q.get('omr_boxes'):
            written.append(q)
        elif _section_is_multi_choice(box[1], words):
            q['type'] = '涂卡多选'
    return written


def _clean(rgb, gray, questions):
    """遮住页眉个人信息，保留四角定位块。只弱化有证据的格内涂痕，不补画字母。"""
    h, w = rgb.shape[:2]
    top = min((q['write_box'][1] for q in questions), default=.15)
    cut = max(0, round(min(.28, top - .01) * h))
    rgb[:cut, round(.08*w):round(.92*w)] = 255
    rgb[round(.12*h):cut] = 255
    for q in questions:
        for cell in q.get('omr_boxes', []):
            x, y, r, b = _pixels(cell, rgb.shape)
            i, j, u, v = _pixels(cell, gray.shape)
            pad = max(1, round(min(r-x, b-y)*.10))
            inside = rgb[y+pad:b-pad, x+pad:r-pad]
            if not inside.size:
                continue
            # 只在选项内部取对齐样本的亮部。不同卷未涂的同一格可以显露印刷字母。
            patch = cv2.resize(gray[j:v, i:u], (r-x, b-y))[pad:-pad, pad:-pad]
            if (patch < 190).mean() > .45:
                # 单份或全班同涂时无从恢复原字，保留可见边界和空白内区。
                inside[:] = 255
            elif (cv2.cvtColor(inside, cv2.COLOR_RGB2GRAY) < 190).mean() > .35:
                inside[:] = patch[:, :, None]


def _side(pages, side, progress):
    usable = [p for p in pages if not scan_problem([p], teacher=True)]
    pool = usable or pages
    candidates = []
    for i in np.linspace(0, len(pool)-1, min(_SAMPLES, len(pool)), dtype=int):
        page = pool[i]
        gray = cv2.cvtColor(decode(page), cv2.COLOR_RGB2GRAY)
        scale = min(1., 2000 / max(gray.shape))
        if scale < 1:
            gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        candidates.append((page, gray, _layout(gray)))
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
        if (len(combined), sum(len(q['omr_boxes']) for q in combined)) > (
                len(rows), sum(len(q['omr_boxes']) for q in rows)):
            rows = combined
    elif sum(bool(qs) for _, _, qs in candidates) > 1 and not any(
            _support(rows, other) for _, _, other in candidates if rows is not other):
        # 多张均有格但互相无法定位，宁可让教师手调，也不随意选择一套题框。
        rows = []
        incompatible = True
    if not incompatible:
        progress(f'正在核对第 {side} 面的印刷题号')
        rows.extend(_printed_rows(light, rows))
    rgb = decode(page)
    _clean(rgb, light, rows)
    template = encode(rgb, f'学生卡定位模板第 {side} 面')
    template.update({k:deepcopy(page[k]) for k in _MEASUREMENTS if k in page})
    template['student_card_template'] = True
    for q in rows:
        if not q.get('omr_boxes'):
            continue
        number = _number_box(light, q)
        if number:
            q['number_bbox'] = number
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
    # 有重号或缺号时不要把读到的少数题号提前排序，保留整套原位置供老师核对。
    numbers = [q.pop('_printed_number', None) for q in questions]
    if all(numbers) and len(set(numbers)) == len(questions):
        numbered = sorted(zip(numbers, questions), key=lambda pair: pair[0])
    else:
        numbered = list(enumerate(questions, 1))
    questions = []
    for number, q in numbered:
        label = str(number)
        title = '/'.join(q.get('option_letters', [])) or q['type']
        q.update(id=f"P{q['page']}:P{q['page']}-Q{label}", label=label, prompt=f'第 {label} 题（{title}）',
                 answer='', rubric='', confirmed=False, needs_context=True, layout_confirmed=False)
        questions.append(q)
    return templates, seed_layout(questions)
