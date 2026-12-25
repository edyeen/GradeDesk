"""Map reviewed template marks onto a selected print run's original sheets."""
import re
from math import isfinite

import cv2
import numpy as np

from core.geometry import decode, encode
from core.image_store import image_base64_hash
from core.print_geometry import physical_page
from core.reference_pair import physical_scan


def page_key(page):
    return image_base64_hash(page)


def batch_sheets(project, bid, side):
    sheets = (s for s in project['submissions'] if s.get('batch_id') == bid)
    return {n:s for n,s in enumerate(sheets,1) if not s.get('excluded') and side in s['mapping']}


def selected_sheets(numbers, sheets):
    if not numbers.strip():
        raise ValueError('请填写要校准的原纸编号，例如 004-020 或 004,006-020。')
    chosen=set()
    for part in re.split(r'[,，、;；\s]+',numbers.strip()):
        match=re.fullmatch(r'([0-9]{1,6})(?:[-–—]([0-9]{1,6}))?',part)
        if not match:
            raise ValueError('请用纸张编号或编号范围，例如 004,006-020。')
        a=int(match[1]);b=int(match[2] or match[1])
        if b<a or a<1 or b>max(sheets,default=0) or any(n not in sheets for n in range(a,b+1)):
            raise ValueError(f'{part} 包含不存在、已移除或缺少本面的纸张。')
        chosen.update(range(a,b+1))
    return sorted(chosen)


def fit_print_sheet(template, sample, paper, questions):
    from core.pdf_reference import fit_reference
    from core.scan_alignment import check_coverage
    scan_edges(sample, {}, paper)
    sample=physical_scan(sample,paper)
    basis=template.get('clean_reference') or template
    orig=decode(template)
    if decode(basis).shape != orig.shape:
        basis=template
    _,reg,_=fit_reference(basis,sample)
    check_coverage(template,template,reg,questions)
    return {**reg,'paper_mm':list(paper),'template_key':page_key(template)}


def _matrix(frame):
    """Return a map in unit paper coordinates, independent of raster DPI."""
    w,h=frame.get('source_size') or frame['template_size']
    u,v=frame.get('target_size') or frame['scan_size']
    m=np.array(frame.get('homography') or frame['matrix'],dtype=float)
    if m.shape==(2,3):m=np.vstack([m,[0,0,1]])
    return np.diag([1./u,1./v,1.])@m@np.diag([w,h,1.])


def projection_for(frame, old_frame=None):
    """Compose out a legacy review transform before applying the new one."""
    m=_matrix(frame)
    if old_frame:
        m=m@np.linalg.inv(_matrix(old_frame))
    return m.tolist()


def project_point(x,y,projection):
    if projection is None:return x,y
    a,b,c=projection
    z=c[0]*x+c[1]*y+c[2]
    if abs(z)<1e-9:raise ValueError('套印坐标无法换算，请重新扫描纸面基准。')
    return (a[0]*x+a[1]*y+a[2])/z,(b[0]*x+b[1]*y+b[2])/z


def print_frames(project,bid,side):
    return project.get('batch_print_frames',{}).get(bid,{}).get(str(side),{})


def _mm_text(values):
    try:
        if values and len(values) == 2:
            return f'{float(values[0]):.1f} × {float(values[1]):.1f} mm'
    except (TypeError, ValueError):
        pass
    return '未知'


def _size_hint(scan, paper):
    scan_size = (scan.get('scan_mm') or scan.get('pdf_mm')) if isinstance(scan, dict) else None
    return f'实扫尺寸 {_mm_text(scan_size)} / 当前输出纸型 {_mm_text(paper)}，'


