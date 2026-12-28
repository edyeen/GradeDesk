"""只在原模板内补一处有印刷实证的 A/B 缺口。保留教师编辑和已有答案。"""
from collections import Counter
from copy import deepcopy
from uuid import uuid4

import cv2

from core.card_layout import _overlap_box
from core.card_paper import _key
from core.geometry import decode, encode
from core.marks import valid_box
from core.omr import rect
from core.student_card_grid import clear_fills, middle_pair_boxes
from core.student_card_layout import _number_box, _samples
from core.student_card_numbers import bind_bubbles


def _printed(q):
    return (q.get('card_number_source') == 'printed' and q.get('layout_source') == 'card_print'
            and not q.get('card_layout_edited') and not q.get('layout_confirmed')
            and len(q.get('omr_boxes') or []) == 2 and valid_box(q.get('write_box'))
            and q.get('option_letters') == ['A','B'] and q.get('type') in ('涂卡单选','涂卡多选'))


def gaps(rows):
    counts = Counter(map(_key,rows))
    for left,right in zip(rows,rows[1:]):
        if (not right.get('card_number_pending') or '跳号' not in str(right.get('card_number_note'))
                or left.get('card_number_pending') or not _printed(left) or not _printed(right)
                or left.get('page') != right.get('page') or left['type'] != right['type']
                or left.get('group') != right.get('group')):
            continue
        a,b = _key(left),_key(right)
        if (not a or not b or not a[1].isdigit() or not b[1].isdigit()
                or max(len(a[1]),len(b[1]))>3 or int(b[1])-int(a[1]) != 2
                or counts[a] != 1 or counts[b] != 1):
            continue
        label = str(int(a[1])+1)
        if any(k and k[1]==label and (not a[0] or not k[0] or k[0]==a[0]) for k in counts):
            continue
        _,y,r,v = left['write_box']
        if right['write_box'][0] > r and abs(right['write_box'][1]-y) <= v-y:
            yield left,right,label


def clean_added_pairs(templates, rows, added):
    """只改合成底图上新增题的涂痕，不碰学生原图或重新生成其他区域。"""
    result = list(templates)
    for side,page in enumerate(templates,1):
        targets = [q for q in added if q['page']==side and len(q.get('omr_boxes') or [])==2]
        if not targets or not page.get('student_card_template'):
            continue
        protected = [{k:q[k] for k in ('write_box','number_bbox') if valid_box(q.get(k))}
                     for q in rows if q['page']==side and q not in targets]
        rgb = decode(page)
        clear_fills(rgb, cv2.cvtColor(rgb,cv2.COLOR_RGB2GRAY), targets+protected)
        dest = dict(page)
        for field in ('image_ref','local_ocr','image_mime'):
            dest.pop(field,None)
        dest.update(image=encode(rgb)['image'], image_mime='image/png')
        result[side-1] = dest
    return result


def repair(templates, previous):
    from core.auto_layout import ocr_rows
    from core.engine import validate_questions

    rows = deepcopy(previous)
    insert = {}
    cache = {}
    for left,right,label in gaps(rows):
        side = left['page']
        if side not in cache:
            _,gray = next(_samples([templates[side-1]]))
            cache[side] = gray,ocr_rows(encode(gray))
        gray,words = cache[side]
        cells = middle_pair_boxes(gray,left['write_box'],right['write_box'])
        if not cells:
            continue
        box = list(rect(cells))
        if any(q.get('page')==side and valid_box(q.get('write_box'))
               and _overlap_box(box,q['write_box'])>.1 for q in rows):
            continue
        cy = (box[1]+box[3])/2
        q = dict(id='card-'+uuid4().hex, page=side, group=left.get('group',''), label=label,
                 type=left['type'], option_letters=['A','B'], omr_boxes=cells, write_box=box, bbox=box[:],
                 anchor=[cells[0][2],cy], ink_row_y=cy, prompt=f'第 {label} 题（A/B）',
                 answer='',rubric='',needs_context=True,confirmed=False,layout_confirmed=False,
                 layout_source='card_print',card_number_source='printed')
        q['number_bbox'] = _number_box(gray,q)
        found = [q]
        bind_bubbles(gray,found,words,read_crops=True)
        if not found or q.get('_number_conflict') or q.pop('_printed_number',None) != int(label):
            continue
        insert[right['id']] = q
        right.pop('card_number_pending',None)
        right.pop('card_number_note',None)
    if not insert:
        raise ValueError('没有同时核实印刷题号和选项框。原题框和答案已保留，请到第 2 步核对。')
    ordered = []
    for q in rows:
        if q['id'] in insert:
            ordered.append(insert[q['id']])
        ordered.append(q)
    validate_questions({'questions':deepcopy(ordered)},len(templates))
    return clean_added_pairs(templates,ordered,insert.values()),ordered
