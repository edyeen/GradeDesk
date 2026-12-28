"""按同批、同面已核验的印刷配准建立临时纸面母版。不读图，不修改项目。

本模块只给自动定位提供投影。返回 None 时仍需走原有纸边、缺题和校版检查。
换卷、改题、改纸型或重新配准后应重算，不把母版存为手工校准。
"""
from collections import Counter

import cv2
import numpy as np

from core.alignment_refinement import band_offsets
from core.print_reframe import print_frames, projection_for, scan_edges


_GRID = np.mgrid[0:1:9j, 0:1:9j].reshape(2, -1).T
_INVALID = (ValueError, TypeError, KeyError, IndexError, AttributeError,
            ArithmeticError, np.linalg.LinAlgError, cv2.error)


def _pair(values):
    a = np.asarray(values, dtype=float)
    if a.shape != (2,) or not np.isfinite(a).all() or min(a) <= 0:
        raise ValueError
    return a


def _map(matrix, points):
    p = points @ matrix[:, :2].T + matrix[:, 2]
    if not np.isfinite(p).all() or np.any(p[:, 2] < 1e-6):
        raise ValueError
    return p[:, :2] / p[:, 2:]


def _registered(reg, source, points):
    """与 geometry.warp_registered 的取样顺序一致，含局部校正和进纸形变。"""
    xy = points * source
    if reg.get('print_offset_grid'):
        grid = np.asarray(reg['print_offset_grid'], np.float32)
        if grid.ndim != 3 or grid.shape[2] != 2 or not np.isfinite(grid).all():
            raise ValueError
        if np.max(abs(grid)) > .006*source[0]:
            raise ValueError
        coords = (points * [grid.shape[1]-1, grid.shape[0]-1]).astype(np.float32)
        xy += cv2.remap(grid, coords[:,None,:], None, cv2.INTER_LINEAR,
                        borderMode=cv2.BORDER_REPLICATE).reshape(-1,2)
    if reg.get('feed_bands'):
        knots, fit = reg['feed_bands']
        if (len(knots) < 2 or np.any(np.diff(knots) <= 0)
                or np.shape(fit) != (len(knots),4) or not np.isfinite(fit).all()
                or not np.isfinite(knots).all() or np.max(np.abs(fit)/np.tile(source,2)) > .06):
            raise ValueError
        for x in (0, source[0]):
            dy = np.diff(knots)*source[1]
            offsets = band_offsets(knots, fit, x, np.asarray(knots)*source[1], *source)
            if any(np.max(abs(np.diff(d)/dy)) > .22 for d in offsets):
                raise ValueError
        xy += np.column_stack(band_offsets(knots, fit, *xy.T, *source))
    return _map(np.asarray(projection_for(reg)), xy/source)


def _questions(project, side):
    """只携带题号键和必要的覆盖检查坐标，不保存原页、答案或姓名。"""
    ids, points = [], []
    for q in project.get('questions', ()):
        if q.get('page') != side:
            continue
        ids.append(q['id'])
        for box in (q.get('write_box') or q.get('bbox'), q.get('number_bbox'), q.get('prompt_bbox')):
            if not box:
                continue
            x,y,r,b = box
            if not (0 <= x < r <= 1 and 0 <= y < b <= 1):
                raise ValueError
            points.extend(((x,y),(x,b),(r,y),(r,b)))
    return ids, points


def _measured(scan, reg):
    """老整叠 PDF 可能只有 MediaBox 的毫米数，并没有 native_size。"""
    size = scan.get('scan_mm') or reg.get('scan_mm')
    if size is None and scan.get('scan_px') and scan.get('scan_dpi'):
        size = _pair(scan['scan_px'])*25.4/scan['scan_dpi']
    if size is None and not (scan.get('scan_policy') or scan.get('scan_px') or scan.get('scan_dpi')):
        return _pair(scan['pdf_mm'])
    mm = _pair(size)
    # 用实扫尺寸核实像素、DPI、配准附件之间的一致性。此处并不认定纸边方向。
    scan_edges(scan, reg, mm.tolist(), require_size=True)
    return mm