def scan_edges(scan, reg, paper, crop_mm=None, *, require_size=False, fixed_origin=False):
    """Return signed left/top/right/bottom insets of the raw image on paper.

    The feeder's pdf_mm may be the *requested* sheet size even after trimming.
    Never infer which edge was lost from a width or height deficit.
    """
    def pair(value):
        if not (isinstance(value, (list, tuple)) and len(value) == 2 and
                all(isinstance(x, (int, float)) and isfinite(x) and x > 0 for x in value)):
            raise ValueError('纸幅数据无效，请核对输出纸型并保留四边重扫。')
        return value

    w, h = pair(paper)
    measured = [pair(p['scan_mm']) for p in (scan, reg) if p.get('scan_mm') is not None]
    pixels = scan.get('scan_px')
    target = reg.get('target_size') or reg.get('scan_size')
    if pixels is not None:
        pixels = pair(pixels)
        if target and tuple(pixels) != tuple(pair(target)):
            raise ValueError('扫描像素与配准记录不符，请重新核对原卷。')
        dpi = scan.get('scan_dpi')
        if dpi is not None:
            if not isinstance(dpi, (float, int)) or not isfinite(dpi) or dpi <= 0:
                raise ValueError('扫描分辨率无效，请保留四边重扫。')
            measured.append([n * 25.4 / dpi for n in pixels])
    if any(abs(a-b) > .1 for size in measured[1:] for a,b in zip(size, measured[0])):
        raise ValueError('实扫尺寸与配准记录不符，请核对原卷并重扫。')
    pdf = pair(scan['pdf_mm']) if scan.get('pdf_mm') is not None else None
    # Without a measurement the feeder's requested canvas is no evidence of size.
    feeder = bool(scan.get('scan_policy') or pixels or scan.get('scan_dpi'))
    size = measured[0] if measured else (None if feeder else pdf)
    if target and not measured and pdf and not scan.get('native_size'):
        # Old scans can retain only the requested canvas. A contradictory
        # aspect ratio invalidates that assumption even without a stored DPI.
        sw, sh = pair(target)
        if all(abs(x-y) <= .5 for x,y in zip(pdf, paper)) and abs(sw/sh*h-w) > 1:
            size = None
    guidance = '请核对输出纸型，按实测填写「裁边补偿」。不确定裁边方向或题区不全时，关闭自动裁边并保留四边重扫。'
    if scan.get('suspect_feed') or scan.get('scan_policy') == 'rescan':
        raise ValueError('疑似粘纸或扫描尺寸异常，请分开补扫。')
    if fixed_origin:
        if not size:
            raise ValueError('缺少实扫纸幅，无法逐张推算右边和下边。' + guidance)
        if not (isinstance(crop_mm, (tuple, list)) and len(crop_mm) == 2 and
                all(isinstance(x, (float,int)) and isfinite(x) for x in crop_mm)):
            raise ValueError('逐张适配须填写固定的左、上两边实测值。')
        l,t = crop_mm
        crop_mm = [l,t,round(w-size[0]-l,4),round(h-size[1]-t,4)]
    if crop_mm is None:
        if size:
            # Legacy PDFs can include feeder overrun. Keep their existing output
            # tolerance, but do not stretch a shortened page to the full sheet.
            if measured or scan.get('native_size'):
                mismatch = any(abs(a-b) > .5 for a,b in zip(size, paper))
            else:
                mismatch = any(b-a > 1 or a-b > min(5, b*.02) for a,b in zip(size, paper))
            if mismatch:
                raise ValueError(f'扫描画幅 {size[0]:g} × {size[1]:g} mm，纸张 {w:g} × {h:g} mm，纸边位置未确认。' + guidance)
        elif require_size or feeder or (target and scan):
            raise ValueError('缺少实扫纸幅。' + guidance)
        return (0, 0, 0, 0)
    if not (isinstance(crop_mm, (list, tuple)) and len(crop_mm) == 4 and
            all(isinstance(v, (float, int)) and isfinite(v) and abs(v) <= 8 for v in crop_mm)):
        raise ValueError('请按左、上、右、下填写四边实测值，每边限 ±8 mm。')
    l,t,r,b = crop_mm
    image = (w-l-r, h-t-b)
    if size and any(abs(a-b) > .5 for a,b in zip(size, image)):
        raise ValueError(f'裁边补偿与扫描画幅 {size[0]:g} × {size[1]:g} mm 不符。' + guidance)
    if not size:
        sw,sh = pair(target)
        if abs(sw/sh*image[1] - image[0]) > .5:
            raise ValueError('裁边补偿与原图比例不符。' + guidance)
    return tuple(crop_mm)


