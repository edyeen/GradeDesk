"""Keep detected blank-card geometry. Use section-local numbering only with complete printed evidence."""
from copy import deepcopy

import cv2

from core.geometry import decode
from core.student_card_fill import _number_ink, _other_column
from core.student_card_layout import _number_box
from core.student_card_numbers import (bind_bubbles, bind_sections, number_candidates,
                                       recover_headings, _recover_digits)


def _bind_page(page, rows):
    gray = cv2.cvtColor(decode(page), cv2.COLOR_RGB2GRAY)
    words = recover_headings(gray, page['local_ocr']['rows'])
    for row in rows:
        if row.get('omr_boxes'):
            number = _number_box(gray, row)
            if number:
                row['number_bbox'] = number
    bind_bubbles(gray, rows, words, read_crops=True)
    bind_sections(rows, words)
    # 首个下划线左侧的窄数字常和表格边线被读成一块。借同行确定取字范围，
    # 必须在原图上重新读出数字，不能拿左到右的顺序填号。
    seeds = [q for q in rows if q['type']=='填空题' and q.get('_printed_number') and q.get('number_bbox')]
    missing = []
    for q in rows:
        if q['type']!='填空题' or q.get('_printed_number') or q.get('_number_conflict'):
            continue
        for seed in seeds:
            if _other_column(seed,q) and abs(seed['write_box'][3]-q['write_box'][3]) < .012:
                number = _number_ink(gray, q['write_box'], seed)
                if number:
                    q['number_bbox'] = number
                    missing.append(q)
                    break
    _recover_digits(gray, missing)


def detect_blank(pages, teacher=False):
    from core.card_layout import detect_card_questions
    seeded = detect_card_questions(pages, use_ocr=True, read_teacher_fills=teacher)
    if (teacher or not any(q.get('omr_boxes') for q in seeded)
            or not any(q.get('type') == '填空题' for q in seeded)
            or not all((p.get('local_ocr') or {}).get('rows') for p in pages)):
        return seeded
    rows = []
    for side, page in enumerate(pages, 1):
        group = [deepcopy(q) for q in seeded if q['page'] == side]
        _bind_page(page, group)
        rows.extend(group)
    if (len(rows) != len(seeded) or not all(q.get('group') and q.get('_printed_number') for q in rows)
            or len({q['_printed_number'] for q in rows}) == len(rows)):
        return seeded
    numbered = number_candidates(rows)
    if any(q.get('card_number_pending') for q in numbered):
        return seeded
    return numbered
