"""Build a report-only background without modifying grading pages or coordinates."""
from collections import defaultdict
import copy
import cv2
import numpy as np

from core.geometry import decode, encode
from core.image_store import cached_rgb, image_base64_hash
from core.marks import valid_box

MIN_PAPERS = 5
MAX_PAPERS = 20


def needs_background(page):
    return bool(page.get('student_card_template')
                or (page.get('answer_mode') and not page.get('student_consensus'))
                or (page.get('report_teacher_sheet') and not page.get('clean_reference')))


def requires_review(page):
    # Older projects can already contain a "clean" image made from student sheets.
    return needs_background(page) or any(
        source.get('student_consensus') or source.get('teacher_layout') == 'consensus'
        for source in (page, page.get('clean_reference') or {}))


def _report_copy(pixels, template, name):
    """Remove identity pixels before PDF embedding. Never cover them with a PDF overlay."""
    from core.card_layout import header_region
    from core.scan_alignment import _label_header

    regions = [box for box in (template.get('header_box'), _label_header(template), header_region(pixels))
               if valid_box(box)]
    height, width = pixels.shape[:2]
    if not regions:
        pixels[:int(np.ceil(height * .14))] = 255
    for x, y, right, bottom in regions:
        # Include the edges of strokes that extend outside a marked field.
        pixels[max(0, int((y - .01) * height)):int(np.ceil((bottom + .01) * height)),
               max(0, int((x - .01) * width)):int(np.ceil((right + .01) * width))] = 255
    clean = encode(pixels, name)
    clean['pdf_mm'] = (template.get('clean_reference') or {}).get('pdf_mm') or template.get('pdf_mm')
    clean['report_only'] = True
    return clean


def aligned_candidates(project):
    """Snapshot only the newest usable registration for each paper, across classes."""
    wanted = {str(i) for i, page in enumerate(project.get('blank', []), 1) if needs_background(page)}
    pages = defaultdict(list)
    if not wanted:
        return pages
    subs = project.get('submissions', [])
    seen = set()
    for run in reversed(project.get('runs', [])):
        if run.get('comparison_only') or run.get('revision') != project.get('revision'):
            continue
        i = run.get('submission')
        if not isinstance(i, int) or i in seen or not 0 <= i < len(subs):
            continue
        seen.add(i)
        if subs[i].get('excluded') or subs[i].get('teacher_scored') or run.get('coordinate_space') != 'template':
            continue
        for side in wanted:
            reg = run.get('registrations', {}).get(side, {})
            page = run.get('review_pages', {}).get(side)
            if (not page or not reg.get('accepted') or not reg.get('alignment_checked')
                    or reg.get('print_frame') or reg.get('mode') == 'ai_local'):
                continue
            pages[side].append(copy.deepcopy(page))
    return pages


def report_image(template, candidates, side):
    size = cached_rgb(template).size
    seen, images = set(), []
    # Spread samples across batches. Avoid counting duplicate imports as independent papers.
    stride = max(1, len(candidates) // MAX_PAPERS)
    for offset in range(stride):
        for page in candidates[offset::stride]:
            key = image_base64_hash(page)
            if key in seen:
                continue
            seen.add(key)
            image = cached_rgb(page)
            if image.size == size:
                images.append(cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2GRAY))
            if len(images) == MAX_PAPERS:
                break
        if len(images) == MAX_PAPERS:
            break
    n = len(images)
    if n < MIN_PAPERS:
        raise ValueError(f'第 {side} 面只有 {n} 份可用的已对齐原卷。自动合成至少需要 {MIN_PAPERS} 份，请在第 5 步选择同版空白稿，无需替换试题。')
    out = np.empty_like(images[0])
    # Only retain ink shared by the class. Work in stripes at the original resolution.
    mid, white = n // 2, int(n * .85)
    for y in range(0, len(out), 96):
        strip = np.stack([img[y:y+96] for img in images])
        shared = (strip < 198).sum(axis=0) >= int(np.ceil(n * .70))
        strip.partition((mid, white), axis=0)
        out[y:y+96] = np.where(shared, strip[mid], strip[white])
    return _report_copy(out, template, f'第 {side} 面讲评底图（{n} 份合成）')


def report_templates(templates, candidates):
    result = []
    for side, template in enumerate(templates, 1):
        if needs_background(template):
            result.append(report_image(template, candidates.get(str(side), []), side))
        elif requires_review(template):
            source = template.get('clean_reference') or template
            result.append(_report_copy(decode(source), template, f'第 {side} 面讲评底图'))
        else:
            result.append(template)
    return result
