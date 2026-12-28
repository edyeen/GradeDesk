"""印刷答题卡上单词填空的本地佐证，仅用于新批改。"""
import re

import cv2
import numpy as np

from core.ink import _supported
from core.marks import valid_box
from core.ownership import fraction
from core.revisions import to_page
from core.spelling import certainly_wrong, clear_spelling_read, spelling_similarity


def eligible(q, spec, reg):
    """只处理核过号、有明确单词答案、与实物空白卡对齐的独立书写行。"""
    slot, number = q.get('write_box'), q.get('number_bbox')
    error = reg.get('heldout_p95_px', reg.get('residual_px'))
    if (q.get('layout_source') != 'card_print' or not q.get('layout_confirmed')
            or q.get('card_number_source') not in ('printed', 'teacher')
            or not q.get('confirmed') or not valid_box(slot) or not valid_box(number)
            or any(q.get(k) for k in ('card_number_pending', 'needs_context', 'answer_slot',
                                       'native_multi_review', 'auto_layout_note', 'accepted_answers'))
            or not spec or not spec[0] or not all(re.fullmatch('[A-Za-z]{3,}', key) for key in spec[0])
            or not reg.get('alignment_checked') or not reg.get('accepted') or reg.get('ink_warning')
            or reg.get('ink_status') != 'available' or reg.get('paper_frame_warning')
            or not isinstance(error, (int, float)) or not 0 <= error <= 3):
        return False
    return (0 <= slot[0] - number[2] <= .04
            and slot[1] < (number[1] + number[3]) / 2 < slot[3])


def needs_full_line(q, evidence):
    """差分只捡到扁线、小点或框外笔迹时，单独发这些像素无法证明本题空白。"""
    box = evidence.get('ink_bbox')
    slot = q['write_box']
    return valid_box(box) and (box[3] - box[1] < .25*(slot[3] - slot[1])
                               or (bool(evidence.get('ink_recovered')) and not evidence.get('ink_core_fraction')))


def _uncontested(row):
    if (row.get('uncertain') is not False or any(row.get(k) for k in (
            'reviewed', 'teacher_verdict', 'teacher_transcription', 'teacher_position',
            'manual_mark', 'region_stale', 'position_pending',
            'incomplete_review_hold', 'local_transcription_rejected', 'rejected_read',
            'possible_reading', 'ink_review_reason', 'geometry_review', 'geometry_uncertain',
            'inserted_text', 'final_answer_bbox', 'crossed_answer_bbox', 'teacher_marks'))):
        return False
    note = re.sub(r'(?:未见|未发现|没有|无)(?:明显)?(?:划改|改写|补写|擦除)', '',
                  str(row.get('note') or ''))
    return (clear_spelling_read(dict(row, is_blank=False))
            and not re.search(r'疑似|模糊|不清|不确定|不明确|难辨|无法辨|改写|补写|划改|可能|'
                              r'擦除|淡笔|遮挡|[?？]|unclear|faint|illegible|unsure|ambiguous', note, re.I))


def _printed_line(gray):
    """下方须有贯穿书写区的横线，上方不能是密集的印刷文字。"""
    y = round(len(gray) * .6)
    band = gray[y:] < 160
    if ((gray[:y] < 200).mean() > .01 or band.any(axis=0).mean() < .9
            or band.mean(axis=1).max() < .5):
        return None
    return y + int(band.mean(axis=1).argmax())


def _has_stroke(mask, h, w, *, dark=False):
    # 阈值按纸面比例缩放。深色笔尖比浅色连笔更小也要拦截。
    stats = cv2.connectedComponentsWithStats(mask.astype(np.uint8))[2][1:]
    width, height, area = (.0025, .002, .000003) if dark else (.008, .0045, .00001)
    return any(dx >= width*w or dy >= height*h or n >= area*w*h
               for _, _, dx, dy, n in stats)


