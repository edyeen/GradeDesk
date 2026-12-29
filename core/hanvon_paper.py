"""Extract a measured sheet from a larger Hanvon feeder raster, without scaling it."""
import math

import cv2
import numpy as np

from core.geometry import decode, encode
from core.scan_size import measurement


class ScanFrame(dict):
    """仅供单个增强线程使用。临时像素不放入项目字段，也不跨页缓存。"""
    rgb = None


def _edge(strip, min_width=10, *, gray_backing=False, start_limit=40):
    # Driver inserts white padding outside the black backing. Ignore the white
    # border, then trace the first long dark band from the outside in.
    dark = strip < (85 if gray_backing else 46)
    start = dark.argmax(axis=1)
    columns = np.arange(strip.shape[1])
    inside = columns[None, :] >= start[:, None]
    end = ((strip > (145 if gray_backing else 94)) & inside).argmax(axis=1)
    width = end - start
    counts = (dark & inside & (columns[None, :] < end[:, None])).sum(axis=1)
    valid = (width >= min_width) & (counts >= width * .85) & (start <= start_limit)
    return np.where(valid, end, 0)


def _sheet_window(gray, target, dpi, *, gray_backing=False):
    """Find a rigid window only when independent backing and feed edges agree."""
    height, width = gray.shape
    tw, th = target
    # A narrow dark line on a printed page is not a paper edge.
    if width-tw < 40 or height-th < 40:
        return None
    search = min(width//3, width-tw+48)
    strips = (gray[:, :search], gray[:, -search:][:, ::-1])
    # 只重试两侧边带。浅黑衬底和孤立噪点会让第一处亮点提前截断纸边。
    if gray_backing:
        strips = tuple(cv2.medianBlur(strip, 5) for strip in strips)
    def edge(strip, minimum):
        return _edge(strip, round(minimum*dpi/300), gray_backing=gray_backing, start_limit=round(40*dpi/300))
    left, right = (edge(strip,10) for strip in strips)
    both = (left > 0) & (right > 0)
    # 进纸略斜时，一侧黑衬底会在纸端收窄到 5–9 像素。只在两侧绝大部分
    # 已验证、另一侧连续且实测宽度吻合时补跟踪，不能用两条细印刷线认纸。
    if both.sum() >= .85*th:
        for weak, strong, strip in ((left,right,strips[0]),(right,left,strips[1])):
            missing = (weak == 0) & (strong > 0)
            if missing.sum() < 2 or (strong > 0).sum() < .96*th:
                continue
            narrow = edge(strip[missing],5)
            weak[missing] = np.where((narrow>0) & (np.abs(width-strong[missing]-narrow-tw) <= dpi*.06),
                                     narrow,0)
        both = (left > 0) & (right > 0)
    rows = np.flatnonzero(both)
    if len(rows) < .92*th:
        return None
    first, last = int(rows[0]), int(rows[-1])+1
    if last-first > th+int(dpi*.08) or np.diff(rows).max(initial=0) > dpi*.08:
        return None
    # HW-3100 often masks 2 mm at both ends of the feed. Keep those
    # margins in the working canvas, not just the printable part.
    pad = round(dpi * 2 / 25.4)
    if not (th-2*pad-dpi*.06 <= last-first <= th+dpi*.08):
        return None
    widths = width - left[rows] - right[rows]
    if np.percentile(np.abs(widths-tw), 90) > dpi*.06:
        return None
    origins = (left[rows] + width - right[rows] - tw) / 2
    x = round(float(np.median(origins)))
    slope, intercept = np.polyfit(rows, origins, 1)
    residual = np.percentile(np.abs(origins-slope*rows-intercept), 95)
    if abs(slope) > .025 or residual > dpi*.04:
        return None
    if gray_backing and (residual > dpi*.012 or np.percentile(np.abs(widths-tw),90) > dpi*.035):
        return None
    y = max(0, round((last+first-th)/2))
    if abs(first-pad) <= 3 and abs(last-(th-pad)) <= dpi*.07:
        y = 0
    if not (0 <= x <= width-tw and 0 <= y <= height-th):
        return None
    # Reject tails, double feeds and mixed sizes. Do not infer a bottom edge
    # from the last line of text. Only discard uniform scanner padding.
    for border in (gray[:y], gray[y+th:]):
        if border.size and np.any(border < 244):
            return None
    # 两边都能确认的轻斜也应校正。纸边本身不稳时，不能把抖动当成倾斜。
    threshold = min(dpi*.045, max(dpi*.01, 3*residual))
    angle = -math.degrees(math.atan(slope)) if abs(slope)*th > threshold else 0.
    return (x, y, x+tw, y+th), angle


def fit_hanvon_page(page, paper):
    """Fit a Hanvon work image. The caller keeps the original page as raw_scan."""
    dpi = page.get('scan_dpi')
    size = page.get('scan_px')
    if (dpi not in (200,300,400,600) or not size or len(size) != 2 or not paper or len(paper) != 2
            or not all(isinstance(v, (int,float)) and math.isfinite(v) and v > 0 for v in paper)
            or page.get('hanvon_crop_px') or page.get('suspect_feed')):
        return page
    target = tuple(round(mm*dpi/25.4) for mm in paper)
    if min(target) < 450:
        return page
    # Only try alternate standard sheets on a known A4 canvas. Never change
    # the user's print setting or silently authorize printing on another size.
    candidates = [target]
    if all(abs(px-mm*dpi/25.4) < 4 for px,mm in zip(size,(210,297))):
        from core.equipment import PAPERS
        candidates.extend(tuple(round(mm*dpi/25.4) for mm in dims) for dims in PAPERS.values())
    elif dpi != 300:
        # 非请求的 DPI 必须有实际画布尺寸佐证，不能套用其他设备的旧元数据。
        return page
    options = [t for t in dict.fromkeys(candidates) if all(p <= n-40 for p,n in zip(t,size))]
    if not options:
        return page
    rgb = decode(page)
    if list(size) != [rgb.shape[1], rgb.shape[0]]:
        return page
    # 未检出可靠纸边也要复用这次解码。常规文件导入仍返回可独立保存的页面。
    if isinstance(page, ScanFrame):
        page.rgb = rgb
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    for detected in options:
        window = _sheet_window(gray, detected, dpi) or _sheet_window(gray, detected, dpi, gray_backing=True)
        if window:
            break
    else:
        if target not in options:
            return page
        if isinstance(page, ScanFrame):
            page['hanvon_paper_check'] = True
            return page
        return dict(page, hanvon_paper_check=True)
    box, angle = window
    x, y, r, b = box
    if angle:
        matrix = cv2.getRotationMatrix2D(((r+x-1)/2, (b+y-1)/2), angle, 1.)
        matrix[:,2] -= [x,y]
        canvas = cv2.warpAffine(rgb, matrix, detected, borderValue=(255,255,255))
    else:
        canvas = rgb[y:b, x:r]
    fitted = page if isinstance(page, ScanFrame) else dict(page)
    for key in ('image_ref', 'image_mime', 'local_ocr', 'native_fields', 'native_size', 'hanvon_paper_check'):
        fitted.pop(key, None)
    if isinstance(fitted, ScanFrame):
        # 只在裁边和增强之间传像素，禁止将旧 A4 图像当作裁后的工作页。
        fitted.pop('image', None)
        fitted.rgb = canvas
        fitted.setdefault('name', '汉王扫描')
    else:
        fitted.update(encode(canvas, page.get('name', '汉王扫描')))
    fitted.update(measurement(detected, paper, (dpi, dpi)))
    fitted.update(hanvon_crop_px=list(box), hanvon_canvas_px=list(size), hanvon_rotation=round(angle,6))
    if detected != target:
        fitted['hanvon_paper_check'] = True
        if fitted['scan_policy'] != 'rescan':
            fitted['scan_policy'] = 'verify'
        fitted['pdf_mm'] = fitted['scan_mm'][:]
    return fitted


def recover_blank_page(page, paper):
    """按文件导入汉王保留的单面回传图时，沿用直扫的纸边、原图和尺寸保护。"""
    import re
    from core.image_store import cached_rgb
    from core.reference_pair import mark_blank_reference
    from core.scan_quality import enhance

    if (page.get('pdf_mm') or page.get('scan_px') or not paper
            or not re.fullmatch(r'(?:GradeDesk|Page)\d+\.png', page.get('name',''), re.I)):
        return page
    size = cached_rgb(page).size
    if not all(abs(px-mm*300/25.4) < 4 for px,mm in zip(size,(210,297))):
        return page
    raw = dict(page, **measurement(list(size), paper, (300,300)))
    fitted = fit_hanvon_page(raw, paper)
    if not fitted.get('hanvon_crop_px') and not fitted.get('hanvon_paper_check'):
        return page
    result = enhance(fitted)
    result['raw_scan'] = raw
    mark_blank_reference(result, paper)
    return result
