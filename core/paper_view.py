"""A read-only view of registered pages in physical paper coordinates.

The stored image, question boxes and teacher edits remain in their original
space. One request uses the same batch sample for every sheet on a given side,
even when printing just one sheet or in reverse order.
"""
import cv2
import numpy as np

from core.batch_paper import batch_master, master_projection, registered_projection
from core.geometry import decode
from core.marks import valid_box
from core.print_reframe import print_frames, project_point, sheet_projection


class PaperViews:
    def __init__(self, project, paper):
        self.project = project
        self.paper = paper
        self.masters = {}

    def plane(self, run, side):
        key = str(side)
        if (not run.get('review_pages', {}).get(key) or run.get('coordinate_space') != 'template'
                or run.get('revision') != self.project.get('revision')):
            return None
        sheet = self.project['submissions'][run['submission']]
        bid = sheet.get('batch_id')
        reg = run.get('registrations', {}).get(key, {})
        if (not bid or not reg.get('accepted') or not reg.get('alignment_checked')
                or reg.get('print_frame') or sheet.get('id') in print_frames(self.project,bid,side)):
            return None
        if (bid,side) not in self.masters:
            self.masters[bid,side] = batch_master(self.project,bid,side,self.paper)
        master = self.masters[bid,side]
        return (master_projection(master,run,sheet,side,self.paper)
                or registered_projection(self.project,master,run,sheet,side,self.paper))

    def planes(self, run):
        if not run.get('registrations'):
            return {}
        sub = self.project['submissions'][run['submission']]
        return {str(side): p for side in sub.get('mapping', []) if (p := self.plane(run,side))}

    def summary(self, bid, side):
        m = self.masters.get((bid,side))
        if not m:
            return '已按卷面印刷位置对齐'
        w,h = m['mean_mm']
        return (f"同版 {m['count']} 张均值 {w:.2f} × {h:.2f} mm"
                f" → {self.paper[0]:g} × {self.paper[1]:g} mm")

    def warning(self, run, planes):
        """Surface unresolved paper placement before the teacher starts printing."""
        if not run or run.get('coordinate_space') != 'template':
            return ''
        sheet = self.project['submissions'][run['submission']]
        templates = self.project.get('blank', [])
        if sheet.get('excluded') or sheet.get('teacher_scored'):
            return ''
        for side,scan in zip(sheet.get('mapping',[]), sheet.get('pages',[])):
            if str(side) in planes or not 1 <= side <= len(templates):
                continue
            template = templates[side-1]
            frame = print_frames(self.project,sheet.get('batch_id'),side).get(sheet.get('id'))
            if not frame and not (isinstance(scan,dict) and (scan.get('pdf_mm') or scan.get('scan_mm')
                                                            or scan.get('scan_policy'))):
                continue
            try:
                sheet_projection(template,run,sheet,side,self.paper,self.project.get('card_mode'),frame)
            except (ValueError,KeyError,IndexError,TypeError) as exc:
                return f'第 {side} 面套印需核对 · {exc}'
        return ''


def paper_pixels(page, paper, matrix):
    """Map the already registered image and its overlaid marks together."""
    rgb = decode(page)
    h,w = rgb.shape[:2]
    scale = min(w/paper[0],h/paper[1])
    u,v = max(1, round(scale*paper[0])), max(1, round(scale*paper[1]))
    warp = np.diag([u,v,1.]) @ matrix @ np.diag([1./w,1./h,1.])
    if (u,v) == (w,h) and np.allclose(warp,np.eye(3),atol=1e-7):
        return rgb
    return cv2.warpPerspective(rgb,warp,(u,v),borderValue=(255,255,255))


def _bounds(box, matrix):
    x,y,u,v = box
    points = [project_point(a,b,matrix) for a in (x,u) for b in (y,v)]
    xs,ys = zip(*points)
    return [min(xs),min(ys),max(xs),max(ys)]


def present(item, planes):
    """Convert only the detached response. Symbol paths use mm, other boxes are relative."""
    matrix = planes.get(str(item['page']))
    if matrix is None:
        return item
    for key in ('mark_box','target_box','crop_rect'):
        if valid_box(item.get(key)):
            item[key] = [min(1.,max(0.,x)) for x in _bounds(item[key],matrix)]
    symbol = item.get('symbol')
    if symbol:
        w,h = symbol['paper']
        def stroke(x,y):
            a,b = project_point(x/w,y/h,matrix)
            return [a*w,b*h]
        symbol['box'] = _bounds(symbol['box'],matrix)
        if symbol.get('boxes'):
            symbol['boxes'] = [_bounds(b,matrix) for b in symbol['boxes']]
        symbol['paths'] = [[stroke(*p) for p in path] for path in symbol['paths']]
    return item


def original_box(box, matrix):
    """Invert a drag by its centre and axis lengths. Avoid growing the box at every drag."""
    if matrix is None or not valid_box(box):
        return box
    inverse = np.linalg.inv(matrix)
    x,y,u,v = box
    cx,cy = (x+u)/2,(y+v)/2
    a,b = project_point(cx,cy,inverse)
    dx = abs(project_point(u,cy,inverse)[0]-project_point(x,cy,inverse)[0])/2
    dy = abs(project_point(cx,v,inverse)[1]-project_point(cx,y,inverse)[1])/2
    return [float(n) for n in (a-dx,b-dy,a+dx,b+dy)]
