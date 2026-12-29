"""Universal third-party answer-sheet layout detection, local OMR binding, and answer parsing."""
import re
import cv2
import numpy as np
from core.omr import detect as detect_omr, rect, sort_bubble_groups


def _overlap_box(a, b):
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    area = min(max(1e-6, (a[2] - a[0]) * (a[3] - a[1])), max(1e-6, (b[2] - b[0]) * (b[3] - b[1])))
    return inter / area


def _notice_and_header_boxes(rgb, ocr=None):
    """Find notice/sample/barcode boxes (e.g. '注意事项', '正确填涂', '条形码') and page header so they are never treated as questions."""
    h, w = rgb.shape[:2]
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY) if rgb.ndim == 3 else rgb
    hdr = header_region(rgb)
    min_y = hdr[3] if hdr else .10
    excluded = []
    if hdr:
        excluded.append([0.0, 0.0, 1.0, hdr[3] + .005])

    # Find medium/large enclosed frames in top 42% that contain notice/sample/barcode cues
    top_h = int(h * .45)
    mask = (gray[:top_h] < 175).astype('uint8') * 255
    closed = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    frames = []
    for c in cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
        x, y, bw, bh = cv2.boundingRect(c)
        if bw > .20 * w and bh > .05 * h and y < .36 * h:
            frames.append([x / w, y / h, (x + bw) / w, (y + bh) / h])

    keywords = ('注意事项', '正确填涂', '错误填涂', '填涂示例', '条形码', '贴条形码', '缺考', '考号', '准考证')
    if ocr:
        for row in ocr:
            txt = re.sub(r'\s+', '', str(row.get('text', '')))
            bx = row.get('box')
            if not bx or bx[1] > .45:
                continue
            if any(k in txt for k in keywords):
                matched_frame = False
                for fr in frames:
                    if fr[0] - .02 <= (bx[0] + bx[2]) / 2 <= fr[2] + .02 and fr[1] - .02 <= (bx[1] + bx[3]) / 2 <= fr[3] + .02:
                        if fr not in excluded:
                            excluded.append(fr)
                        matched_frame = True
                if not matched_frame:
                    excluded.append([max(0.0, bx[0] - .05), max(0.0, bx[1] - .015), min(1.0, bx[2] + .28), min(1.0, bx[3] + .025)])
    return min_y, excluded


