"""Bind fraction comparisons by printed geometry, never by the expected sign."""
import re
import unicodedata
from collections import Counter

import cv2
import numpy as np

from core.geometry import decode, print_gray
from core.marks import CHECK_VERDICTS, DECIDED, padded, valid_box
from core.model_response import mark_request_failed, request_failure_reason
from core.spending import SpendingStop

SOURCE = 'fraction_circle'
FRACTION = re.compile(r'\d+\s*[/／⁄]\s*\d+')


def sign(value):
    glyph = unicodedata.normalize('NFKC', str(value)).strip()
    return glyph if glyph in ('<', '>', '=') else None


def is_comparison(q):
    if not sign(q.get('answer')) or q.get('omr_boxes') or q.get('answer_slot'):
        return False
    prompt = str(q.get('prompt', ''))
    text = str(q.get('group', '')) + prompt
    return (('分数' in text or len(FRACTION.findall(prompt)) == 2)
            and re.search('比较|比一比|大小|○|〇|[<>＞＜]', text) is not None)


def _rings(gray):
    """Outer contours of small printed rings. Skip letters and filled disks."""
    h, w = gray.shape
    contours, _ = cv2.findContours((gray < 165).astype('uint8'), cv2.RETR_LIST,
                                   cv2.CHAIN_APPROX_SIMPLE)
    rings = []
    for c in contours:
        x, y, b, t = cv2.boundingRect(c)
        if not (max(14, .009 * h) <= t <= .055 * h and .8 <= b/t <= 1.2):
            continue
        if not .70 <= cv2.contourArea(c)/(b*t) <= .82:
            continue
        cx, cy = x+b/2, y+t/2
        points = c.reshape(-1, 2) + .5
        radii = np.linalg.norm((points - (cx, cy))/(b, t), axis=1)
        if np.min(radii) < .41 or np.max(radii) > .56:
            continue
        centre = gray[y+t//5:y+t-t//5, x+b//5:x+b-b//5]
        if np.mean(centre < 165) > .38:
            continue
        rings.append((cx, cy, b, t))
    found = []
    for ring in sorted(rings, key=lambda r: -r[2]*r[3]):
        x, y, b, t = ring
        if not any(abs(x-u) < .3*b and abs(y-v) < .3*t for u, v, _, _ in found):
            found.append(ring)
    return found


def _bars(ink, ring):
    # Both bars must be on the ring's equator. Their values play no role.
    x, y, b, t = ring
    bars = []
    for side in (-1, 1):
        u, v = sorted((x+side*.53*b, x+side*2.45*b))
        l, top = max(0, round(u)), max(0, round(y-.18*t))
        strip = ink[top:round(y+.18*t), l:round(v)]
        if not strip.size:
            return
        lines = cv2.morphologyEx(strip, cv2.MORPH_OPEN, np.ones((1, round(.38*b)), np.uint8))
        candidates = [(l+i+width/2, top+j+height/2, width)
                      for i, j, width, height, _ in cv2.connectedComponentsWithStats(lines)[2][1:].tolist()
                      if .39*b <= width <= 1.15*b and height <= .15*t
                      and abs(top+j+height/2-y) <= .105*t]
        if len(candidates) != 1:
            return
        bars.append(candidates[0])
    if abs(bars[0][0]+bars[1][0]-2*x) < .36*b:
        return bars


def slots(image, questions):
    """Require an unambiguous one-to-one match, including when grading a single item."""
    items = [q for q in questions if is_comparison(q)]
    if not items:
        return {}
    h, w = image.shape[:2]
    ink = (image.min(axis=2) < 165).astype('uint8')
    targets = [(ring, bars) for ring in _rings(print_gray(image)) if (bars := _bars(ink, ring))]
    matched = {}
    for q in items:
        box = q.get('write_box') or q.get('bbox')
        if not valid_box(box):
            continue
        l, t, r, b = box
        distances = []
        for i, ((x, y, rw, rh), _) in enumerate(targets):
            dx, dy = abs(x-(l+r)*w/2), abs(y-(t+b)*h/2)
            if q.get('layout_source') == 'manual' and not (l <= x/w <= r and t <= y/h <= b):
                continue
            if dx <= 1.5*rw and dy <= 1.35*rh:
                distances.append((np.hypot(dx/rw, dy/rh), i))
        distances.sort()
        if distances and (len(distances) == 1 or distances[1][0]-distances[0][0] > .25):
            matched[q['id']] = distances[0][1]
    counts = Counter(matched.values())
    return {key: targets[i] for key, i in matched.items() if counts[i] == 1}


def _place(q, box):
    if (q.get('layout_confirmed') or q.get('answer_slot') or
            q.get('layout_source') in ('manual', 'native_pdf_v084', 'table_cell_v090')):
        return
    if not valid_box(box):
        return
    for field in ('read_region', 'choice_slot_box', 'slot_box', 'auto_layout_note'):
        q.pop(field, None)
    cy = (box[1]+box[3])/2
    q.update(write_box=box, bbox=box[:], anchor=[(box[0]+box[2])/2, cy],
             ink_row_y=cy, layout_source=SOURCE, layout_confirmed=False)


def refine_layout(questions, pages):
    changed = False
    for side, page in enumerate(pages, 1):
        items = [q for q in questions if q.get('page') == side]
        if (not any(is_comparison(q) and q.get('layout_source') != SOURCE for q in items)
                or not (page.get('image') or page.get('image_ref'))):
            continue
        image = decode(page)
        h, w = image.shape[:2]
        matches = slots(image, items)
        for i, q in enumerate(items):
            if q['id'] not in matches:
                continue
            (x, y, b, t), bars = matches[q['id']]
            _place(q, [(x-.55*b)/w, (y-.55*t)/h, (x+.55*b)/w, (y+.55*t)/h])
            changed |= q.get('layout_source') == SOURCE
            # Only adjust explicit fraction blanks flanking this comparison.
            if not (0 < i < len(items)-1):
                continue
            pair = (items[i-1], items[i+1])
            if not all(s.get('group') == q.get('group') and FRACTION.fullmatch(str(s.get('answer', '')).strip())
                       for s in pair):
                continue
            for other, (cx, cy, length) in zip(pair, bars):
                box = other.get('write_box') or other.get('bbox')
                if not valid_box(box) or abs((box[1]+box[3])*h/2-cy) > t or abs((box[0]+box[2])*w/2-cx) > b:
                    continue
                dx = min(.91*b, max(.6*b, .84*length), abs(cx-x)-.59*b)
                if dx >= max(.4*b, length/2):
                    _place(other, [(cx-dx)/w, (cy-.74*t)/h, (cx+dx)/w, (cy+.74*t)/h])
    return changed


def _shape(mask):
    """Independently check two bars or a lone two-stroke angle. None means abstain."""
    h, w = mask.shape
    _, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    pieces = [i for i in range(1, len(stats)) if stats[i, cv2.CC_STAT_AREA] >= max(3, .003*w*h)]
    if len(pieces) == 2:
        first, second = sorted((stats[i] for i in pieces), key=lambda row: row[1])
        for x, y, width, height, area in (first, second):
            if width < .31*w or height > .36*width or area < .45*width:
                return None
        if (second[1] - (first[1]+first[3]) >= .065*h
                and abs(first[0]+first[2]/2-second[0]-second[2]/2) <= .20*w):
            return '='
    if len(pieces) != 1:
        return None
    points = np.column_stack(np.where(labels == pieces[0]))[:, ::-1].copy().astype('int32')
    if not .018*w*h <= len(points) <= .165*w*h:
        return None
    hull = cv2.approxPolyDP(cv2.convexHull(points), .105*w, True).reshape(-1, 2)
    if len(hull) != 3:
        return None
    # Require ink on both arms and no third stroke across the opening.
    candidates = []
    for i, tip in enumerate(hull):
        a, b = hull[(i+1)%3], hull[(i+2)%3]
        dx, ex = tip[0]-a[0], tip[0]-b[0]
        if (dx*ex <= 0 or min(abs(dx), abs(ex)) < .16*w or abs(a[1]-b[1]) < .28*h
                or not min(a[1], b[1])-.11*h <= tip[1] <= max(a[1], b[1])+.11*h):
            continue
        distances = []
        for end in (a, b):
            arm = end-tip
            t = np.clip((points-tip) @ arm / (arm @ arm), 0, 1)
            distances.append(np.linalg.norm(points-tip-t[:, None]*arm, axis=1))
        if np.percentile(np.minimum(*distances), 95) <= .104*w:
            candidates.append('>' if dx > 0 else '<')
    return candidates[0] if len(candidates) == 1 else None


def _clear_interior(gray, inside):
    """A faint continuous pencil stroke can veto a blank, never supply a direction."""
    paper = gray[inside]
    if not paper.size or paper.min() < 211:
        return False
    # Compare with local paper brightness instead of a single darkness cutoff.
    # Ignore isolated compression flecks, but hold even a short broken stroke.
    faint = (inside & (gray <= np.percentile(paper, 90) - 10)).astype('uint8')
    stats = cv2.connectedComponentsWithStats(faint)[2][1:]
    span = max(3, .12*min(gray.shape))
    return not any(max(w, h) >= span for _, _, w, h, _ in stats)


def inspect(scan, ring, rings):
    """Check that the printed boundary survives registration; return only this ring."""
    x, y, b, t = ring
    nearby = [r for r in rings if np.hypot(r[0]-x, r[1]-y) < .2*b
              and .82*b <= r[2] <= 1.18*b and .82*t <= r[3] <= 1.18*t]
    if len(nearby) == 1:
        x, y, b, t = nearby[0]
    h, w = scan.shape[:2]
    l, top = round(x-b/2), round(y-t/2)
    if l < 0 or top < 0 or l+b > w or top+t > h:
        return
    crop = scan[top:top+t, l:l+b].copy()
    gray = crop.min(axis=2)
    yy, xx = np.indices(gray.shape)
    dx, dy = (xx+.5)/b-.5, (yy+.5)/t-.5
    radius = np.hypot(dx, dy)
    rim = (radius > .415) & (radius < .55) & (gray < 180)
    if np.count_nonzero(np.histogram(np.arctan2(dy[rim], dx[rim]), 24, (-np.pi, np.pi))[0]) < 22:
        return
    inside = radius < .40
    ink = (inside & (gray < 165)).astype('uint8')
    glyph = _shape(ink)
    if len(nearby) == 1 and _clear_interior(gray, inside):
        glyph = 'blank'
    view = [l/w, top/h, (l+b)/w, (top+t)/h]
    crop[radius > .50] = 255
    return view, glyph, cv2.resize(crop, (160, 160), interpolation=cv2.INTER_CUBIC)


PROMPT = """逐张只读印刷圆圈里面实际手写的比较符号。圆周不算手写。禁止解题或猜答案。
两笔相接看尖端方向，尖端朝左是 <，朝右是 >；两条分开的平行横线是 =。
完全没有作答才填 blank。断笔、叠写、像数字或无法确定时填 unclear，不要补笔。
按图片编号返回 JSON 对象 {"items":[{"id":"S1","symbol":"<|>|=|blank|unclear",
"shape":"left|right|parallel|empty|unclear","confidence":"high|low"}]}。每图恰好一项。"""


def _read(config, views, record):
    from core import engine
    from core.geometry import encode
    from core.pipeline import request_reading
    images = [dict(encode(image, key), tag=key) for key, image in views.items()]
    raw, rec = request_reading(dict(config, _system_prompt=PROMPT), PROMPT, images,
                               '比较符号笔迹识别', record)
    rows = engine.parse_json(raw, rec).get('items')
    if (not isinstance(rows, list) or len(rows) != len(views)
            or any(not isinstance(r, dict) or not isinstance(r.get('id'), str) for r in rows)
            or {r['id'] for r in rows} != set(views)):
        return {}
    return {r['id']: r for r in rows}


def _owns_margin(margin, key, matches, w, h):
    """Keep the padded tick on this ring's side of every pairwise bisector."""
    x, y = matches[key][0][:2]
    for other, (ring, _) in matches.items():
        if other == key:
            continue
        u, v = ring[:2]
        # The corner furthest towards the neighbour must still be nearer our ring.
        px = w * (margin[2] if u > x else margin[0])
        py = h * (margin[3] if v > y else margin[1])
        if (px-x)**2 + (py-y)**2 >= (px-u)**2 + (py-v)**2:
            return False
    return True


def _tick_evidence(row, q, paper):
    """Bind a checked clear area to this question and its original placement."""
    return dict(id=q['id'], page=q['page'], region=q.get('region_version', 0),
                writing=list(q.get('write_box') or q['bbox']), paper=list(paper),
                read=row['read_box'][:], ring=row['answer_bbox'][:], mark=row['mark_box'][:],
                symbol=sign(q['answer']))


def keep_comparison_tick(row, q, paper, frame):
    """Only an unchanged, verified tick can bypass the classic corner placement."""
    from core.print_geometry import physical_box
    evidence = row.get('comparison_tick')
    if not isinstance(evidence, dict):
        return False
    teacher = row.get('teacher_verdict') and evidence.get('teacher') in CHECK_VERDICTS
    if (row.get('verdict') not in CHECK_VERDICTS
            or not is_comparison(q) or not q.get('confirmed') or q.get('needs_context')
            or (not teacher and (row['verdict'] != 'correct' or row.get('comparison_hold')
                                 or sign(row.get('transcription')) != sign(q['answer'])))
            or any(row.get(k) for k in ('is_blank', 'uncertain', 'geometry_review',
                                        'position_pending', 'region_stale', 'answer_stale', 'model_request_failed'))):
        return False
    mark, read = row.get('mark_box'), row.get('read_box')
    if not valid_box(mark) or not valid_box(read):
        return False
    ring = physical_box(read, frame) if frame else read
    if not valid_box(ring) or ring != row.get('answer_bbox'):
        return False
    expected = _tick_evidence(row, q, paper)
    if teacher:
        expected['teacher'] = row['verdict']
    return (evidence == expected
            and (mark[3] < ring[1] or mark[1] > ring[3]))


def _place_tick(row, scan, paper, frame, matches, *, paper_scan=False):
    """Keep the full check stroke off the student's sign, including in monochrome."""
    from core.print_geometry import physical_box
    l, t, r, b = row['answer_bbox'] if paper_scan else row['read_box']
    left, top, right, bottom = row['answer_bbox']
    # Measure the available scan pixels in the same millimetres as the printed ring.
    sx = (r-l) / ((right-left)*paper[0])
    sy = (b-t) / ((bottom-top)*paper[1])
    normal = min(6., max(4., .8*(right-left)*paper[0]))
    h, w = scan.shape[:2]
    cx = (l+r)/2
    sizes = (normal, 4.) if normal > 4. else (normal,)
    candidates = ((size, edge, direction) for size in sizes for edge, direction in ((t, -1), (b, 1)))
    for size, edge, direction in candidates:
        y0, y1 = sorted((edge+direction*.8*sy, edge+direction*(.8+.72*size)*sy))
        x0, x1 = cx-size*sx/2, cx+size*sx/2
        # Leave clearance for pen width, antialiasing and small registration errors.
        margin = [x0-.4*sx, y0-.4*sy, x1+.4*sx, y1+.4*sy]
        if not valid_box(margin) or not _owns_margin(margin, row['id'], matches, w, h):
            continue
        a, c, u, v = margin
        patch = scan[int(c*h):int(np.ceil(v*h)), int(a*w):int(np.ceil(u*w))]
        gray = patch.min(axis=2)
        if not _clear_interior(gray, np.ones_like(gray, dtype=bool)):
            continue
        box = [x0, y0, x1, y1]
        if frame is not None:
            box = physical_box(box, frame)
        if valid_box(box) and (box[3] < top or box[1] > bottom):
            row.update(mark_box=box, check_mm=size, geometry_note='红勾紧邻本圈，避开圈内笔迹')
            return True
    row.update(mark_box=None, position_pending=True, geometry_review=True,
               geometry_note='圆圈上下留白不足，请指定勾的位置')
    return False


def _place_from_review(row, q, run, paper, peers):
    """Review images are already on paper. Project each saved template box only once."""
    from core.print_geometry import physical_box
    side = str(row['page'])
    reg = (run.get('registrations') or {}).get(side) or {}
    frame = reg.get('print_frame')
    if (not reg.get('accepted') or not reg.get('alignment_checked') or reg.get('ok') is False
            or reg.get('mode') == 'ai_local' or (frame is not None and not isinstance(frame, dict))
            or reg.get('paper_frame_warning') or reg.get('reframed_saved_results')
            or (frame and frame.get('paper_mm', list(paper)) != list(paper))):
        return
    read = row.get('read_box')
    area = q.get('write_box') or q.get('bbox')
    if not valid_box(area):
        return
    # A teacher may have explicitly synchronised a redrawn or translated writing
    # area without regrading. The old read box cannot override that new ellipse.
    if (row['verdict'] == 'incorrect' and q.get('layout_source') == 'manual'
            and q.get('region_version') and row.get('mark_region_version') == q['region_version']):
        box = physical_box(area, frame) if frame else area
        if not valid_box(box):
            return
        row.update(mark_box=box[:], geometry_note='错圈贴合教师同步的书写框',
                   position_pending=False, geometry_review=False)
        return True
    if not valid_box(read):
        return
    x, y = (read[0]+read[2])/2, (read[1]+read[3])/2
    if not (area[0] <= x <= area[2] and area[1] <= y <= area[3]):
        return
    ring = physical_box(read, frame) if frame else read
    if not valid_box(ring) or (row.get('answer_bbox') is not None and row['answer_bbox'] != ring):
        return
    page = (run.get('review_pages') or {}).get(side)
    if not isinstance(page, dict) or not page:
        return
    scan = decode(page)
    h, w = scan.shape[:2]
    l, t, r, b = [round(v*n) for v, n in zip(ring, (w, h, w, h))]
    if r <= l or b <= t or not inspect(scan, ((l+r)/2, (t+b)/2, r-l, b-t), ()):
        return
    if row['verdict'] == 'incorrect':
        row.update(mark_box=padded(ring, .004, .003), geometry_note='错圈贴合本题比较圆圈',
                   position_pending=False, geometry_review=False)
        return True
    # Same nearest-ring rule as the initial grade, including a single-question regrade.
    boxes = {p['id']: p.get('write_box') or p.get('bbox') for p in peers
             if p.get('page') == row['page'] and is_comparison(p)}
    for other in run.get('results', ()):
        if other.get('page') != row['page'] or not valid_box(other.get('read_box')):
            continue
        if (other['id'] in boxes or not peers) and not other.get('region_stale'):
            boxes[other['id']] = other['read_box']
    boxes[row['id']] = read
    matches = {}
    for key, box in boxes.items():
        box = physical_box(box, frame) if frame else box
        if valid_box(box):
            matches[key] = (((box[0]+box[2])*w/2, (box[1]+box[3])*h/2), None)
    row.update(answer_bbox=ring, position_pending=False, geometry_review=False)
    if _place_tick(row, scan, paper, None, matches, paper_scan=True):
        row['comparison_tick'] = dict(_tick_evidence(row, q, paper), teacher=row['verdict'])
    return True


def place_review_mark(row, old_verdict, q, paper, run, peers):
    """Changing a decision exchanges an outside check and an on-ring ellipse."""
    if (not run or run.get('coordinate_space') != 'template' or not is_comparison(q)
            or not row.get('teacher_verdict') or row.get('verdict') not in DECIDED or old_verdict == row['verdict']
            or row.get('manual_mark') or row.get('teacher_position') or row.get('final_source_conflict')):
        return False
    row.pop('comparison_tick', None)
    row.pop('corner_target', None)
    row.pop('template_mark_fallback', None)
    if (row.get('id') == q.get('id') and row.get('page') == q.get('page') and q.get('confirmed')
            and not any(q.get(k) for k in ('needs_context', 'native_binding_conflict', 'native_multi_review'))
            and not any(row.get(k) for k in ('region_stale', 'answer_stale', 'source_location_conflict', 'crop_suspect'))
            and all(row[k] == q.get('region_version', 0)
                    for k in ('region_version', 'mark_region_version', 'verdict_region_version') if k in row)):
        try:
            if _place_from_review(row, q, run, paper, peers):
                return True
        except (KeyError, TypeError, ValueError, OSError, ArithmeticError, IndexError, cv2.error):
            pass  # Missing or invalid saved geometry must not silently authorize a mark.
    row.update(mark_box=None, position_pending=True, geometry_review=True,
               geometry_note='无法核实原圈位置，请指定批注位置')
    return True


def grade_symbols(config, questions, peers, template, scan, paper, record, frame=None):
    """Send only isolated student circles. No answer key, question or adjacent operands."""
    from core.grading_modes import group_route
    from core.layout import place_mark
    from core.print_geometry import physical_box
    from core.spending import init_request_runtime
    init_request_runtime(config)
    shapes = {'<':'left', '>':'right', '=':'parallel', 'blank':'empty'}
    matches = {}
    if scan is not None and (template.get('image') or template.get('image_ref')):
        image = decode(template)
        if image.shape[:2] == scan.shape[:2]:
            matches = slots(image, peers)
    rings = _rings(print_gray(scan)) if matches else []
    results = []
    for start in range(0, len(questions), 8):
        group = questions[start:start+8]
        numbered = {f'S{i}': q for i, q in enumerate(group, 1)}
        observations = {}
        views = {}
        for key, q in numbered.items():
            match = matches.get(q['id'])
            if (not match or not q.get('confirmed') or q.get('needs_context')
                    or q.get('native_multi_review') or q.get('native_binding_conflict')):
                continue
            observed = inspect(scan, match[0], rings)
            if observed:
                view, local, crop = observed
                observations[key] = view, local
                if local:
                    views[key] = crop
        client = config
        if config.get('_adaptive_stage'):
            client = dict(config, model=group_route(config, False, group[0]))
        failure = request_failure_reason('比较符号识别')
        try:
            readings = _read(client, views, record) if views else {}
        except (ValueError, OSError, SpendingStop) as exc:
            failure = request_failure_reason('比较符号识别', exc)
            readings = {}
        for key, q in numbered.items():
            view, local = observations.get(key, (None, None))
            box = physical_box(view, frame) if frame is not None else view
            answer = readings.get(key, {})
            glyph = 'blank' if answer.get('symbol') == 'blank' else sign(answer.get('symbol'))
            certain = (local is not None and glyph == local and answer.get('shape') == shapes[local]
                       and not answer.get('uncertain') and not answer.get('ambiguous')
                       and answer.get('confidence') == 'high' and valid_box(box))
            row = dict(id=q['id'], label=q.get('label',''), page=q['page'], read_box=view,
                       answer_bbox=box, geometry_review=not valid_box(box), reviewed=False,
                       is_blank=False, uncertain=True, transcription='', verdict='needs_review',
                       reason='未能唯一定位分数比较圆圈，请核对书写框' if not view else
                              '圈内笔迹不清或识别证据不一致，请核对原卷')
            if key in views:
                row['read_model'] = client.get('model')
                if key not in readings:
                    mark_request_failed(row, failure)
            if not certain and not row.get('model_request_failed'):
                row['comparison_hold'] = True
            if certain:
                expected = sign(q['answer'])
                ok = glyph == expected
                blank = glyph == 'blank'
                reason = ('已核对完整圆圈，未见作答' if blank else
                          f'圈内手写 {glyph}，与参考符号 {expected}{"一致" if ok else "不一致"}')
                row.update(uncertain=False, transcription='' if blank else glyph, is_blank=blank,
                           verdict='correct' if ok else 'incorrect', reason=reason)
                if blank:
                    row['answer_bbox'] = None
            # A blank must be circled at this slot, never at the shared question number.
            place_mark(row, dict(q, write_box=box, number_bbox=None), paper)
            if (row['verdict'] == 'correct' and not row.get('position_pending')
                    and _place_tick(row, scan, paper, frame, matches)):
                row['comparison_tick'] = _tick_evidence(row, q, paper)
            results.append(row)
    return results