def _sample(master, run, sheet, *, by_print=False):
    """以实测尺寸为准。不能用扫描器请求的 PDF 纸型代替实扫尺寸。"""
    side, paper = master['side'], np.asarray(master['paper_mm'])
    key = str(side)
    reg = run['registrations'][key]
    mapping = sheet['mapping']
    if (sheet.get('batch_id') != master['batch_id'] or sheet.get('excluded')
            or sheet.get('teacher_scored') or sheet.get('suspect_feed')
            or sheet.get('id') in master['manual_ids'] or run.get('comparison_only')
            or run.get('revision') != master['revision'] or run.get('coordinate_space') != 'template'
            or len(set(mapping)) != len(mapping) or len(mapping) != len(sheet['pages'])
            or not run['review_pages'].get(key) or not reg.get('alignment_checked')
            or not reg.get('accepted') or reg.get('mode') == 'ai_local' or reg.get('print_frame')):
        return
    scan = sheet['pages'][mapping.index(side)]
    if scan.get('suspect_feed') or scan.get('hanvon_paper_check') or scan.get('scan_policy') == 'rescan':
        return
    source = _pair(reg.get('source_size') or reg['template_size'])
    target = _pair(reg.get('target_size') or reg['scan_size'])
    mm = _measured(scan, reg)
    if not by_print and (np.any(mm-paper > 5) or np.any(mm < .8*paper)
            or abs(target[0]/target[1]*mm[1]-mm[0]) > max(2., 2*mm[1]/target[1])):
        return
    for field in ('heldout_p95_px','residual_px'):
        error = float(reg.get(field, 0))
        if not 0 <= error <= max(2.5, .8*min(target/mm)):
            return
    if 'inliers' in reg and not reg.get('identical'):
        minimum = 4 if reg.get('mode') == 'corner_fiducials' else 8
        if not minimum <= float(reg['inliers']) < np.inf:
            return
    expected = set(master['question_ids'])
    if 'verified_questions' in reg and not expected.issubset(reg['verified_questions']):
        return
    if 'results' in run and not expected.issubset(r['id'] for r in run['results'] if r['page'] == side):
        return
    points = np.vstack((_GRID, master['coverage'])) if master['coverage'] else _GRID
    projected = _registered(reg, source, points)
    grid, boxes = projected[:len(_GRID)], projected[len(_GRID):]
    # 对齐图的白边不代表原图上有内容。核对题区仍在实扫画布内。
    if (np.any(boxes < -1/target) or np.any(boxes > 1+1/target)
            or (not len(boxes) and np.max(abs(mm-paper)) > 2.5)):
        return
    return tuple(source), mm, grid


def _fit(points):
    """以均值位置拟合单一模板到物理纸面的单应矩阵，不平均齐次矩阵系数。"""
    xy1 = np.column_stack((_GRID, np.ones(len(_GRID))))
    zeros = np.zeros_like(xy1)
    a = np.block([[xy1, zeros, -points[:,0:1]*_GRID],
                  [zeros, xy1, -points[:,1:2]*_GRID]])
    coefficients, _, rank, _ = np.linalg.lstsq(a, points.T.ravel(), rcond=None)
    if rank != 8:
        raise ValueError
    return np.append(coefficients, 1.).reshape(3,3).round(12)


def _basis(project, bid, side, paper):
    ids, coverage = _questions(project, side)
    return dict(batch_id=bid, side=side, revision=project.get('revision'), paper_mm=_pair(paper).tolist(),
                manual_ids=list(print_frames(project,bid,side)), question_ids=ids, coverage=coverage)


def registered_projection(project, master, run, sheet, side, paper):
    """Use independently verified print when the scan canvas is stretched, not just cropped.

    A short stack can still use a same-size template. Never guess how an A4
    original was reduced onto smaller physical paper without a batch reference.
    """
    try:
        basis = master or _basis(project,sheet['batch_id'],side,paper)
        if not basis['coverage'] or side < 1:
            return
        template = project['blank'][side-1]
        if template.get('suspect_feed') or template.get('scan_policy') == 'rescan':
            return
        reg = run['registrations'][str(side)]
        # Require independent interior checks, not just a plausible-looking matrix.
        supported = (reg.get('heldout_tiles',0) >= 4 or reg.get('identical')
                     or len(reg.get('band_p95_px',[])) >= 2 and reg.get('inliers',0) >= 20
                     or reg.get('mode') == 'printed_tiles' and reg.get('inliers',0) >= 10
                     or reg.get('inliers',0) >= 18 and reg.get('residual_px') is not None)
        if not supported:
            return
        sample = _sample(basis,run,sheet,by_print=True)
        if not sample:
            return
        source,mm,grid = sample
        if master:
            if list(source) != master['source_size']:
                return
            matrix = np.asarray(master['projection'])
        else:
            size = _pair(template.get('pdf_mm') or template.get('scan_mm'))
            if np.max(abs(size-paper)) > 1.5:
                return
            matrix = np.eye(3)
        # Registration already warped the full page into template coordinates.
        # A different pixel pitch, omitted margins or scan rotation should never
        # be applied a second time to just this student's red marks.
        ref = _map(matrix,_GRID)
        if reg.get('rotation') == 180:
            grid = 1.-grid
        if np.any(abs(grid-ref)>.14) or not np.all((mm >= .8*np.asarray(paper)) & (mm <= 1.2*np.asarray(paper))):
            return
        if np.linalg.det(np.stack([grid[-9]-grid[0],grid[8]-grid[0]])) < .55:
            return
        if (not master and np.max(abs(mm-paper)) <= .5 and
                np.max(abs(size-paper)) <= .5 and not template.get('student_card_template')):
            return
        return matrix.tolist()
    except _INVALID:
        return None


