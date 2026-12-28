"""Local optical mark recognition (OMR) with blank-card block diff and multi-style bubble support."""
import cv2
import numpy as np
from core.marks import valid_box

GUIDE = (
    '答题卡：忽略注意事项、填涂示例、条码和页码。每组选项一个独立题，type写涂卡单选或涂卡多选，'
    'bbox覆盖整组，按实际印刷顺序记录选项。横线分栏按题号，多行简答合为一道题。没有足够材料时不要猜答案。'
)


def _dedupe_cells(boxes):
    keep = []
    for x, y, b, d in sorted(boxes, key=lambda a: -a[2] * a[3]):
        if any(abs(x + b / 2 - i - u / 2) < .45 * max(b, u) and abs(y + d / 2 - j - v / 2) < .45 * max(d, v)
               for i, j, u, v in keep):
            continue
        keep.append((x, y, b, d))
    return keep


def _is_sample_group(gray, group, all_groups=()):
    """Filter out pre-printed '正确填涂 [■] / 错误填涂 [×][√][●]' sample strips in notice boxes."""
    h, w = gray.shape
    x, y, u, v = rect(group)
    if y > .36:
        return False
    # Real question blocks stacked vertically (2+ rows at the same X and option count) are NEVER a one-line sample strip
    vertical_peers = sum(
        1 for other in all_groups
        if other is not group and len(other) == len(group)
        and abs(rect(other)[0] - x) < .015 and abs(rect(other)[2] - u) < .015
    )
    if vertical_peers >= 1:
        return False
    # In '错误填涂 [×] [√] [●]', len(group)==3 right next to a solid black '正确填涂 [■]' on the same y band
    band_y0, band_y1 = max(0, round(h * (y - .008))), min(h, round(h * (v + .008)))
    left_band = gray[band_y0:band_y1, max(0, round(w * (x - .28))):max(1, round(w * x))]
    if left_band.size > 0 and 2 <= len(group) <= 4 and x < .58:
        bh = max(4, round((v - y) * h))
        bw = max(5, round((group[0][2] - group[0][0]) * w))
        cnts = cv2.findContours((left_band < 150).astype('uint8'), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]
        for c in cnts:
            cx, cy, cb, cd = cv2.boundingRect(c)
            if .60 * bw <= cb <= 1.6 * bw and .55 * bh <= cd <= 1.35 * bh:
                # Shrink past outer border so an unfilled [A]/[B] box is never confused with solid-black [■]
                ix, iy = max(1, round(cb * .22)), max(1, round(cd * .22))
                inner = left_band[cy + iy:cy + cd - iy, cx + ix:cx + cb - ix]
                if inner.size and float((inner < 135).mean()) > .62:
                    return True
    return False


