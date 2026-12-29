"""整面独立读图后的本地比对。按空间关联原题，未命中原位置绝不搬运答案。"""
from collections import Counter
from copy import deepcopy
from uuid import uuid4

import cv2

from core.card_ai_layout import _box, _conflict, _iou, _number_visible, _row
from core.card_layout import _overlap_box
from core.card_paper import _key
from core.geometry import decode
from core.layout import apply_manual_box
from core.omr import rect


def _read(side, item, gray):
    if not isinstance(item, list) or len(item) != 5:
        return None
    group, label, area, number, choices = item
    if not isinstance(choices, list):
        return None
    row = _row(side, [0, group, label, len(choices), area, number], ungrouped=True)
    if not row or not _number_visible(gray, row['number_bbox']):
        return None
    box = row['write_box']
    if not choices:
        h, w = gray.shape
        x, y, r, b = [round(k*v) for k,v in zip((w,h,w,h), box)]
        patch = gray[y:b+round(.005*h), x:r]
        if not patch.size or (patch < 190).any(axis=0).mean() < .35:
            return None
        return row
    cells = []
    for letter, pair in zip('ABCDEFGH', choices):
        if not isinstance(pair, list) or len(pair) != 2 or pair[0] != letter:
            return None
        cell = _box(pair[1])
        if (not cell or cell[1] < .14 or not _number_visible(gray, cell)
                or any(_overlap_box(cell, other) > .12 for other in cells)):
            return None
        cells.append(cell)
    # 只接受按印刷顺序排列、相互独立的单排或单列格。不能用整题宽度均分补格。
    def ordered(axis):
        cross = 1-axis
        return (max(c[cross] for c in cells) < min(c[cross+2] for c in cells)
                and all(a[axis] < b[axis] for a,b in zip(cells, cells[1:])))
    bounds = rect(cells)
    if (_iou(bounds,box) < .7 or not (ordered(0) or ordered(1))
            or _overlap_box(bounds, row['number_bbox']) > .2):
        return None
    row.update(write_box=bounds, omr_boxes=cells)
    return row


def _protection(src, row):
    if src.get('confirmed') or src.get('layout_confirmed'):
        return '已确认'
    if (src.get('layout_source') != 'card_print' or src.get('card_number_source') == 'teacher'
            or any(src.get(k) for k in ('card_layout_edited', 'teacher_override_note', 'read_region',
                                        'teacher_fill_levels', 'region_version',
                                        'context_status_error', 'accepted_answers'))):
        return '保留教师修改或待核内容'
    if bool(src.get('omr_boxes')) != bool(row['options']):
        return '题型不同，需手工核对'
    if src.get('answer') or src.get('rubric'):
        if (_key(src) != _key(row) or src.get('card_number_pending') or src.get('card_number_source') == 'pending'
                or len(src.get('omr_boxes') or []) != row['options']
                or _iou(src.get('write_box'), row['write_box']) < .5):
            return '已有答案，题号、选项或位置不符'
    if (_key(src) == _key(row) and not src.get('card_number_pending')
            and src.get('card_number_source') != 'pending'
            and src.get('write_box') == row['write_box'] and src.get('number_bbox') == row['number_bbox']
            and src.get('omr_boxes') == row.get('omr_boxes')):
        return '与原框一致'
    return ''


def _candidate(src, row):
    cells = row.get('omr_boxes')
    q = deepcopy(src) if src else dict(id='card-'+uuid4().hex, page=row['page'],
        answer='', rubric='', needs_context=True, confirmed=False)
    if not src or bool(src.get('omr_boxes')) != bool(cells):
        q['type'] = '涂卡单选' if cells else '填空题'
    apply_manual_box(q, 'write_box', row['write_box'])
    q.update(bbox=q['write_box'], layout_confirmed=False, layout_source='card_print',
             number_bbox=row['number_bbox'], group=row['group'], label=row['label'],
             card_number_source='teacher', card_layout_edited=True)
    for name in ('card_number_pending', 'card_number_note', 'geometry_note', 'omr_boxes', 'option_letters'):
        q.pop(name, None)
    if cells:
        q.update(omr_boxes=cells, option_letters=list('ABCDEFGH'[:len(cells)]))
    if (not src or not src.get('prompt') or src['prompt'].startswith('题号待核对（')
            or (_key(src) != _key(row) or len(src.get('omr_boxes') or []) != row['options'])
            and src['prompt'].startswith(f'第 {src.get("label")} 题（')):
        title = '/'.join(q.get('option_letters') or []) or q['type']
        q['prompt'] = f'第 {q["label"]} 题（{title}）'
    return q


def compare(questions, images, found):
    """返回 (候选题, 只读原因) 列表与无效行数。重复命中或跨题时不作猜测。"""
    gray = {i:cv2.cvtColor(decode(im), cv2.COLOR_RGB2GRAY) for i,im in enumerate(images,1)}
    rows = [row for side,item in found if side in gray and (row := _read(side,item,gray[side]))]
    keys = Counter(_key(row) for row in rows)
    rows = [r for r in rows if keys[_key(r)] == 1 and not any(
        o is not r and o['page'] == r['page'] and (_conflict(r['write_box'],r['page'],o)
            or _iou(r['number_bbox'],o['number_bbox']) > .25) for o in rows)]
    pairs = []
    local_keys = Counter(_key(q) for q in questions)
    for row in rows:
        matches = [q for q in questions if q.get('page') == row['page'] and (
            _conflict(row['write_box'],row['page'],q) or _iou(row['number_bbox'],q.get('number_bbox')) >= .18)]
        if len(matches) <= 1:
            pairs.append((row, matches[0] if matches else None))
    hits = Counter(src['id'] for _,src in pairs if src)
    changes = []
    for row,src in pairs:
        if src and hits[src['id']] != 1:
            continue
        # 原框完全跑偏时，允许教师对照替换同面同组的唯一空题。已有答案一律锁定。
        if not src and local_keys[_key(row)] == 1:
            peer = next(q for q in questions if _key(q) == _key(row))
            if peer.get('page') == row['page'] and not hits[peer['id']]:
                src = peer
        reason = _protection(src,row) if src else ''
        if not src and any(_key(q) == _key(row) and q['id'] not in hits for q in questions):
            reason = '同号原题位置不符，需手工核对'
        changes.append((_candidate(src,row), reason))
    return changes, len(found)-len(changes)