def batch_master(project, bid, side, paper):
    """同版可靠学生卷不足五份或印刷位置分歧过大时，不提供自动母版。"""
    try:
        dims = _pair(paper)
        master = _basis(project,bid,side,paper)
        coverage = master['coverage']
        latest = {r['submission']:r for r in project['runs']
                  if not r.get('comparison_only') and r.get('revision') == master['revision']}
        samples = []
        for index, sheet in enumerate(project['submissions']):
            if index not in latest or sheet.get('batch_id') != bid:
                continue
            try:
                sample = _sample(master, latest[index], sheet)
            except _INVALID:
                continue
            if (sample is not None and max(abs(sample[1]-dims)) <= 1.5
                    and np.max(abs(sample[2]-_GRID)) <= .12):
                samples.append(sample)
        if len(samples) < 5:
            return
        # 先核实一致性，再按纸幅距离选样，避免一张尺寸正好、印刷偏移的卷污染母版。
        source = Counter(s for s,_,_ in samples).most_common(1)[0][0]
        grids = [g for s,_,g in samples if s == source]
        median = np.median(grids, axis=0)
        # 两套等量错位版面不能取中间的虚构位置，以实际最接近中位数的一份作比对。
        reference = min(grids, key=lambda g: np.max(abs(g-median)*dims))
        near = [(mm,g) for s,mm,g in samples if s == source and np.max(abs(g-reference)*dims) <= 1.6]
        if len(near) < 5 or len(near)*2 <= len(samples):
            return
        # 有足够的近全幅扫描时，不让明显偏短的单张参与建立基准。
        full = [(mm,g) for mm,g in near if max(abs(mm-dims)) <= .5]
        if len(full) >= 5:
            near = full
        near.sort(key=lambda pair: np.linalg.norm(pair[0]-dims))
        selected = near[:10]
        mean = np.mean([mm for mm,_ in selected],axis=0)
        # 在各自实扫毫米坐标上求均值，再把平均宽高分别归一到设定纸幅。
        points = np.mean([g*mm for mm,g in selected],axis=0)/mean
        matrix = _fit(points)
        if np.max(abs(_map(matrix,_GRID)-points)*dims) > .65:
            return
        if coverage:
            covered = _map(matrix,np.asarray(coverage))
            if np.any(covered < 0) or np.any(covered > 1):
                return
        return dict(master, count=len(selected), mean_mm=mean.round(5).tolist(),
                    source_size=np.asarray(source).tolist(), projection=matrix.tolist())
    except _INVALID:
        return None


def master_projection(master, run, sheet, side, paper):
    """返回模板单位坐标到真实纸张单位坐标的 3×3 矩阵，手调、异常或不适用时返回 None。"""
    if not master:
        return
    try:
        if master['side'] != side or list(paper) != master['paper_mm'] or not 5 <= master['count'] <= 10:
            return
        sample = _sample(master,run,sheet)
        if sample is None:
            return
        source, mm, grid = sample
        if list(source) != master['source_size']:
            return
        matrix = np.asarray(master['projection'],dtype=float)
        predicted = _map(matrix,_GRID)
        # 单边裁切可平移整页，但两点间的实际印刷距离不应随之缩短。
        # 不推断裁切方向，仅要求实测位移落在裁切量能够解释的区间。
        delta = grid*mm - predicted*np.asarray(paper)
        change = mm-paper
        if (np.max(np.ptp(delta,axis=0)) > 1.9
                or np.any(delta < np.minimum(0,change)-1.8)
                or np.any(delta > np.maximum(0,change)+1.8)):
            return
        return matrix.tolist()
    except _INVALID:
        return None