def confirmed_empty(q, reading, evidence, rect, scan, ref, reg):
    """模型明确留空，且整行、周边和差分候选都只有印刷线附近的偏移或散点。"""
    slot = q['write_box']
    box = evidence.get('ink_bbox')
    if (reading.get('is_blank') is not True or reading.get('transcription') != ''
            or reading.get('literal_chars') != [] or reading.get('answer_bbox') is not None
            or not _uncontested(reading) or not valid_box(rect) or fraction(slot, rect) < .99
            or evidence.get('ink_review_reason') or evidence.get('geometry_review') or evidence.get('ink_recovered')
            or evidence.get('ink_state') not in ('no_ink', 'uncertain', 'ink')
            or (box is not None and (not valid_box(box) or box[3] - box[1] >= .006
                                     or fraction(box, slot) < .95))
            or (box is None and evidence.get('ink_state') == 'ink')
            or scan is None or ref is None or scan.shape != ref.shape):
        return False
    h, w = scan.shape[:2]
    if h < 1200 or w < 900:
        return False
    x, y, u, v = [round(z * (w if i % 2 == 0 else h)) for i, z in enumerate(slot)]
    if v-y < 20 or u-x < .06*w:
        return False
    a, b, c, d = x-round(.05*w), y-round(.008*h), u+round(.05*w), v+round(.008*h)
    radius = round(.0016*h)
    if min(a, b, w-c, h-d) < radius:
        return False
    lines = [_printed_line(image[y:v, x:u].min(axis=2)) for image in (ref, scan)]
    if None in lines or abs(lines[0] - lines[1]) > radius:
        return False
    # 只用空白模板扩展印刷掩码，不对学生的淡笔做开运算或去噪。
    source = scan[b:d, a:c].min(axis=2)
    printed = ref[b-radius:d+radius, a-radius:c+radius].min(axis=2)
    size = 2*radius + 1
    nearby = cv2.erode(printed, np.ones((size, size), np.uint8))[radius:-radius, radius:-radius]
    extra = (nearby.astype(np.int16) - source >= 14) & (source < 243)
    if (extra.mean() >= .02 or _has_stroke(extra, h, w)
            or _has_stroke(extra & (source < 155), h, w, dark=True)):
        return False
    # 对齐后白边可能掩盖缺扫。只在确有判空可能时才计算扫描覆盖。
    return bool(_supported(ref, reg)[b:d, a:c].all())


def clearly_wrong(q, row, spec):
    """仅解决单词栏被拆读成两段的旧通用疑点，不能据此解除其他复核。"""
    text = row.get('transcription') or ''
    if (row.get('verdict') != 'needs_review' or not row.get('spelling_checked')
            or not (row.get('reason') or '').startswith('读到的笔迹片段多于本题要求')
            or not _uncontested(row) or row.get('is_blank') is not False
            or not re.fullmatch(r'[A-Za-z]{2,} [A-Za-z]{2,}', text)
            or row.get('literal_chars') != list(text)
            or row.get('ink_state') != 'ink' or row.get('ink_recovered')
            or row.get('crop_ink_checked') is not True or not .95 <= (row.get('ink_core_fraction') or 0) <= 1):
        return False
    ink, rect = row.get('ink_bbox'), row.get('read_box')
    if not all(valid_box(b) for b in (ink, rect, row.get('source_answer_bbox'))):
        return False
    x, y, u, v = q['write_box']
    model = to_page(row['source_answer_bbox'], rect)
    if (ink[0] < x or ink[1] < y-.003 or ink[2] > u or ink[3] > v+.003
            or fraction(ink, rect) < .99 or not valid_box(model)
            or min(fraction(model, ink), fraction(ink, model)) < .8):
        return False
    keys, sensitive = spec
    if not certainly_wrong(row, keys, sensitive):
        return False
    # 任一段可能是保留的正确答案、词内断开或只差个别字母，均交给教师。
    for part in (*text.split(), text.replace(' ', '')):
        if (spelling_similarity(part, keys) > .4
                or any(key.lower() in part.lower() or part.lower() in key.lower() for key in keys)):
            return False
    return True
