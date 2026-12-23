"""Map reviewed template marks onto a selected print run's original sheets."""
import re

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


def student_projection(run, sheet, side, paper):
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
        size = scan.get('pdf_mm')
        if min(sw, sh, tw, th) <= 0 or not np.isfinite([sw, sh, tw, th]).all():
            raise ValueError
        if size:
            # 自动裁纸会带来几毫米偏差，不能把整张 A4 误当成 16K。
            if len(size) != 2 or not all(abs(a-b) <= min(5, b*.02) for a,b in zip(size,paper)):
                raise ValueError
        elif abs((sw/sh)/(paper[0]/paper[1])-1) > .025:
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
        return matrix.tolist()
    except (ValueError, KeyError, IndexError, TypeError, ZeroDivisionError, OverflowError):
        scan_size = (scan.get('scan_mm') or scan.get('pdf_mm')) if isinstance(scan, dict) else None
        raise ValueError(
            f'扫描纸面与输出尺寸不符或定位异常：实扫尺寸 {_mm_text(scan_size)} / '
            f'当前输出纸型 {_mm_text(paper)}，请核对第 5 步的输出纸型和原卷边缘。'
        ) from None


def sheet_projection(template, run, sheet, side, paper, card_mode, frame, template_key=None):
    """Resolve the same print coordinates for preview, confirmation and batch export."""
    from core.print_geometry import check_print_frame, needs_paper_frame
    reg = run.get('registrations',{}).get(str(side),{})
    old = reg.get('print_frame')
    if frame:
        validate_frame(frame, template_key or page_key(template), paper)
        if frame.get('student_scan'):
            return student_projection(run,sheet,side,paper), True
        if reg.get('mode')=='ai_local' or str(side) not in run.get('review_pages',{}):
            raise ValueError('旧批注没有可换算的模板坐标。')
        return projection_for(frame,old), False
    if card_mode and not old and needs_paper_frame(template,paper):
        return student_projection(run,sheet,side,paper), True
    check_print_frame(run,template,side,paper)
    return None, False


def match_student_sheets(project, bid, side, paper):
    """Validate all eligible sheets before changing only this face's print settings."""
    from core.batching import latest_runs
    from core.app_state import invalidate_print_jobs
    runs = latest_runs(project, bid)
    candidates = [(i,s) for i,s in enumerate(project['submissions']) if s.get('batch_id') == bid]
    frames = {}
    template_key = page_key(project['blank'][side-1])
    for n,(i,sheet) in enumerate(candidates,1):
        if sheet.get('excluded') or sheet.get('teacher_scored') or side not in sheet['mapping']:
            continue
        if not sheet.get('id') or sheet['id'] in frames or i not in runs:
            raise ValueError(f'原纸 {n:03d} 缺少独立编号或本轮批改结果，请先核对批改进度。')
        try:
            matrix = student_projection(runs[i], sheet, side, paper)
        except ValueError as exc:
            raise ValueError(f'原纸 {n:03d} · {exc}') from exc
        # 实际导出时重新读取最新批改记录，避免补扫后继续使用旧位移。
        frames[sheet['id']] = dict(student_scan=True, paper_mm=list(paper), template_key=template_key,
                                   homography=matrix, source_size=[1,1], target_size=[1,1])
    if not frames:
        raise ValueError('本批没有可定位的学生原卷。')
    project.setdefault('batch_print_frames',{}).setdefault(bid,{})[str(side)] = frames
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
        if (sub.get('excluded') or run.get('coordinate_space')!='template'
                or not reg.get('alignment_checked') or not reg.get('accepted')
                or reg.get('mode')=='ai_local' or reg.get('print_frame')):
            continue
        if not ((reg.get('homography') or reg.get('matrix')) and
                (reg.get('source_size') or reg.get('template_size')) and
                (reg.get('target_size') or reg.get('scan_size'))):
            continue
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