def student_projection(run, sheet, side, paper, crop_mm=None):
    """Reuse this sheet's verified template-to-scan transform, including feed skew."""
    key = str(side)
    reg = run.get('registrations', {}).get(key, {})
    if (run.get('coordinate_space') != 'template' or not reg.get('alignment_checked')
            or not reg.get('accepted') or reg.get('mode') == 'ai_local'
            or reg.get('print_frame') or not run.get('review_pages', {}).get(key)):
        raise ValueError('缺少已核验的学生原卷定位。请在第 3 步检查这张原卷的页序和对齐状态。')
    scan = None
    try:
        scan = sheet['pages'][sheet['mapping'].index(side)]
        sw, sh = reg.get('target_size') or reg['scan_size']
        tw, th = reg.get('source_size') or reg['template_size']
        if min(sw, sh, tw, th) <= 0 or not np.isfinite([sw, sh, tw, th]).all():
            raise ValueError
        matrix = _matrix(reg)
        if not np.isfinite(matrix).all():
            raise ValueError
        # 投影分母不能在纸面内过零，拒绝翻面、退化或明显缺边的数据。
        corners = np.array([[0,0,1],[1,0,1],[1,1,1],[0,1,1]]) @ matrix.T
        if not np.all(corners[:,2] > 1e-6):
            raise ValueError
        pts = corners[:,:2] / corners[:,2:]
        if np.any(np.abs(pts - [[0,0],[1,0],[1,1],[0,1]]) > .12):
            raise ValueError
    except (ValueError, KeyError, IndexError, TypeError, ZeroDivisionError, OverflowError):
        raise ValueError(
            f'扫描纸面与输出尺寸不符或定位异常：{_size_hint(scan, paper)}'
            '请核对第 5 步的输出纸型和原卷边缘。'
        ) from None
    try:
        l,t,r,b = scan_edges(scan, reg, paper, crop_mm, require_size=True)
    except ValueError as exc:
        raise ValueError(f'{_size_hint(scan, paper)}{exc}') from None
    w,h = paper
    # Template -> raw image -> physical sheet. Printer calibration follows in the renderer.
    to_paper = np.array([[(w-l-r)/w, 0, l/w], [0, (h-t-b)/h, t/h], [0, 0, 1]])
    return (to_paper @ matrix).tolist()


def sheet_projection(template, run, sheet, side, paper, card_mode, frame, template_key=None):
    """Resolve the same print coordinates for preview, confirmation and batch export."""
    from core.print_geometry import check_print_frame, needs_paper_frame
    reg = run.get('registrations',{}).get(str(side),{})
    old = reg.get('print_frame')
    scan = sheet['pages'][sheet['mapping'].index(side)]
    if frame:
        validate_frame(frame, template_key or page_key(template), paper)
        if frame.get('student_scan'):
            crop = frame.get('crop_mm')
            if crop is not None and frame.get('scan_key') != page_key(scan):
                raise ValueError('原卷已更换，请重新确认裁边补偿。')
            return student_projection(run,sheet,side,paper,crop), True
        scan_edges(scan, reg, paper)
        if reg.get('mode')=='ai_local' or str(side) not in run.get('review_pages',{}):
            raise ValueError('旧批注没有可换算的模板坐标。')
        return projection_for(frame,old), False
    if card_mode and not old and needs_paper_frame(template,paper):
        return student_projection(run,sheet,side,paper), True
    check_print_frame(run,template,side,paper)
    scan_edges(scan, reg, paper)
    if not old and (template.get('scan_mm') or template.get('scan_policy')):
        try:
            scan_edges(template, {}, paper)
        except ValueError as exc:
            raise ValueError('模板纸边未确认，请按学生原卷重新定位。若原卷也有裁边，请先实测四边。') from exc
    return None, False


def match_student_sheets(project, bid, side, paper, *, crop_mm=None, numbers='', fixed_origin=False):
    """Validate all eligible sheets before changing only this face's print settings."""
    from core.batching import latest_runs
    from core.app_state import invalidate_print_jobs
    runs = latest_runs(project, bid)
    candidates = [(i,s) for i,s in enumerate(project['submissions']) if s.get('batch_id') == bid]
    chosen = None
    if numbers.strip():
        from core.paper_setup import select_sheets
        eligible = [dict(sheet_no=n) for n, sheet in batch_sheets(project,bid,side).items()
                    if not sheet.get('teacher_scored')]
        if not eligible:
            raise ValueError('本批没有可定位的学生原卷。')
        chosen = {s['sheet_no'] for s in select_sheets(eligible, numbers)}
    frames = {}
    template_key = page_key(project['blank'][side-1])
    for n,(i,sheet) in enumerate(candidates,1):
        if chosen is not None and n not in chosen:
            continue
        if sheet.get('excluded') or sheet.get('teacher_scored') or side not in sheet['mapping']:
            continue
        if not sheet.get('id') or sheet['id'] in frames or i not in runs:
            raise ValueError(f'原纸 {n:03d} 缺少独立编号或本轮批改结果，请先核对批改进度。')
        try:
            edges = crop_mm
            if fixed_origin:
                scan = sheet['pages'][sheet['mapping'].index(side)]
                reg = runs[i].get('registrations', {}).get(str(side), {})
                edges = scan_edges(scan, reg, paper, crop_mm, fixed_origin=True)
            matrix = student_projection(runs[i], sheet, side, paper, edges)
            if edges is not None:
                scan_key = page_key(sheet['pages'][sheet['mapping'].index(side)])
        except ValueError as exc:
            raise ValueError(f'原纸 {n:03d} · {exc}') from exc
        # 实际导出时重新读取最新批改记录，避免补扫后继续使用旧位移。
        frames[sheet['id']] = dict(student_scan=True, paper_mm=list(paper), template_key=template_key,
                                   homography=matrix, source_size=[1,1], target_size=[1,1])
        if edges is not None:
            frames[sheet['id']].update(crop_mm=list(edges), scan_key=scan_key)
    if not frames:
        raise ValueError('本批没有可定位的学生原卷。')
    data = project.setdefault('batch_print_frames',{}).setdefault(bid,{})
    if chosen is None:
        data[str(side)] = frames
    else:
        data.setdefault(str(side), {}).update(frames)
    project.get('calibrations',{}).get(bid,{}).pop(str(side),None)
    invalidate_print_jobs(project, batch_ids={bid}, faces={side}, reason='已按学生原卷重新定位')
    return len(frames)


