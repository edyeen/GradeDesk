"""答题卡批注只取学生选项。题号仅用于已确认的空白题。"""
from math import sqrt
import re
import unicodedata

from core.marks import CHECK_VERDICTS, DECIDED, valid_box


def automatic(row, q):
    return bool(q and q.get('omr_boxes') and not (row.get('manual_mark') or row.get('teacher_position')))


def _picked(row, cells):
    # 与 omr.read 一致，字母对应印刷顺序。多选不能把中间未涂的格一起圈上。
    text = unicodedata.normalize('NFKC', str(row.get('transcription') or '')).upper()
    text = re.sub(r'[\s,、;+，]+', '', text)
    letters = 'ABCDEFGH'[:len(cells)]
    if text:
        if any(c not in letters for c in text):
            return []
        return [cell for letter, cell in zip(letters, cells) if letter in text]
    if not row.get('teacher_transcription'):
        # 旧记录仅保留实涂框时，必须能唯一对应一个选项。
        for key in ('ink_bbox', 'answer_bbox'):
            box = row.get(key)
            if valid_box(box):
                hits = [cell for cell in cells if max(abs(a-b) for a,b in zip(cell,box)) < 1e-4]
                return hits if len(hits) == 1 else []
    return []


def _number(row, q, cells):
    if not (row.get('teacher_verdict') or (row.get('reviewed') and not row.get('auto_approved'))):
        return []
    left = min(b[0] for b in cells)
    top, bottom = min(b[1] for b in cells), max(b[3] for b in cells)
    for box in (q.get('number_bbox'), row.get('print_number_bbox')):
        if valid_box(box):
            x,y,u,v = box
            if (0 <= left-u <= .12 and u-x <= .09 and v-y <= max(.04, 2*(bottom-top))
                    and abs((y+v-top-bottom)/2) <= max(.012, .85*(bottom-top))):
                return [box]
    return []


def _ellipse(cell):
    # 矩形四角在外接椭圆上。不能只把矩形的宽高当作椭圆直径。
    x,y,u,v = cell
    dx,dy = (u-x)*(sqrt(2)-1)/2, (v-y)*(sqrt(2)-1)/2
    return [x-dx, y-dy, u+dx, v+dy]


def _tick(cell, paper, below):
    x,y,u,v = cell
    w,h = paper
    cx = (x+u)/2
    width = min(10, max(7.5, (u-x)*w*1.15), 2*w*min(cx-.003,.997-cx))
    top = v + .3/h
    height = min(width*.64, (below-top)*h-.4)
    if height < 1.5:
        return None
    half = min(width, height*2.2)/(2*w)
    return [cx-half, top, cx+half, top+height/h]


def mark_boxes(row, q, paper, *, run=None, questions=()):
    cells = q['omr_boxes']
    if (row.get('verdict') not in DECIDED or not 2 <= len(cells) <= 8
            or not all(valid_box(b) for b in cells) or row.get('region_stale')):
        return []
    blank = row.get('is_blank')
    side = row.get('page', q.get('page', 1))
    if q.get('page', side) != side or (blank and row['verdict'] != 'incorrect'):
        return []
    frame = (run or {}).get('registrations', {}).get(str(side), {}).get('print_frame')
    if frame:
        from core.print_geometry import physical_box
    if blank:
        if frame:
            # 旧记录的 print_number_bbox 已是纸面坐标，统一在纸面检查题号和选项的相对位置。
            cells = [physical_box(b, frame) for b in cells]
            if not all(valid_box(b) for b in cells):
                return []
            q = dict(q, number_bbox=physical_box(q.get('number_bbox'), frame))
        selected = _number(row, q, cells)
    else:
        selected = _picked(row, cells)
        if frame:
            selected = [physical_box(b, frame) for b in selected]
    if not selected or not all(valid_box(b) for b in selected):
        return []
    boxes = []
    for cell in selected:
        if not blank and row['verdict'] in CHECK_VERDICTS:
            below = .997
            for other in questions:
                if other.get('page') != side or other.get('id') == q.get('id'):
                    continue
                b = other.get('write_box')
                if frame:
                    b = physical_box(b, frame)
                if valid_box(b) and b[1] >= cell[3] and b[0] < cell[2] and b[2] > cell[0]:
                    below = min(below, b[1])
            box = _tick(cell, paper, below)
        else:
            box = _ellipse(cell)
        if not valid_box(box):
            return []
        boxes.append(box)
    return boxes


def place(row, q, paper, *, run=None, questions=()):
    if not automatic(row, q):
        return
    boxes = mark_boxes(row, q, paper, run=run, questions=questions)
    row.pop('corner_target', None)
    row.pop('template_mark_fallback', None)
    row.update(mark_box=boxes[0] if boxes else None, position_pending=not boxes, geometry_review=not boxes)
    if boxes:
        row['geometry_note'] = '确认未涂，圈题号' if row.get('is_blank') else '按实际填涂选项定位'
    else:
        row['geometry_note'] = '题号位置不明确，请点选题号' if row.get('is_blank') else '请核对填涂选项或点选批注位置'