def rails(rgb, *, ocr=None):
    """Detect printed bubble grids (contiguous rail grids + spaced boxes/ovals/brackets) and candidate underlines."""
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY) if rgb.ndim == 3 else rgb
    h, w = gray.shape
    mask = (gray < 168).astype('uint8')

    def morph(a, op, n, m):
        return cv2.morphologyEx(a, op, np.ones((m, n), np.uint8))

    horizontal = morph(
        morph(
            morph(cv2.dilate(mask, np.ones((max(3, h // 650), 1), np.uint8)), cv2.MORPH_OPEN, max(5, w // 90), 1),
            cv2.MORPH_CLOSE, max(3, w // 220), 1,
        ),
        cv2.MORPH_OPEN, max(8, w // 60), 1,
    )
    stats = cv2.connectedComponentsWithStats(horizontal)[2][1:].tolist()
    raw_lines = [(int(x), int(y + d // 2), int(b), int(d)) for x, y, b, d, _ in stats if d < h * .011]
    lines = [(x, y, b) for x, y, b, _ in raw_lines]

    detected_groups = detect_omr(rgb, include_spaced=True)
    cells = [c for group in detected_groups for c in group]
    grids = []
    if cells:
        pitch = float(np.median([(b - a) * w for a, _, b, _ in cells])) + w * .001
        height = float(np.median([(b - a) * h for _, a, _, b in cells]))
        for x, y, b, d, _ in stats:
            count = round(b / max(1.0, pitch))
            if not (2 <= count <= 8 and abs(b / max(1.0, pitch) - count) < .32 and .8 * height <= d <= 1.6 * height):
                continue
            if not any(x - 5 <= c[0] * w < x + b and y - 5 <= c[1] * h < y + d for c in cells) and not any(
                i != x and abs(j - y) < d * .35 and abs(u - b) < .12 * b and abs(v - d) < .25 * d for i, j, u, v, _ in stats
            ):
                continue
            if mask[y:y + d, x:x + b].mean() > .84:
                continue
            grids.append([[(x + b * j / count) / w, y / h, (x + b * (j + 1) / count) / w, (y + d) / h] for j in range(count)])

    for x, y, b in sorted(lines, key=lambda t: t[1]):
        if not .033 * w < b < .42 * w:
            continue
        for l, t, r in lines:
            if not (.007 * h < t - y < .024 * h and abs(l - x) < .01 * w and abs(b - r) < .015 * w):
                continue
            margin = int(.005 * w)
            origin = max(0, x - margin)
            col = mask[y:t + 1, origin:x + b + margin].mean(axis=0)
            edges = np.flatnonzero(col > .66)
            if not len(edges):
                continue
            chunks = np.split(edges, np.where(np.diff(edges) > max(2, w * .003))[0] + 1)
            xs = [origin + (int(k[0]) + int(k[-1])) // 2 for k in chunks]
            if not 3 <= len(xs) <= 9:
                continue
            step = (xs[-1] - xs[0]) / (len(xs) - 1)
            if not .010 * w < step < .056 * w or max(abs(np.diff(xs) - step)) > .28 * step:
                continue
            if abs(xs[0] - x) > .012 * w or abs(xs[-1] - x - b) > .012 * w:
                continue
            if any(abs(g[0][1] * h - y) < .006 * h and abs(g[0][0] * w - x) < .01 * w for g in grids):
                continue
            grids.append([[a / w, y / h, c / w, t / h] for a, c in zip(xs, xs[1:])])
            break

    # A printed B or D can have a tall vertical stem. On wide spaced cells it
    # looks like a separator and a tiny false grid can hide the complete row.
    # Only veto subdivisions of a measured cell in a repeated, spaced group.
    spaced = [cell for group in detected_groups if len(group) >= 3
              and all(b[0]-a[2] > .12*(a[2]-a[0]) for a,b in zip(group,group[1:]))
              for cell in group]
    def inside_option(grid):
        box = rect(grid)
        return any(box[2]-box[0] <= 1.18*(c[2]-c[0]) and box[3]-box[1] <= 1.2*(c[3]-c[1])
                   and _overlap_box(box,c) > .88 for c in spaced)
    if spaced:
        grids = [grid for grid in grids if not inside_option(grid)]

    # Merge any spaced/oval/bracket groups from detect_omr that rails() did not cover
    for g in detected_groups:
        gr = rect(g)
        if not any(_overlap_box(gr, rect(existing)) > .35 for existing in grids):
            grids.append(g)

    min_y, excluded = _notice_and_header_boxes(rgb, ocr)
    clean_grids = []
    for g in grids:
        gr = rect(g)
        cx, cy = (gr[0] + gr[2]) / 2, (gr[1] + gr[3]) / 2
        if cy < min_y * .85:
            continue
        if any(ex[0] <= cx <= ex[2] and ex[1] <= cy <= ex[3] for ex in excluded):
            continue
        from core.omr import _is_sample_group
        if _is_sample_group(gray, g):
            continue
        clean_grids.append(g)

    clean_grids = sort_bubble_groups(clean_grids)

    # Filter underlines: exclude outer section borders (lines that form top/bottom of closed frames!)
    frame_edges = _section_frame_horizontal_ys(gray, raw_lines)
    underlines = []
    for x, y, b in lines:
        if not (.075 * w < b < .92 * w and .95 * h > y > max(.04 * h, min_y * h)):
            continue
        if any(abs(y - fy) < .005 * h and abs(x - fx) < .015 * w and abs(b - fb) < .02 * w for fx, fy, fb in frame_edges):
            continue
        box = [x / w, max(0.002, (y - .022 * h) / h), (x + b) / w, min(0.998, (y + .003 * h) / h)]
        cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        if any(ex[0] <= cx <= ex[2] and ex[1] <= cy <= ex[3] for ex in excluded):
            continue
        # Exclude lines overlapping bubble grids
        if any(_overlap_box(box, rect(g)) > .20 for g in clean_grids):
            continue
        underlines.append(box)

    return clean_grids, underlines


def _section_frame_horizontal_ys(gray, raw_lines):
    """Identify horizontal lines that belong to closed rectangular section borders (have vertical side walls at both ends)."""
    h, w = gray.shape
    mask = (gray < 175).astype('uint8')
    vert = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((max(14, h // 45), 1), np.uint8))
    borders = []
    for x, y, b, _ in raw_lines:
        if b < .25 * w:
            continue
        # Check if vertical wall touches near left end x and right end x+b
        pad_x = max(3, int(.005 * w))
        pad_y = max(8, int(.015 * h))
        y0, y1 = max(0, y - pad_y), min(h, y + pad_y)
        left_v = vert[y0:y1, max(0, x - pad_x):min(w, x + pad_x + 2)]
        right_v = vert[y0:y1, max(0, x + b - pad_x - 2):min(w, x + b + pad_x)]
        if left_v.size and right_v.size and left_v.max() > 0 and right_v.max() > 0:
            borders.append((x, y, b))
    return borders


def _extract_leading_number(text):
    m = re.match(r'^\s*[\(（\[]?\s*(\d{1,3})\s*[\.、\)）\]．:：]?(?:\s|$|[A-Za-z\u4e00-\u9fff])', str(text or ''))
    if m:
        val = int(m.group(1))
        if 1 <= val <= 200:
            return val
    return None


def _match_printed_number(target_box, ocr_items, *, above_ok=False):
    if not ocr_items:
        return None, None
    tx0, ty0, tx1, ty1 = target_box
    tcy = (ty0 + ty1) / 2
    best = None
    best_dist = 999.0
    for row in ocr_items:
        num = _extract_leading_number(row.get('text', ''))
        if num is None:
            continue
        bx0, by0, bx1, by1 = row['box']
        bcy = (by0 + by1) / 2
        # Left of target on the same line
        if bx0 < tx0 + .015 and tx0 - bx1 < .09 and abs(bcy - tcy) < max(.018, (ty1 - ty0) * .85):
            dist = abs(tx0 - bx1) + abs(bcy - tcy) * 2.0
            if dist < best_dist:
                best_dist = dist
                best = (num, row['box'])
        # Or immediately above left corner (for multi-line open-ended prompt like "16. What change...")
        elif above_ok and abs(bx0 - tx0) < .08 and 0 <= ty0 - by1 < .045:
            dist = (ty0 - by1) * 1.5 + abs(bx0 - tx0)
            if dist < best_dist:
                best_dist = dist
                best = (num, row['box'])
    return best if best else (None, None)


def _group_non_choice_regions(rgb, underlines, bubble_groups, excluded, ocr):
    """Turn raw underlines + large subjective boxes into clean fill-in-the-blank & open-ended question boxes."""
    h, w = rgb.shape[:2]
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY) if rgb.ndim == 3 else rgb
    # 1. Deduplicate near-identical horizontal lines
    dedup = []
    for ln in sorted(underlines, key=lambda b: (b[1], b[0])):
        if any(abs(ln[1] - ex[1]) < .008 and _overlap_box(ln, ex) > .4 for ex in dedup):
            continue
        dedup.append(ln)

    short_lines = [ln for ln in dedup if (ln[2] - ln[0]) <= .48]
    wide_lines = [ln for ln in dedup if (ln[2] - ln[0]) > .48]

    items = []

    # Sort short fill-in-the-blank lines (column-major within multi-column blocks, e.g. 6-9 left, 10-12 right)
    if short_lines:
        by_y = sorted(short_lines, key=lambda b: (b[1], b[0]))
        bands = [[by_y[0]]]
        for ln in by_y[1:]:
            if ln[1] - bands[-1][-1][3] > .065:
                bands.append([ln])
            else:
                bands[-1].append(ln)
        for band in bands:
            cols = []
            for ln in sorted(band, key=lambda b: b[0]):
                for col in cols:
                    if abs(ln[0] - col[0][0]) < .045 and abs((ln[2] - ln[0]) - (col[0][2] - col[0][0])) < .08:
                        col.append(ln)
                        break
                else:
                    cols.append([ln])
            if len(cols) >= 2 and any(len(c) >= 2 for c in cols):
                ordered_short = [ln for col in sorted(cols, key=lambda c: c[0][0]) for ln in sorted(col, key=lambda b: b[1])]
            else:
                ordered_short = sorted(band, key=lambda b: (round(b[1] * 40), b[0]))
            for ln in ordered_short:
                num, nbox = _match_printed_number(ln, ocr, above_ok=False)
                # Give slightly taller headroom above the underline for student handwriting
                wb = [ln[0], max(0.003, ln[3] - .026), ln[2], min(0.997, ln[3] + .003)]
                items.append(dict(kind='填空题', write_box=wb, number=num, number_bbox=nbox))

    # Merge consecutive wide ruled lines (e.g. Q16 4-line essay/short-answer block) when lines 2..k don't have new question numbers
    if wide_lines:
        wide_sorted = sorted(wide_lines, key=lambda b: b[1])
        clusters = [[wide_sorted[0]]]
        for ln in wide_sorted[1:]:
            prev = clusters[-1][-1]
            num, _ = _match_printed_number(ln, ocr, above_ok=False)
            same_width = abs(ln[0] - prev[0]) < .04 and abs(ln[2] - prev[2]) < .04
            close_y = 0 < ln[1] - prev[1] < .055
            if same_width and close_y and num is None:
                clusters[-1].append(ln)
            else:
                clusters.append([ln])
        for cl in clusters:
            merged = [
                min(x[0] for x in cl),
                max(0.003, cl[0][3] - .028),
                max(x[2] for x in cl),
                min(0.997, cl[-1][3] + .004),
            ]
            num, nbox = _match_printed_number(merged, ocr, above_ok=True)
            kind = '简答题' if len(cl) >= 2 else '填空题'
            items.append(dict(kind=kind, write_box=merged, number=num, number_bbox=nbox))

    # Also detect large empty enclosed subjective answer boxes (common in math/Chinese/high-school cards without inner ruled lines)
    mask = (gray < 175).astype('uint8') * 255
    closed = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    for c in cv2.findContours(closed, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)[0]:
        x, y, bw, bh = cv2.boundingRect(c)
        if not (bw > .36 * w and .065 * h < bh < .55 * h and y > .14 * h):
            continue
        area = cv2.contourArea(c)
        if area < .86 * bw * bh:
            continue
        box = [(x + 4) / w, (y + 4) / h, (x + bw - 4) / w, (y + bh - 4) / h]
        cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        if any(ex[0] <= cx <= ex[2] and ex[1] <= cy <= ex[3] for ex in excluded):
            continue
        # Skip outer section frames that already contain detected bubble groups or short underlines
        contains_existing = any(
            box[0] - .01 <= (eb[0] + eb[2]) / 2 <= box[2] + .01 and box[1] - .01 <= (eb[1] + eb[3]) / 2 <= box[3] + .01
            for eb in ([rect(g) for g in bubble_groups] + [it['write_box'] for it in items])
        )
        if contains_existing:
            continue
        if any(_overlap_box(box, it['write_box']) > .35 for it in items):
            continue
        # Reject printed notice / word-bank / reading-passage boxes (dense printed text inside, unlike blank student writing boxes)
        ix0, iy0 = min(w - 1, x + max(8, int(bw * .04))), min(h - 1, y + max(8, int(bh * .08)))
        ix1, iy1 = max(ix0 + 1, x + bw - max(8, int(bw * .04))), max(iy0 + 1, y + bh - max(8, int(bh * .08)))
        interior = gray[iy0:iy1, ix0:ix1]
        if interior.size and float((interior < 170).mean()) > .032:
            continue
        # Also reject top-of-page notice/barcode frames above the first detected question section when bubbles exist below
        if y < .32 * h and bubble_groups and (y + bh) / h < min(rect(g)[1] for g in bubble_groups):
            continue
        num, nbox = _match_printed_number(box, ocr, above_ok=True)
        items.append(dict(kind='简答题', write_box=box, number=num, number_bbox=nbox))

    return items


def _section_is_multi_choice(target_y, ocr):
    """Check nearest section heading above target_y for '多选' / '不定项'."""
    if not ocr:
        return False
    headings = [r for r in ocr if r['box'][3] <= target_y + .01 and target_y - r['box'][3] < .16]
    if not headings:
        return False
    nearest = max(headings, key=lambda r: r['box'][3])
    txt = str(nearest.get('text', ''))
    return bool(re.search(r'多选|多项选择|不定项', txt))


def detect_card_questions(pages, *, use_ocr=True, read_teacher_fills=False):
    """Pure-local 0-API universal answer-card layout parser.
    Detects choice bubble groups (any style) + fill-in-the-blank lines + subjective boxes across pages.
    """
    from core.geometry import decode
    all_questions = []
    next_auto_num = 1

    for page_no, page in enumerate(pages, 1):
        rgb = page if isinstance(page, np.ndarray) else decode(page)
        ocr = []
        if use_ocr and isinstance(page, dict):
            try:
                from core.auto_layout import ocr_rows
                ocr = ocr_rows(page)
            except Exception:
                ocr = []
        _, excluded = _notice_and_header_boxes(rgb, ocr)
        bubble_groups, underlines = rails(rgb, ocr=ocr)
        subj_items = _group_non_choice_regions(rgb, underlines, bubble_groups, excluded, ocr)

        # Combine into unified vertical sections so numbering stays natural (1..5, 6..12, 13..15, 16)
        raw_entries = []
        for g in bubble_groups:
            wb = rect(g)
            num, nbox = _match_printed_number(wb, ocr, above_ok=False)
            qtype = '涂卡多选' if _section_is_multi_choice(wb[1], ocr) else '涂卡单选'
            raw_entries.append(dict(
                y_band=wb[1], order_hint=len(raw_entries), kind=qtype,
                write_box=wb, omr_boxes=g, number=num, number_bbox=nbox,
            ))
        for it in subj_items:
            raw_entries.append(dict(
                y_band=it['write_box'][1], order_hint=1000 + len(raw_entries), kind=it['kind'],
                write_box=it['write_box'], omr_boxes=None, number=it['number'], number_bbox=it['number_bbox'],
            ))

        # Group into top-to-bottom section bands ( preserving column-major order already computed inside each band! )
        # Sort bands by top y, while keeping sibling order within the same band
        if raw_entries:
            # Assign each entry to a coarse vertical section (bubbles vs underlines vs essay)
            sections = []
            for entry in sorted(raw_entries, key=lambda e: e['y_band']):
                placed = False
                for sec in sections:
                    same_family = (bool(entry['omr_boxes']) == bool(sec[0]['omr_boxes'])) and (entry['kind'] == sec[0]['kind'])
                    min_sy = min(x['y_band'] for x in sec)
                    max_sy = max(x['write_box'][3] for x in sec)
                    if same_family and entry['y_band'] - max_sy < .075:
                        sec.append(entry)
                        placed = True
                        break
                if not placed:
                    sections.append([entry])

            page_entries = []
            for sec in sorted(sections, key=lambda s: min(x['y_band'] for x in s)):
                # Within each section, preserve original detector order (which already handled column-major vs row-major!),
                # or sort by printed numbers if >=70% of items in the section have distinct ascending numbers
                nums = [x['number'] for x in sec if x['number'] is not None]
                if len(nums) >= max(2, int(.7 * len(sec))) and len(set(nums)) == len(nums):
                    sec_sorted = sorted(sec, key=lambda x: (x['number'] is None, x['number'] or 9999, x['order_hint']))
                else:
                    sec_sorted = sorted(sec, key=lambda x: x['order_hint'])
                page_entries.extend(sec_sorted)

            used_labels = set()
            page_qs = []
            for idx_e, entry in enumerate(page_entries):
                num = entry['number']
                # Validate OCR number monotonicity/plausibility so stray OCR digits don't jump wildly
                if num is not None and str(num) not in used_labels and (next_auto_num - 2 <= num <= next_auto_num + 25):
                    label = str(num)
                    next_auto_num = num + 1
                else:
                    while str(next_auto_num) in used_labels:
                        next_auto_num += 1
                    label = str(next_auto_num)
                    next_auto_num += 1
                used_labels.add(label)

                omr_cells = [[round(float(c), 6) for c in cell] for cell in entry['omr_boxes']] if entry['omr_boxes'] else None
                wb = rect(omr_cells) if omr_cells else [round(float(v), 6) for v in entry['write_box']]
                qid = f'P{page_no}:P{page_no}-Q{label}'
                letters = 'ABCDEFGH'[:len(omr_cells)] if omr_cells else ''
                q = dict(
                    id=qid,
                    page=page_no,
                    label=label,
                    type=entry['kind'],
                    prompt=f"第 {label} 题（{'/'.join(letters) if letters else entry['kind']}）",
                    answer='',
                    rubric='',
                    confirmed=False,
                    needs_context=True,
                    context_note='请录入或导入本题参考答案',
                    bbox=wb[:],
                    write_box=wb[:],
                    anchor=[(wb[0] + wb[2]) / 2, (wb[1] + wb[3]) / 2],
                    ink_row_y=(wb[1] + wb[3]) / 2,
                    layout_source='card_print',
                    layout_confirmed=False,
                )
                if omr_cells:
                    q['omr_boxes'] = omr_cells
                    q['option_letters'] = list(letters)
                if entry.get('number_bbox'):
                    q['number_bbox'] = entry['number_bbox']
                page_qs.append(q)

            if read_teacher_fills:
                check_key(rgb, page_qs, external=False)
                for q in page_qs:
                    if q.get('omr_boxes') and q.get('answer'):
                        q['confirmed'] = True
            all_questions.extend(page_qs)

    return all_questions


def grid_bubbles_from_rect(box, rows, cols, options_count, *, orientation='horizontal', rgb=None):
    """Slice a teacher-dragged rectangle into (rows x cols) bubble groups, each with options_count cells.
    Order is column-major when cols >= 2 and rows >= 2 (standard Chinese 5-row block card), else left-to-right.
    """
    x0, y0, x1, y1 = box
    rows = max(1, int(rows))
    cols = max(1, int(cols))
    n_opt = max(2, min(8, int(options_count)))
    groups = []
    col_w = (x1 - x0) / cols
    row_h = (y1 - y0) / rows
    # Reserve small inter-column gap if cols > 1, and inter-row gap if rows > 1
    pad_x = col_w * (.06 if cols > 1 else 0.0)
    pad_y = row_h * (.08 if rows > 1 else 0.0)

    col_major = cols >= 2 and rows >= 2
    coords = [(r, c) for c in range(cols) for r in range(rows)] if col_major else [(r, c) for r in range(rows) for c in range(cols)]
    for r, c in coords:
        gx0 = x0 + c * col_w + (pad_x / 2 if cols > 1 else 0.0)
        gx1 = x0 + (c + 1) * col_w - (pad_x / 2 if cols > 1 else 0.0)
        gy0 = y0 + r * row_h + (pad_y / 2 if rows > 1 else 0.0)
        gy1 = y0 + (r + 1) * row_h - (pad_y / 2 if rows > 1 else 0.0)
        if orientation == 'vertical':
            oh = (gy1 - gy0) / n_opt
            cells = [[round(gx0, 6), round(gy0 + j * oh, 6), round(gx1, 6), round(gy0 + (j + 1) * oh, 6)] for j in range(n_opt)]
        else:
            ow = (gx1 - gx0) / n_opt
            cells = [[round(gx0 + j * ow, 6), round(gy0, 6), round(gx0 + (j + 1) * ow, 6), round(gy1, 6)] for j in range(n_opt)]
        groups.append(cells)
    return groups


def default_card_rubric(q, answer):
    ans = str(answer or '').strip()
    if not ans:
        return ''
    if q.get('omr_boxes'):
        clean = ''.join(sorted({c for c in ans.upper() if c in 'ABCDEFGH'}))
        if len(clean) > 1 or '多选' in str(q.get('type', '')):
            return f'多选，全对选 {clean} 得满分，漏选无错选得半分，错选不得分。'
        return f'单选，选 {clean} 得分。'
    qtype = str(q.get('type', ''))
    if any(k in qtype for k in ('问答', '简答', '主观', '作文', '开放', '表达')) or '言之有理' in ans or len(ans) > 22:
        return f'按语义和评分要求给分；参考答案/要求：{ans}'
    return f'与标准答案「{ans}」一致得分（注意拼写与词形准确）。'


def require_card_numbers(questions):
    """核号是整卡前置条件，不能因该题已有答案而跳过。"""
    if any(q.get('card_number_pending') or q.get('card_number_source') == 'pending' for q in questions or ()):
        raise ValueError('答题卡还有题号待核对，请先到第 2 步核对题号，再匹配答案。')


def numbered_stack(questions):
    return any('card_number_source' in q or 'card_number_pending' in q or q.get('student_card_template')
               for q in questions)


def _answer_label(q):
    label = str(q.get('label', '')).strip()
    match = re.fullmatch(r'(?:第\s*)?(\d{1,4})(?:\s*题)?', label)
    return str(int(match[1])) if match else label


def _paste_groups(raw, questions):
    """同一小题号出现在多组时，先按题组分开校验，整段通过才写入。"""
    from copy import deepcopy
    staged = deepcopy(questions)
    groups = {}
    for q in staged:
        groups.setdefault((q.get('group') or '').strip(),[]).append(q)
    parts = {}
    for line in raw.splitlines():
        if not line.strip():
            continue
        split = re.split(r'[：:]',line,maxsplit=1)
        name = split[0].strip()
        if not name or name not in groups or len(split)!=2 or not split[1].strip():
            raise ValueError('不同题组有相同题号。每行请先写题组名，例如「二·任务一：1-4 ABAB」。')
        parts.setdefault(name,[]).append(split[1].strip())
    applied = 0
    for name,lines in parts.items():
        count = parse_pasted_answers('\n'.join(lines),groups[name],_scoped=True)
        if not count:
            raise ValueError(f'请核对「{name}」的小题号和答案。本次未写入。')
        applied += count
    for original,updated in zip(questions,staged):
        if updated != original:
            original.clear()
            original.update(updated)
    return applied


def parse_pasted_answers(text, questions, *, _scoped=False):
    """Parse flexible teacher-pasted answer keys into question list:
    Supports '1-5 ECABD', '1~5: E C A B D', '1.E 2.C', '6. town', '13-15 BAB', or plain line/space tokens.
    Returns count of updated questions.
    """
    require_card_numbers(questions)
    raw = str(text or '').strip()
    if not raw or not questions:
        return 0

    stack = numbered_stack(questions)
    by_label = {}
    group_by_label = {}
    for q in questions:
        label = _answer_label(q)
        group = q.get('group') or ''
        if stack and not _scoped and group_by_label.setdefault(label,group) != group:
            return _paste_groups(raw,questions)
        by_label[label] = q if label and label not in by_label else None
    updates = {}

    def put(label, value):
        # 即使不存在对应题框，也要记住这是带号答案，禁止按位置再解释一次。
        updates[label] = value if label not in updates else None

    # 1. Expand range blocks like "1-5: ECABD" or "1~5 E C A B D" or "13-15：BAB"
    range_pat = re.compile(r'(?<!\d)(\d{1,4})\s*[-~～—–至到]\s*(\d{1,4})\s*[:：.．、\s]\s*([A-Ha-h][A-Ha-h\s,，、]*)(?![A-Za-z])')
    consumed_spans = []
    for m in range_pat.finditer(raw):
        start_n, end_n, letters_blob = int(m.group(1)), int(m.group(2)), m.group(3).strip()
        count = end_n - start_n + 1
        tokens = [t.upper() for t in re.split(r'[\s,，、]+', letters_blob) if t]
        if len(tokens) == 1 and len(tokens[0]) == count:
            tokens = list(tokens[0])
        if len(tokens) != count:
            return 0
        for offset, token in enumerate(tokens):
            put(str(start_n + offset), token)
        consumed_spans.append(m.span())

    # Remove consumed range blocks
    rem_chars = list(raw)
    for s, e in consumed_spans:
        for idx in range(s, e):
            rem_chars[idx] = ' '
    remaining = ''.join(rem_chars)

    # 2. Match explicit numbered items: "1. E", "6、town", "(16) 言之有理即可"
    # Process line-by-line or inline numbered pairs
    for line in remaining.splitlines():
        line_s = line.strip()
        if not line_s:
            continue
        # Check if line has multiple inline items like "1.A  2.B  3.C" or "6.town  7.parks"
        inline = list(re.finditer(r'(?<![^\s,，；;])(?:第\s*|[(（\[])?(\d{1,4})'
                                  r'(?:[)）\]题]\s*[.、:：．]?|\s*[.、:：．])\s*', line_s))
        if not inline:
            # Also allow "1 A 2 B 3 C" when letter follows number
            inline = list(re.finditer(r'(?<!\S)(\d{1,4})\s+(?=[^\d\s])', line_s))
        if _scoped and (not inline or inline[0].start() != 0):
            return 0
        if inline:
            for idx, m in enumerate(inline):
                lbl = str(int(m.group(1)))
                val_start = m.end()
                val_end = inline[idx + 1].start() if idx + 1 < len(inline) else len(line_s)
                val = line_s[val_start:val_end].strip().rstrip(';,，；')
                put(lbl, val)

    # 3. Fallback: if user pasted pure unnumbered lines or pure letter sequence (e.g. "ECABDBAB" or 16 lines)
    if _scoped and (not updates or any(not by_label.get(k) or not v for k,v in updates.items())):
        return 0
    if not updates:
        if re.search(r'(?<!\d)\d+\s*[-~～—–至到]\s*\d+', remaining):
            return 0
        if any(q is None for q in by_label.values()):
            return 0
        if stack and any(_answer_label(q) != str(i) for i, q in enumerate(questions, 1)):
            return 0
        pure_letters = re.sub(r'[\s,，、]+', '', raw).upper()
        omr_qs = [q for q in questions if q.get('omr_boxes')]
        if pure_letters and all(c in 'ABCDEFGH' for c in pure_letters):
            targets = questions if len(pure_letters) == len(questions) else omr_qs
            if len(pure_letters) != len(targets) or (stack and any(
                    _answer_label(q) != str(i) for i, q in enumerate(targets, 1))):
                return 0
            for q, ch in zip(targets, pure_letters):
                put(_answer_label(q), ch)
        else:
            lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
            if len(lines) == len(questions):
                for q, ln in zip(questions, lines):
                    put(_answer_label(q), ln)

    expected = sum(not by_label[k].get('confirmed') for k in updates) if _scoped else None
    applied = 0
    for lbl, val in updates.items():
        q = by_label.get(lbl)
        if not q or not val or q.get('confirmed'):
            continue
        if q.get('omr_boxes'):
            letters = 'ABCDEFGH'[:len(q['omr_boxes'])]
            clean = re.sub(r'[\s,，、]+', '', val.upper())
            multi = '多选' in str(q.get('type', '')) or '多项选择' in str(q.get('type', ''))
            if (not clean or len(clean) != len(set(clean)) or any(c not in letters for c in clean)
                    or (stack and len(clean) > 1 and not multi)):
                continue
            val = ''.join(sorted(clean))
            q['type'] = '涂卡多选' if len(clean) > 1 or multi else '涂卡单选'
        q['answer'] = val
        q['rubric'] = default_card_rubric(q, val)
        if not q.get('context_status_error'):
            q['needs_context'] = False
            q.pop('context_note', None)
            q['confirmed'] = True
        applied += 1
    return applied if not _scoped or applied == expected else 0


def locate(rgb, questions):
    groups, lines = rails(rgb)
    slots = [
        q for q in questions
        if ('涂' in q.get('type', '') or (q.get('omr_boxes') is not None))
        or (str(q.get('answer', '')).strip().upper() in tuple('ABCDEFGH') and '选' in str(q.get('type', '')))
    ]
    # Also include questions explicitly typed with '涂' even if multi-choice!
    slots = [q for q in questions if '涂' in str(q.get('type', ''))] or slots

    bound_groups = set()
    # Strategy 1: If detected bubble groups count == choice slots count, 1-to-1 order binding is exact!
    if groups and len(groups) == len(slots):
        for q, g in zip(slots, groups):
            q.update(omr_boxes=g)
            assign(q, rect(g))
            bound_groups.add(id(g))
    else:
        # Strategy 2: Match by row first, then left-to-right; fallback to nearest unclaimed bubble group
        for q in slots:
            b = q.get('write_box') or q.get('bbox')
            if not b:
                continue
            row = [g for g in groups if id(g) not in bound_groups and abs(rect(g)[1] - b[1]) < .06]
            peers = [u for u in slots if abs((u.get('write_box') or u.get('bbox') or [0, -1])[1] - b[1]) < .04]
            if len(row) == len(peers) and q in peers:
                g = sorted(row, key=lambda t: t[0][0])[peers.index(q)]
                q.update(omr_boxes=g)
                assign(q, rect(g))
                bound_groups.add(id(g))
            elif row:
                g = min(row, key=lambda t: abs((rect(t)[0] + rect(t)[2]) / 2 - (b[0] + b[2]) / 2))
                q.update(omr_boxes=g)
                assign(q, rect(g))
                bound_groups.add(id(g))

    used = []
    for q in questions:
        b = q.get('write_box') or q.get('bbox')
        if not b or q in slots or q.get('omr_boxes'):
            continue
        x, y, u, v = b
        nearby = [
            t for t in lines
            if t not in used and abs(t[0] - x) < .055 and abs(t[2] - u) < .07
            and y - .035 < t[1] < v + .04
        ]
        if not nearby:
            continue
        if v - y > .06 and len(nearby) > 1:
            answer = rect(nearby)
            used.extend(nearby)
        else:
            answer = min(nearby, key=lambda t: abs(t[1] - y) + abs(t[0] - x))
            used.append(answer)
        assign(q, answer)
    return sum(q.get('layout_source') == 'card_print' for q in questions)


def assign(q, box):
    x, y, u, v = box
    q.update(
        write_box=box, anchor=[(x + u) / 2, (y + v) / 2], ink_row_y=(y + v) / 2,
        layout_source='card_print', layout_confirmed=False,
    )
    for key in ('choice_slot_box', 'slot_box', 'auto_layout_note', 'read_region'):
        q.pop(key, None)


def merge_answers(previous, incoming):
    require_card_numbers(previous)
    require_card_numbers(incoming)

    def key(q):
        return q['page'], _answer_label(q)

    def keep_review(q, inc):
        # 模板复用、更换答案来源或局部配对都不能代替逐题核对。
        issue = inc.get('context_status_error') or q.get('context_status_error')
        if issue:
            q.update(context_status_error=issue, needs_context=True, context_note=issue)
        q['confirmed'] = False

    updates = {key(q): q for q in incoming}
    original = {key(q): q for q in previous}
    if (len(original) != len(previous) or len(updates) != len(incoming)
            or any(not label for _, label in original.keys() | updates.keys())):
        raise ValueError('答题卡或参考答案有空题号或重号，请先到第 2 步核对题号。')
    if any(q.get('group') and q['group'] != updates[k].get('group')
           for k, q in original.items() if k in updates):
        raise ValueError('参考答案的大题与答题卡不一致，请核对题号。')
    if original.keys() != updates.keys():
        # Partial match fallback when previous came from local card detection: update any matching labels without throwing away local omr_boxes!
        if not (original.keys() & updates.keys()) or not any(
                q.get('layout_source') == 'card_print' and not q.get('layout_confirmed') for q in previous):
            raise ValueError('题号或页数与已确认模板不一致，未覆盖原题框。请核对参考答案。')
        for q in previous:
            inc = updates.get(key(q))
            if not inc or q.get('confirmed'):
                continue
            for field in ('answer', 'rubric', 'needs_context', 'context_note', 'accepted_answers', 'prompt'):
                if field in inc and inc[field] != '':
                    q[field] = inc[field]
            if q.get('omr_boxes') and q.get('answer'):
                q['rubric'] = default_card_rubric(q, q['answer'])
                q['needs_context'] = False
            keep_review(q, inc)
        return previous
    for q in previous:
        if q.get('confirmed'):
            continue
        for field in ('answer', 'rubric', 'needs_context', 'context_note', 'accepted_answers'):
            if field in updates[key(q)]:
                q[field] = updates[key(q)][field]
        keep_review(q, updates[key(q)])
    return previous


def header_region(rgb):
    h, w = rgb.shape[:2]
    if min(h, w) < 500:
        return None
    gray = cv2.cvtColor(rgb[:int(h * .22)], cv2.COLOR_RGB2GRAY) if rgb.ndim == 3 else rgb[:int(h * .22)]
    mask = cv2.morphologyEx((gray < 155).astype('uint8'), cv2.MORPH_OPEN, np.ones((1, max(4, int(.07 * w))), np.uint8))
    lines = [(x, y) for x, y, b, d, n in cv2.connectedComponentsWithStats(mask)[2][1:] if .075 * w < b < .37 * w and d < h * .008]
    for x, y in sorted(lines, key=lambda t: t[1]):
        if sum(abs(k - y) < .012 * h for j, k in lines) >= 3:
            return [0, max(0, float(y / h) - .055), 1, min(1, float(y / h) + .018)]
    return None


def check_key(rgb, questions, external=False, *, matched_ids=()):
    """Teacher fills are independent evidence. Never infer keys from student sheets."""
    from core.omr import read
    require_card_numbers(questions)
    stack = numbered_stack(questions)
    # 学生整叠卡的框只供定位。外部示范卡也须先按印刷题号唯一匹配，再用涂黑结果交叉核对。
    if stack and not (external and matched_ids):
        return []
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY) if rgb.ndim == 3 else rgb
    groups = rails(rgb)[0] if external else []
    recovered = None
    conflicts = []
    for q in questions:
        boxes = q.get('omr_boxes')
        if not boxes or q.get('confirmed') or (stack and q.get('id') not in matched_ids):
            continue
        if external:
            matches = [
                g for g in groups
                if len(g) == len(boxes) and max(abs(a - b) for a, b in zip(rect(g), rect(boxes))) < .035
            ]
            if stack and not matches and len(boxes)>=3:
                # 已按印刷题号匹配的示范卡，重涂可能吞掉首格或尾格。
                # 原图要有其余格，且复测必须唯一检出与空白卡逐格重合的整排。
                partial = [g for g in groups if len(g)==len(boxes)-1 and any(
                    all(_overlap_box(a,b)>.65 for a,b in zip(g,part)) for part in (boxes[1:],boxes[:-1]))]
                if len(partial)==1:
                    if recovered is None:
                        from core.student_card_layout import _layout
                        recovered = [item['omr_boxes'] for item in _layout(gray)]
                    matches = [g for g in recovered if len(g)==len(boxes) and
                               all(_overlap_box(a,b)>.65 for a,b in zip(g,boxes))]
            if len(matches) != 1:
                continue
            boxes = matches[0]
        multi = '多选' in str(q.get('type', ''))
        letter, levels, _ = read(gray, boxes, multi=multi)
        if not letter:
            continue
        old = str(q.get('answer', '')).strip().upper()
        if old and old != letter:
            conflicts.append(str(q['label']))
            q.update(confirmed=False, review_note=f'教师涂卡读为 {letter}，原答案 {old}，请确认。')
        q.update(answer=letter, rubric=default_card_rubric(q, letter), teacher_fill_levels=levels)
        if not q.get('context_status_error'):
            q['needs_context'] = False
            q.pop('context_note', None)
    return conflicts