def update_print_frames(project,bid,side,numbers,frame):
    sheets=batch_sheets(project,bid,side)
    if not numbers or any(n not in sheets for n in numbers):
        raise ValueError('纸张已变化，请重新选择编号。')
    data=project.setdefault('batch_print_frames',{}).setdefault(bid,{}).setdefault(str(side),{})
    for n in numbers:
        key=sheets[n]['id']
        if frame is None:data.pop(key,None)
        else:data[key]=frame
    project.get('calibrations',{}).get(bid,{}).pop(str(side),None)


def validate_frame(frame,template_key,paper):
    if not template_key or frame.get('template_key')!=template_key or frame.get('paper_mm')!=list(paper):
        raise ValueError('题目模板或纸型已变更，请在第5步为这些纸张重新校准套印。')


def sample_overlay(template,sample,frame):
    """Blue print outlines highlight any mismatch; handwritten pixels stay gray."""
    basis=template.get('clean_reference') or template
    if decode(basis).shape != decode(template).shape:
        basis=template
    a=decode(physical_page(basis,frame))
    b=decode(sample)
    template_gray=cv2.cvtColor(a,cv2.COLOR_RGB2GRAY)
    scan_gray=cv2.cvtColor(b,cv2.COLOR_RGB2GRAY)
    opacity=np.clip((245.-template_gray)/255.,0.,.65)[...,None]
    output=np.repeat(scan_gray[...,None],3,axis=2)*(1.-opacity)+np.array([0,130,255])*opacity
    return encode(output.astype('uint8'),'蓝线是校准后模板；应沿纸上的题干、括号和表格线')


def batch_frame(project,bid,side,paper):
    """Use shared print scale and centre, never the feeder rotation of a single student."""
    from core.batching import latest_runs
    samples=[]
    for idx,run in latest_runs(project,bid).items():
        sub=project['submissions'][idx]
        reg=run.get('registrations',{}).get(str(side),{})
        if (sub.get('excluded') or sub.get('teacher_scored') or run.get('coordinate_space')!='template'
                or not reg.get('alignment_checked') or not reg.get('accepted')
                or reg.get('mode')=='ai_local' or reg.get('print_frame')):
            continue
        if not ((reg.get('homography') or reg.get('matrix')) and
                (reg.get('source_size') or reg.get('template_size')) and
                (reg.get('target_size') or reg.get('scan_size'))):
            continue
        scan = sub['pages'][sub['mapping'].index(side)] if side in sub.get('mapping', []) else {}
        scan_edges(scan, reg, paper, require_size=bool(scan))
        m=_matrix(reg)
        if not np.isfinite(m).all() or m[0,0]<=0 or m[1,1]<=0:
            continue
        l,r,t,b=[np.array(project_point(x,y,m)) for x,y in [(0,.5),(1,.5),(.5,0),(.5,1)]]
        centre=project_point(.5,.5,m)
        samples.append([np.linalg.norm((r-l)*paper)/paper[0],np.linalg.norm((b-t)*paper)/paper[1],*centre])
    if not samples:
        raise ValueError('本面没有可用的原纸对齐数据，请先试批一份并确认扫描保留了整张纸边。')
    sx,sy,x,y=np.median(samples,axis=0).tolist()
    if (not (.75<sx<1.2 and .75<sy<1.2 and .4<x<.6 and .4<y<.6)
            or np.any(np.ptp(samples,axis=0)>[.025,.025,.02,.02])):
        raise ValueError('本批实扫比例或位置异常，请检查纸型、裁边和是否混用不同印刷版本。')
    return dict(matrix=[[sx,0,x-sx/2],[0,sy,y-sy/2]],source_size=[1,1],target_size=[1,1],
                template_key=page_key(project['blank'][side-1]),paper_mm=list(paper),samples=len(samples))