def detect(rgb, *, include_spaced=True):
    """Detect horizontal or vertical option bubble groups (contiguous cells, spaced boxes/ovals, or [A] brackets)."""
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY) if rgb.ndim == 3 else rgb
    h, w = gray.shape
    s = min(w, h)
    boxes = []
    # Pass 1: closed rectangular / oval / rounded option cells (adaptive + fixed threshold)
    adapt = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV,
                                  max(15, (int(s * .025) | 1)), 18)
    binary = ((gray < 172).astype('uint8') * 255) | adapt
    for c in cv2.findContours(binary, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)[0]:
        x, y, b, d = cv2.boundingRect(c)
        if not (.0095 * s <= b <= .056 * s and .008 * s <= d <= .044 * s and .68 <= b / d <= 2.35):
            continue
        area = cv2.contourArea(c)
        # Accept both rectangular cells (>=0.74) and oval/pill cells (>=0.66 with high hull solidity)
        hull = cv2.convexHull(c)
        hull_area = max(1.0, cv2.contourArea(hull))
        rect_fill = area / max(1.0, (b - 1) * (d - 1))
        if rect_fill < .66 or (rect_fill < .76 and area / hull_area < .90):
            continue
        boxes.append((x, y, b, d))

    keep = _dedupe_cells(boxes)
    max_gap = 2.85 if include_spaced else 1.85
    groups = _cluster_option_groups(keep, w, h, max_gap=max_gap)

    # Pass 2: spaced square-bracket options like [A] [B] [C] [D] (where top/bottom are open)
    if include_spaced:
        kw = max(3, round(w * .007))
        bridged = cv2.morphologyEx((gray < 168).astype('uint8') * 255, cv2.MORPH_CLOSE, np.ones((1, kw), np.uint8))
        b_boxes = []
        for c in cv2.findContours(bridged, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
            x, y, b, d = cv2.boundingRect(c)
            if not (.011 * s <= b <= .044 * s and .0085 * s <= d <= .030 * s and .90 <= b / d <= 2.2):
                continue
            # Require continuous vertical bracket walls on BOTH left and right edges so spaced Chinese chars (e.g. 条 形 码) are rejected
            patch = gray[y:y + d, x:x + b] < 175
            if patch.size == 0:
                continue
            edge_w = max(2, b // 6)
            left_col_max = float(patch[:, :edge_w].mean(axis=0).max())
            right_col_max = float(patch[:, -edge_w:].mean(axis=0).max())
            mid_fill = float(patch[:, edge_w:-edge_w].mean()) if b > 2 * edge_w + 2 else 1.0
            if left_col_max < .68 or right_col_max < .68 or not (.08 <= mid_fill <= .52):
                continue
            b_boxes.append((x, y, b, d))
        b_groups = _cluster_option_groups(_dedupe_cells(b_boxes), w, h, max_gap=2.6, strict_pitch=True, min_len=3)
        for bg in b_groups:
            br = rect(bg)
            if not any(_overlap_1d(br[0], br[2], r[0], r[2]) > .3 and _overlap_1d(br[1], br[3], r[1], r[3]) > .3
                       for r in (rect(g) for g in groups)):
                groups.append(bg)

    groups = _restore_filled_edge_cells(gray, groups)
    groups = [g for g in groups if not _is_sample_group(gray, g, groups)]
    return sort_bubble_groups(groups)


def _restore_filled_edge_cells(gray, groups):
    """When scanning a teacher-filled demo card, a heavily shaded first/last cell (e.g. [■][B][C][D][E])
    may miss its inner contour; restore it when row/column peers show the expected option count.
    """
    if len(groups) < 2:
        return groups
    h, w = gray.shape
    out = []
    for g in groups:
        gr = rect(g)
        gh = gr[3] - gr[1]
        cw = float(np.median([c[2] - c[0] for c in g]))
        pitch = float(np.median([g[i + 1][0] - g[i][0] for i in range(len(g) - 1)])) if len(g) > 1 else cw
        peers = [
            p for p in groups
            if p is not g
            and abs((rect(p)[1] + rect(p)[3]) / 2 - (gr[1] + gr[3]) / 2) < .75 * gh
            and abs(float(np.median([c[2] - c[0] for c in p])) - cw) < .25 * cw
        ]
        target_len = max((len(p) for p in peers), default=len(g))
        cur = list(g)
        while len(cur) < target_len <= 8:
            # Check left adjacent slot and right adjacent slot for dark filled bubble
            lx0, lx1 = cur[0][0] - pitch, cur[0][0] - pitch + cw
            rx0, rx1 = cur[-1][0] + pitch, cur[-1][0] + pitch + cw
            added = False
            for side, (sx0, sx1) in (('left', (lx0, lx1)), ('right', (rx0, rx1))):
                if sx0 < .01 or sx1 > .99:
                    continue
                if any(_overlap_1d(sx0, sx1, rect(other)[0], rect(other)[2]) > .15 and
                       _overlap_1d(gr[1], gr[3], rect(other)[1], rect(other)[3]) > .3
                       for other in groups if other is not g):
                    continue
                patch = gray[max(0, round(gr[1] * h)):min(h, round(gr[3] * h)),
                             max(0, round(sx0 * w)):min(w, round(sx1 * w))]
                if patch.size and float((patch < 155).mean()) > .36:
                    cell = [sx0, gr[1], sx1, gr[3]]
                    cur = ([cell] + cur) if side == 'left' else (cur + [cell])
                    added = True
                    break
            if not added:
                break
        out.append(cur)
    return out


def _overlap_1d(a0, a1, b0, b1):
    inter = max(0.0, min(a1, b1) - max(a0, b0))
    return inter / max(1e-6, min(a1 - a0, b1 - b0))


def _cluster_option_groups(cells, w, h, *, max_gap=2.6, strict_pitch=False, min_len=2):
    pool = list(cells)
    groups = []
    while pool:
        x, y, b, d = min(pool, key=lambda a: (a[1], a[0]))
        row = sorted([
            t for t in pool
            if abs(t[1] + t[3] / 2 - y - d / 2) < .28 * d
            and abs(t[3] - d) < .26 * d
            and abs(t[2] - b) < .25 * b
        ], key=lambda a: a[0])
        pool = [t for t in pool if t not in row]
        parts = [[]]
        for t in row:
            if parts[-1]:
                prev = parts[-1][-1]
                step = t[0] - prev[0]
                if not (.78 * b <= step <= max_gap * b):
                    parts.append([])
            parts[-1].append(t)
        for part in parts:
            if len(part) > 8:
                # Could be two 4-option groups placed closely side-by-side; split at largest pitch jump or every 4/5
                steps = [part[i + 1][0] - part[i][0] for i in range(len(part) - 1)]
                med = float(np.median(steps))
                sub = [part[0]]
                for i, st in enumerate(steps):
                    if st > 1.32 * med:
                        if min_len <= len(sub) <= 8:
                            groups.append([[px / w, py / h, (px + pb) / w, (py + pd) / h] for px, py, pb, pd in sub])
                        sub = [part[i + 1]]
                    else:
                        sub.append(part[i + 1])
                if min_len <= len(sub) <= 8:
                    groups.append([[px / w, py / h, (px + pb) / w, (py + pd) / h] for px, py, pb, pd in sub])
                continue
            if min_len <= len(part) <= 8:
                if len(part) >= 3:
                    steps = np.diff([t[0] for t in part])
                    med = float(np.median(steps))
                    tol = .18 if strict_pitch else .28
                    if med <= 0 or np.max(np.abs(steps - med)) > tol * med:
                        continue
                groups.append([[px / w, py / h, (px + pb) / w, (py + pd) / h] for px, py, pb, pd in part])
    return groups


def sort_bubble_groups(groups):
    """Order bubble groups naturally: column-major within multi-row blocks (e.g. 1-5 | 6-10), row-major otherwise."""
    if len(groups) <= 1:
        return groups
    # Split into vertical section bands when separated by a large vertical gap (> 3.2x group height)
    by_y = sorted(groups, key=lambda g: (rect(g)[1], rect(g)[0]))
    avg_h = float(np.median([rect(g)[3] - rect(g)[1] for g in by_y]))
    bands = [[by_y[0]]]
    prev_bottom = rect(by_y[0])[3]
    for g in by_y[1:]:
        r = rect(g)
        if r[1] - prev_bottom > max(.032, 3.0 * avg_h):
            bands.append([g])
        else:
            bands[-1].append(g)
        prev_bottom = max(prev_bottom, r[3])

    ordered = []
    for band in bands:
        # Cluster into X-aligned columns
        cols = []
        for g in sorted(band, key=lambda item: rect(item)[0]):
            r = rect(g)
            placed = False
            for col in cols:
                cr = rect(col[0])
                if abs(r[0] - cr[0]) < .03 and abs((r[2] - r[0]) - (cr[2] - cr[0])) < .035:
                    col.append(g)
                    placed = True
                    break
            if not placed:
                cols.append([g])
        # Multi-row column block (like Chinese standard answer card: 3-4 columns x 5 rows each)
        multi_row_cols = sum(len(c) >= 3 for c in cols)
        if len(cols) >= 2 and multi_row_cols >= 2:
            for col in sorted(cols, key=lambda c: rect(c[0])[0]):
                ordered.extend(sorted(col, key=lambda g: rect(g)[1]))
        else:
            # Row-major left-to-right (e.g. 1 [A-E]  2 [A-E]  3 [A-E]  4 [A-E]  5 [A-E])
            rows = []
            for g in sorted(band, key=lambda item: rect(item)[1]):
                r = rect(g)
                cy = (r[1] + r[3]) / 2
                for row in rows:
                    rr = rect(row[0])
                    if abs(cy - (rr[1] + rr[3]) / 2) < .65 * avg_h:
                        row.append(g)
                        break
                else:
                    rows.append([g])
            for row in rows:
                ordered.extend(sorted(row, key=lambda g: rect(g)[0]))
    return ordered


def rect(group):
    return [min(t[0] for t in group), min(t[1] for t in group), max(t[2] for t in group), max(t[3] for t in group)]


def _micro_offset(gray, baseline, boxes):
    """Find best local integer shift (-4..+4 px) aligning printed bubble borders between scan and blank card."""
    if baseline is None or baseline.shape != gray.shape or not boxes:
        return 0, 0
    h, w = gray.shape
    gx, gy, gu, gv = rect(boxes)
    pad = 6
    x0, y0 = max(4, round(gx * w) - pad), max(4, round(gy * h) - pad)
    x1, y1 = min(w - 5, round(gu * w) + pad), min(h - 5, round(gv * h) + pad)
    if x1 - x0 < 16 or y1 - y0 < 10:
        return 0, 0
    # Match gradient edges so filled interior ink doesn't bias border registration
    ref_patch = cv2.Sobel(baseline[y0:y1, x0:x1], cv2.CV_32F, 1, 1)
    best_score = -1e18
    best_xy = (0, 0)
    for dy in range(-3, 4):
        for dx in range(-4, 5):
            cand = cv2.Sobel(gray[y0 + dy:y1 + dy, x0 + dx:x1 + dx], cv2.CV_32F, 1, 1)
            if cand.shape != ref_patch.shape:
                continue
            sc = float((ref_patch * cand).mean())
            if sc > best_score:
                best_score = sc
                best_xy = (dx, dy)
    return best_xy


def _cell_metrics(gray, boxes, *, offset=(0, 0)):
    h, w = gray.shape
    ox, oy = offset
    gx, gy, gu, gv = rect(boxes)
    rx0, ry0 = max(0, round(gx * w) - 8), max(0, round(gy * h) - 8)
    rx1, ry1 = min(w, round(gu * w) + 8), min(h, round(gv * h) + 8)
    surround = gray[ry0:ry1, rx0:rx1]
    paper_bg = float(np.percentile(surround, 90)) if surround.size else 245.0
    paper_bg = max(190.0, paper_bg)
    dark_cut = min(172.0, paper_bg - 34.0)

    levels = []
    patches = []
    for x, y, u, v in boxes:
        a, b, c, d = round(w * x) + ox, round(h * y) + oy, round(w * u) + ox, round(h * v) + oy
        a, c = max(0, a), min(w, c)
        b, d = max(0, b), min(h, d)
        dx, dy = max(2, round((c - a) * .14)), max(2, round((d - b) * .14))
        patch = gray[b + dy:d - dy, a + dx:c - dx]
        if patch.ndim != 2 or min(patch.shape) < 5:
            return None, None, paper_bg
        dark_frac = float((patch < dark_cut).mean())
        tone_depth = float(np.clip((paper_bg - patch.astype(np.float32)) / max(45.0, paper_bg - 35.0), 0.0, 1.0).mean())
        levels.append(round(.58 * dark_frac + .42 * tone_depth, 4))
        patches.append(patch)
    return levels, patches, paper_bg


def read(gray, boxes, *, baseline=None, multi=False):
    """Read single or multi-choice bubble fill using local block diff (if blank baseline available) + intra-row contrast."""
    if gray.ndim == 3:
        # Use max channel darkness so blue/red ink & pencil are equally crisp
        gray = np.min(gray, axis=2)
    if baseline is not None and baseline.ndim == 3:
        baseline = np.min(baseline, axis=2)

    if not boxes or len(boxes) < 2:
        return '', [], '选项框不足'

    dx, dy = (0, 0)
    use_baseline = False
    base_levels = None
    base_patches = None
    if baseline is not None and baseline.shape == gray.shape:
        b_lv, b_pt, _ = _cell_metrics(baseline, boxes)
        # Only use blank-card subtraction when none of the baseline cells was pre-filled by a teacher/consensus!
        if b_lv is not None and max(b_lv) < .27:
            use_baseline = True
            base_levels, base_patches = b_lv, b_pt
            dx, dy = _micro_offset(gray, baseline, boxes)

    levels, patches, paper_bg = _cell_metrics(gray, boxes, offset=(dx, dy))
    if levels is None:
        return '', [], '涂框分辨率不足'

    letters = 'ABCDEFGH'[:len(boxes)]
    if use_baseline:
        # Resize baseline patches if micro-offset near border slightly changed shape, then compute positive ink gain
        gains = []
        for sp, bp, sl, bl in zip(patches, base_patches, levels, base_levels):
            if sp.shape == bp.shape:
                diff = np.maximum(0, bp.astype(np.int16) - sp.astype(np.int16))
                area_gain = float((diff > 26).mean())
                depth_gain = float(np.clip(diff / 150.0, 0.0, 1.0).mean())
                gains.append(round(max(0.0, .52 * area_gain + .48 * depth_gain), 4))
            else:
                gains.append(round(max(0.0, sl - bl), 4))
        signals = gains
        mode_note = '本地色块差分填涂'
    else:
        # Intra-group baseline: lowest half of options on the same question gives printed-letter baseline
        sorted_lv = sorted(levels)
        floor = sorted_lv[0] if len(levels) == 2 else float(np.median(sorted_lv[:max(1, len(levels) // 2)]))
        signals = [round(max(0.0, v - floor), 4) for v in levels]
        mode_note = '本地单选填涂'

    if multi:
        picked = [letters[i] for i, s in enumerate(signals) if s >= .27 or (use_baseline and s >= .21 and levels[i] >= .32)]
        gray_zone = [letters[i] for i, s in enumerate(signals) if letters[i] not in picked and s >= (.11 if use_baseline else .14)]
        if not picked:
            return '', levels, '未见清晰填涂，请检查漏涂、浅涂或旁写'
        if gray_zone:
            return '', levels, '部分选项浅涂或有擦痕，请人工确认多选'
        return ''.join(picked), levels, '本地多选色块识别'

    order = np.argsort(signals)
    best_idx, runner_idx = int(order[-1]), int(order[-2])
    best_sig, runner_sig = signals[best_idx], signals[runner_idx]
    best_raw, runner_raw = levels[best_idx], levels[runner_idx]

    if use_baseline:
        if best_sig < .14 or best_raw < .20:
            return '', levels, '未见清晰填涂，请检查漏涂、浅涂或旁写'
        # Clear single fill OR heavy solid fill overriding light eraser residue
        clear_single = (runner_sig <= .14 and best_sig - runner_sig >= .12 and best_sig >= 2.1 * max(.03, runner_sig))
        heavy_override = (best_raw >= .68 and best_sig >= .45 and runner_sig <= .26 and best_sig - runner_sig >= .28)
        if not (clear_single or heavy_override):
            return '', levels, '多个选项有墨迹，请检查擦除或多涂'
        return letters[best_idx], levels, mode_note

    # Without blank baseline (pure scan / teacher demo project)
    if best_raw < .34 or best_sig < .18:
        return '', levels, '未见清晰填涂，请检查漏涂、浅涂或旁写'
    clear_single = (runner_raw <= .28 and runner_sig <= .14 and best_sig - runner_sig >= .18)
    heavy_override = (best_raw >= .72 and runner_raw <= .38 and best_raw - runner_raw >= .38)
    if not (clear_single or heavy_override):
        return '', levels, '多个选项有墨迹，请检查擦除或多涂'
    return letters[best_idx], levels, mode_note


def _empty_on_print(gray, baseline, boxes, levels, number):
    """只有带印刷字母的实扫空白卡才可证明未涂。低对比、浅涂和格外旁写仍待核。"""
    if (baseline is None or baseline.shape != gray.shape or gray.ndim != 2
            or len(levels) != len(boxes) or max(levels) >= .25):
        return False
    printed, _, _ = _cell_metrics(baseline, boxes)
    if not printed or min(printed)<.035 or max(printed)>.23:
        return False
    if any(abs(a-b)>.025 for a,b in zip(printed,levels)):
        return False
    dx,dy = _micro_offset(gray,baseline,boxes)
    h,w = gray.shape
    nx,ny,nr,nb = [round(k*v) for k,v in zip((w,h,w,h),number)]
    if min(nx,ny,w-nr,h-nb)<5:
        return False
    count = (baseline[ny:nb,nx:nr]<160).sum()
    if count<8 or not .65*count <= (gray[ny+dy:nb+dy,nx+dx:nr+dx]<160).sum() <= 1.45*count:
        return False
    l,t,u,b = [round(k*v) for k,v in zip((w,h,w,h),rect(boxes))]
    cell = min((u-l)//len(boxes), b-t)
    if cell < 20:
        return False
    # 印刷框线可有约两个像素的配准差。框外也要检查，排除只在旁边写字母的情况。
    margin = round(cell*1.4)
    l,t,u,b = l-margin,t-margin,u+margin,b+margin
    if min(l,t,w-u,h-b)<5:
        return False
    a = baseline[t:b,l:u]
    s = gray[t+dy:b+dy,l+dx:u+dx]
    kernel = np.ones((5,5),np.uint8)
    delta = cv2.subtract(cv2.erode(a,kernel),s)
    added = (delta>32) & (s<227)
    lost = (cv2.subtract(cv2.erode(s,kernel),a)>55) & (a<180)
    inner = added[margin:-margin,margin:-margin]
    if inner.sum()>.025*cell**2 or added.mean()>.006 or lost.mean()>.002:
        return False
    faint = cv2.connectedComponentsWithStats(((delta>18)&(s<236)).astype(np.uint8))[2][1:,2:4]
    if faint.max(initial=0) >= cell*.26:
        return False
    near = margin//2
    areas = cv2.connectedComponentsWithStats(added[near:-near,near:-near].astype(np.uint8))[2][1:,4]
    return int(areas.max(initial=0)) < max(5,.009*cell**2)


def grade(q, gray, reg, paper, baseline=None, *, questions=(), physical_blank=False):
    from core.omr_marks import place, _number
    from core.marks import variant
    boxes = q['omr_boxes']
    multi = '多选' in str(q.get('type', '')) or len(str(q.get('answer', '')).strip()) > 1
    raw_ref = ''.join(ch for ch in str(q.get('answer', '')).strip().upper() if ch in 'ABCDEFGH')
    letters = 'ABCDEFGH'[:len(boxes)]
    valid_ref = (1 <= len(raw_ref) <= len(boxes) and all(c in letters for c in raw_ref)) if multi else (len(raw_ref) == 1 and raw_ref in letters)
    wb = q.get('write_box')
    same_wb = valid_box(wb) and max(abs(a - b) for a, b in zip(rect(boxes), wb)) < 1e-4
    if not (2 <= len(boxes) <= 8 and all(valid_box(b) for b in boxes) and same_wb
            and q.get('confirmed') and not q.get('needs_context') and valid_ref
            and reg.get('alignment_checked') and not reg.get('print_frame')):
        raise ValueError(f"{q['id']} 涂卡题框、答案或对齐已变化，请重新核对。")

    ref = ''.join(sorted(set(raw_ref))) if multi else raw_ref
    res = read(gray, boxes, baseline=baseline, multi=multi)
    text, levels, reason = res[0], res[1], res[2]

    if text:
        if multi:
            picked_set, ref_set = set(text), set(ref)
            if picked_set == ref_set:
                verdict, ratio = 'correct', 1.0
            elif picked_set < ref_set and '漏选' in str(q.get('rubric', '')) or (picked_set < ref_set and not q.get('strict_multi')):
                verdict, ratio = 'partial', 0.5
            else:
                verdict, ratio = 'incorrect', 0.0
            first_idx = letters.index(text[-1])
            box = rect([boxes[letters.index(c)] for c in text])
        else:
            verdict = 'correct' if text == ref else 'incorrect'
            ratio = float(text == ref)
            first_idx = letters.index(text)
            box = boxes[first_idx]
    else:
        verdict = 'needs_review'
        ratio = None
        box = None

    r = dict(
        id=q['id'], page=q['page'], label=q.get('label', q['id']), transcription=text,
        verdict=verdict, is_blank=False, uncertain=not text, reason=reason,
        read_box=q['write_box'], ink_bbox=box, answer_bbox=box,
        read_model='本地 OMR', omr_levels=levels, reviewed=bool(text),
        ink_state='ink' if text else 'uncertain', note=reason,
    )
    if ratio is not None:
        r['score_ratio'] = ratio
    if (physical_blank and not text and not multi and reason.startswith('未见清晰填涂')
            and reg.get('accepted') is True and reg.get('mode')!='ai_local' and not reg.get('paper_frame_warning')
            and all(isinstance(reg.get(k,0),(int,float)) and 0<=reg.get(k,0)<=5
                    for k in ('residual_px','heldout_p95_px'))
            and not reg.get('alignment_failed') and _number({'reviewed':True},q,boxes)
            and _empty_on_print(gray,baseline,boxes,levels,q['number_bbox'])):
        note = '与空白卡印刷一致，选项内及周围均未见作答'
        r.update(is_blank=True,verdict='incorrect',score_ratio=0.,uncertain=False,reviewed=True,
                 ink_state='no_ink',reason=note,note=note,omr_blank_verified=True)
    r.update(coordinate_space='template', check_style=variant(r['id']))
    place(r, q, paper, questions=questions)
    if r['position_pending']:
        r['reviewed'] = False
    return r


def suggest(group, questions):
    x, y, u, v = rect(group)
    picks = []
    for q in questions:
        b = q.get('write_box') or q.get('bbox')
        if not valid_box(b) or '多选' in str(q.get('type', '')):
            continue
        key = str(q.get('answer', '')).strip().upper()
        # Allow matching either when answer is a valid single letter OR when question is already marked as choice with empty answer
        is_card_choice = '涂' in str(q.get('type', '')) or '单选' in str(q.get('type', '')) or '判断' in str(q.get('type', ''))
        if key:
            if len(key) != 1 or key not in 'ABCDEFGH'[:len(group)]:
                continue
        elif not is_card_choice:
            continue
        if y - (v - y) < (b[1] + b[3]) / 2 < v + (v - y) and x - .02 < (b[0] + b[2]) / 2 < u + .02:
            picks.append(q)
    return picks[0] if len(picks) == 1 else None
