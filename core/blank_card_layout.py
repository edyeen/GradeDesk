"""Keep blank-card geometry and verify repeated printed numbers within each section."""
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
    cleaned = None
    for row in rows:
        if row.get('omr_boxes'):
            # 整页 OCR 有时连读题号和选项（如「3 ABC」），不能把这个宽框
            # 当本题或右边邻题的独立数字再送去识别。
            # bind_bubbles 会重新绑定同一行的独立数字。
            row.pop('number_bbox',None)
            number = _number_box(gray, row)
            if not number:
                # 空白扫描的窄数字旁可能有孤立噪点。仅辅助定位，仍读原图核号。
                if cleaned is None:
                    cleaned = cv2.medianBlur(gray,3)
                number = _number_box(cleaned,row)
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
    if not teacher:
        for side, page in enumerate(pages, 1):
            page['blank_card_template'] = True
            missing = [q for q in seeded if q['page'] == side and q.get('omr_boxes') and not q.get('number_bbox')]
            if missing:
                gray = cv2.cvtColor(decode(page), cv2.COLOR_RGB2GRAY)
                for row in missing:
                    number = _number_box(gray, row)
                    if number:
                        row['number_bbox'] = number
    if (teacher or not any(q.get('omr_boxes') for q in seeded)
            or not any(q.get('type') == '填空题' for q in seeded)
            or not all((p.get('local_ocr') or {}).get('rows') for p in pages)):
        return seeded
    rows = []
    for side, page in enumerate(pages, 1):
        group = [deepcopy(q) for q in seeded if q['page'] == side]
        _bind_page(page, group)
        if (page['local_ocr'].get('sha256') and any(q.get('group') for q in group)
                and any(not q.get('_printed_number') for q in group)):
            from core.auto_layout import prepare_cached_number_reader
            if prepare_cached_number_reader():
                group = [deepcopy(q) for q in seeded if q['page'] == side]
                _bind_page(page, group)
        rows.extend(group)
    if len(rows) != len(seeded):
        return seeded
    groups = {}
    for q in rows:
        if q.get('group') and q.get('_printed_number'):
            groups.setdefault(q['_printed_number'],set()).add(q['group'])
    repeated = sum(len(g)>1 for g in groups.values())
    complete = all(q.get('group') and q.get('_printed_number') for q in rows)
    # 两个以上数字确实在不同大题重新出现时，某一个漏号不能让整页
    # 退回按检测顺序生成的连续号，尤其不能拿连续号去配示范答案。
    if not repeated or (not complete and repeated < 2):
        return seeded
    numbered = number_candidates(rows)
    if repeated < 2 and any(q.get('card_number_pending') for q in numbered):
        return seeded
    for q in numbered:
        if not q.get('group'):
            q.update(card_number_pending=True,card_number_note='请核对印刷大题和题号')
    return numbered
