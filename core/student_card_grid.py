"""已填学生卡的局部几何复核，所有位置都要有本行图像证据。"""
import cv2
import numpy as np

from core.card_layout import _overlap_box
from core.marks import valid_box
from core.omr import _is_sample_group, rect, sort_bubble_groups


def _ordered(rows):
    by_group = {id(q['omr_boxes']): q for q in rows}
    groups = sort_bubble_groups([q['omr_boxes'] for q in rows])
    return [by_group[id(group)] for group in groups]


def _insert(rows, candidate):
    """只补缺行或替换同一行被涂痕截短的片段；不能覆盖邻栏的完整题。"""
    box = candidate['write_box']
    cells = candidate['omr_boxes']
    overlaps = [q for q in rows if _overlap_box(q['write_box'], box) > .25]
    for old in overlaps:
        if len(old['omr_boxes']) >= len(cells) or _overlap_box(old['write_box'], box) < .8:
            return
        if any(max(_overlap_box(c, slot) for slot in cells) < .55 for c in old['omr_boxes']):
            return
    for old in overlaps:
        rows.remove(old)
    rows.append(candidate)


def merge_rows(original, light):
    """以有原图证据的行作底，差分图只补充更完整的选项，不能抹去原图中独有的行。"""
    rows = list(original)
    for q in light:
        _insert(rows, q)
    return _ordered(rows)


def _frame(ink, box):
    """分别检验上下横边、左右竖边。整块涂黑、有字无框和单条横线都不算完整格。"""
    x, y, r, b = np.rint(box).astype(int)
    w, h = r-x, b-y
    dx, dy = max(2, round(.16*w)), max(2, round(.20*h))
    if min(w,h) < 7 or x < dx or y < dy or b+dy >= len(ink) or r+dx >= ink.shape[1]:
        return False, False
    center = ink[y+dy:b-dy,x+dx:r-dx]
    horizontal = [ink[t-dy:t+dy+1,x+dx:r-dx].mean(axis=1).max() for t in (y,b)]
    vertical = [ink[y+dy:b-dy,l-dx:l+dx+1].mean(axis=0).max() for l in (x,r)]
    edges = sum(f > .61 for f in horizontal + vertical)
    return edges == 4 and center.mean() < .45, edges >= 2 or center.mean() > .18


def _outer_ink(ink, edge, t, b, width):
    """在空心格外侧找窄竖边，排除实涂和字母。"""
    edge, t, b = np.rint([edge,t,b]).astype(int)
    window = max(2, round(.21*width))
    if edge-window < 0 or edge+window >= ink.shape[1]:
        return None
    strip = ink[t+(b-t)//4:b-(b-t)//4,edge-window:edge+window+1]
    xs = np.flatnonzero(strip.mean(axis=0) > .8)+edge-window
    if len(xs) and np.ptp(xs) <= .22*width:
        return xs


def _pair_cells(ink, cx, cy, width, height, *, align=False):
    """横排连格至少有一个空心印刷框，另一格要有框或实涂。"""
    cells = [[cx+i*width, cy-height/2, cx+(i+1)*width, cy+height/2] for i in (-1, 0)]
    if cx-width < 0 or cx+width >= ink.shape[1] or cy-height/2 < 0 or cy+height/2 >= len(ink):
        return
    full = [_frame(ink, c)[0] for c in cells]
    if not any(full):
        return
    for framed, cell in zip(full, cells):
        if not framed:
            x,y,r,b = np.rint(cell).astype(int)
            if ink[y:b,x:r].mean() < .45:
                return
    if align:
        # 组间距有少量误差，按未涂格远离分隔线的外边修正横坐标。
        edge = cells[0][0] if full[0] else cells[1][2]
        xs = _outer_ink(ink, edge, cells[0][1], cells[0][3], width)
        if xs is None:
            return
        return _pair_cells(ink, cx+xs.mean()-edge, cy, width, height)
    return cells


def _pair_anchor(ink, box, dims):
    x,y,r,b = np.array(box)*dims
    cx, cy, cw, ch = (x+r)/2, (y+b)/2, (r-x)/2, b-y
    if y >= .14*len(ink) and .8*ch < cw < 2.4*ch and _pair_cells(ink, cx, cy, cw, ch):
        return cx,cy,cw,ch


def _middle_pair(gray, ink, left, right, dims):
    x,y,w,h = left
    u,v,a,b = right
    if not (5.5*w < u-x < 19*w and abs(v-y) < .5*h+.03*(u-x)
            and .78 < a/w < 1.28 and .65 < b/h < 1.55):
        return
    # 中点只限定搜索范围。由空心格的窄外边定位，再核另一格的边框或实涂。
    cx, cy, cw, ch = (x+u)/2, (y+v)/2, (w+a)/2, (h+b)/2
    for shift in (0, -.12, .12, -.24, .24):
        pair = _pair_cells(ink, cx+shift*cw, cy, cw, ch, align=True)
        if not pair:
            continue
        # 不能从一组连续的多选项框中间截取两格。
        if any(_frame(ink, np.array(cell)+[dx,0,dx,0])[0]
               for cell,dx in zip(pair, (-cw,cw))):
            return
        cells = np.round(pair/dims, 6).tolist()
        if not _is_sample_group(gray, cells):
            return cells
        return


def middle_pair_boxes(gray, left_box, right_box):
    """从同排左右两组 A/B 的归一化 write_box 复核中间格。仅返回两格坐标或 None，不推断题号。"""
    if not valid_box(left_box) or not valid_box(right_box):
        return
    h, w = gray.shape
    dims = np.array([w,h,w,h])
    ink = gray < 210
    left = _pair_anchor(ink, left_box, dims)
    right = _pair_anchor(ink, right_box, dims)
    if left and right:
        return _middle_pair(gray, ink, left, right, dims)


def _insert_pair(rows, q, cells):
    box = rect(cells)
    cy = (box[1]+box[3])/2
    candidate = dict(q, omr_boxes=cells, bbox=box[:], write_box=box,
                     anchor=[cells[0][2],cy], ink_row_y=cy, layout_confirmed=False)
    candidate.pop('number_bbox', None)
    candidate.pop('_printed_number', None)
    _insert(rows, candidate)


def horizontal_pairs(gray, groups, rows):
    """同排两组可核对中间缺口，连续三组等距才探查端点。每组均需原图证据。"""
    h, w = gray.shape
    dims = np.array([w,h,w,h])
    if sum(len(q['omr_boxes']) == 2 for q in groups) < 2:
        return
    ink = gray < 210
    lines = []
    for q in sorted(groups, key=lambda row: row['write_box'][0]):
        if len(q['omr_boxes']) != 2:
            continue
        anchor = _pair_anchor(ink, q['write_box'], dims)
        if not anchor:
            continue
        cx, cy, cw, ch = anchor
        for line in lines:
            px,py,pw,ph,_ = line[-1]
            if (2.5*pw < cx-px < 19*pw and abs(py-cy) < .5*ph+.03*(cx-px)
                    and .78 < cw/pw < 1.28 and .55 < ch/ph < 1.82):
                break
        else:
            line = []
            lines.append(line)
        line.append((cx,cy,cw,ch,q))
    for line in lines:
        if len(line) < 2:
            continue
        for *_, q in line:
            _insert(rows, q)
        for left, right in zip(line, line[1:]):
            cells = _middle_pair(gray, ink, left[:4], right[:4], dims)
            if cells:
                _insert_pair(rows, left[4], cells)
        if len(line) < 3:
            continue
        for edge in (line[:3], line[-3:][::-1]):
            x,y,cw,ch,q = edge[0]
            mx = edge[1][0]
            u,v = edge[2][:2]
            if abs(mx-(x+u)/2) > .35*cw:
                continue
            cx, cy = x+(x-u)/2, y+(y-v)/2
            for shift in (0, -.12, .12):
                pair = _pair_cells(ink, cx+shift*cw, cy, cw, ch, align=True)
                if pair:
                    _insert_pair(rows, q, np.round(pair/dims, 6).tolist())
                    break
    rows[:] = _ordered(rows)


def _same_column(a, b):
    """允许进纸轻微倾斜，不把不同选项数或不同节距的栏放在一起。"""
    if a.shape != b.shape:
        return False
    widths = a[:, 2] - a[:, 0]
    heights = a[:, 3] - a[:, 1]
    shift = b[:, 0] - a[:, 0]
    return (abs(shift.mean()) < .65 * widths.mean() and np.ptp(shift) < .32 * widths.mean()
            and abs((b[:, 3]-b[:, 1]).mean() / heights.mean()-1) < .30)


def restore_rows(gray, detected):
    """由同栏印刷格给出待核位置，不依赖另一位学生恰好选了不同答案。"""
    h, w = gray.shape
    dims = np.array([w, h, w, h])
    columns = []
    for q in sorted(detected, key=lambda row: row['write_box'][1]):
        if len(q['omr_boxes']) < 3:
            continue
        cells = np.asarray(q['omr_boxes']) * dims
        for col in columns:
            if _same_column(col[-1][0], cells):
                col.append((cells, q))
                break
        else:
            columns.append([(cells, q)])
    ink = gray < 210
    rows = list(detected)
    for col in columns:
        if len(col) < 2:
            continue
        groups = np.array([item[0] for item in col])
        centers = groups[:, :, (1, 3)].mean(axis=(1,2))
        height = np.median(groups[:,:,3] - groups[:,:,1])
        steps = np.diff(centers)
        for i, step in enumerate(steps):
            if step < .95*height or step > 12*height:
                continue
            # 两侧有完整行时测中间；到栏首尾或更大空隙，仅按已有连续行步长探查一步。
            estimates = []
            if step > 1.95*height:
                estimates.append(.5)
            if len(col) >= 3 and np.count_nonzero(abs(steps-step) < .15*step) >= 2:
                if i == 0 or steps[i-1] > 1.6*step:
                    estimates.append(-1.)
                if i == len(steps)-1 or steps[i+1] > 1.6*step:
                    estimates.append(2.)
            for fraction in estimates:
                a, b = groups[i:i+2]
                # 只外推行中心的平移，防止相邻格宽的小误差在外推中放大。
                shift = np.mean((b-a).reshape(-1,2), axis=0)
                proposed = (a+b)/2 + (fraction-.5)*np.tile(shift,2)
                if proposed[0,1] < .10*h or np.any(proposed < 0) or np.any(proposed > dims):
                    continue
                frames = [_frame(ink, cell) for cell in proposed]
                if sum(full for full, _ in frames) < len(frames)-1:
                    continue
                # 内部缺格可由两侧完整边框限定，首尾必须还有原始印迹，防止三选题多出一格。
                if not frames[0][1] or not frames[-1][1]:
                    continue
                cells = np.round(proposed/dims, 6).tolist()
                box = rect(cells)
                cx, cy = (box[0]+box[2])/2, (box[1]+box[3])/2
                q = dict(col[i][1], omr_boxes=cells, bbox=box[:], write_box=box,
                         anchor=[cx,cy], ink_row_y=cy, layout_confirmed=False)
                q.pop('number_bbox', None)
                _insert(rows, q)
    return _ordered(rows) if rows != detected else detected


def _clear_joined_pair(rgb, original, ink, slot, other, bounds):
    """从未涂的邻格取真实横边、外边，清掉重涂的毛边，不复制邻格字母。"""
    x,y,r,b,index,_,dark,_ = slot
    l,t,u,v = other[:4]
    if (dark < .55 or other[6] >= .45 or not _frame(ink, other[:4])[0]
            or abs(t-y)+abs(v-b) > .45*(b-y)
            or abs((l-r) if index == 0 else (x-u)) > .09*(r-x)):
        return False
    left,top,right,bottom = bounds
    width = round((max(r,u)-min(x,l))/2)
    # 另一格的中段能量出上下边，远离共用分隔线的一侧能量出竖边。
    margin = max(2, round(.27*(u-l)))
    edge = u if index == 0 else l
    xs = _outer_ink(ink, edge, t, v, width)
    if xs is None:
        return False
    horizontal = ink[top:bottom,l+margin:u-margin].mean(axis=1) > .8
    ys = np.flatnonzero(horizontal)+top
    if (not len(ys) or not .65*(b-y) < np.ptp(ys) < 1.65*(b-y)
            or np.any(abs(ys-(t+v)/2) < .23*(v-t))):
        return False
    # 仅清理靠近共用边的少量溢出，不碰邻格中心。
    if index == 0:
        right = min(right, l+margin)
    else:
        left = max(left, u-margin)
    side = round(xs.mean()) + (1 if index else -1)*width
    outer = side + (1 if index else -1)*width
    if min(outer,side) < left or max(outer,side) >= right:
        return False
    # 溢出遇到空白即停止，不能越过空隙擦掉未识别的题号或横线。
    gaps = np.flatnonzero(~ink[top:bottom,left:right].any(axis=1))+top
    if np.any(gaps < ys[0]):
        top = gaps[gaps < ys[0]][-1]+1
    if np.any(gaps > ys[-1]):
        bottom = gaps[gaps > ys[-1]][0]
    gaps = np.flatnonzero(~ink[top:bottom,left:right].any(axis=0))+left
    if index == 0 and np.any(gaps < outer):
        left = gaps[gaps < outer][-1]+1
    if index == 1 and np.any(gaps > outer):
        right = gaps[gaps > outer][0]
    rgb[top:bottom,left:right] = 255
    x0,x1 = (max(left,outer-1),right-1) if index == 0 else (left,min(right-1,outer+1))
    rgb[ys,x0:x1+1] = np.median(original[ys,l+margin:u-margin],axis=1)[:,None,None]
    for pos in (side, outer):
        cols = np.clip(xs-round(xs.mean())+pos,left,right-1)
        rgb[ys[0]:ys[-1]+1,cols] = np.median(original[t:v,xs],axis=0)[:,None]
    return True


def clear_fills(rgb, light, questions):
    """在独立模板中弱化重涂和越界笔迹，不用一名学生的选项作判空底图。"""
    h, w = rgb.shape[:2]
    original = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    ink = original < 218
    slots = []
    siblings = {}
    for q in questions:
        cells = q.get('omr_boxes') or []
        start = len(slots)
        for index, cell in enumerate(cells):
            x,y,r,b = np.rint(np.array(cell)*[w,h,w,h]).astype(int)
            dx, dy = max(1, (r-x)//6), max(1, (b-y)//6)
            if min(r-x, b-y) < 7:
                continue
            dark = ink[y+dy:b-dy,x+dx:r-dx].mean()
            slots.append((x,y,r,b,index,len(cells),dark,cell))
        if len(cells) == len(slots)-start == 2:
            siblings[start], siblings[start+1] = slots[start+1], slots[start]

    # 读取修改之前的像素，避免将清理结果继续传到下一个格。
    clear = {s[:4] for s in slots if s[6] < .25 and _frame(ink, s[:4])[0]}
    protected = [np.rint(np.array(q[key])*[w,h,w,h]).astype(int)
                 for q in questions for key in ('number_bbox', 'write_box') if q.get(key)]
    for i_slot, slot in enumerate(slots):
        x,y,r,b,index,n,dark,cell = slot
        if dark < .32 or (n == 2 and dark < .45 and _frame(ink, slot[:4])[0]):
            continue
        cw, ch = r-x, b-y
        pad = max(1, round(min(cw,ch)*.12))
        i,j,u,v = np.rint(np.array(cell)*([light.shape[1],light.shape[0]]*2)).astype(int)
        if u <= i or v <= j:
            continue
        patch = cv2.resize(light[j:v,i:u], (cw,ch))
        center = patch[pad:-pad,pad:-pad]
        # 只清理贴框的溢出，限制在相邻题框和题号之外。
        halo = min(round(.55*ch), round(.34*cw))
        # 连格按邻题的内缘估宽时会略偏窄，给斜涂笔尖留出余量，仍受相邻题号和空白间隙限制。
        horizontal = round(.45*cw) if n == 2 else halo
        vertical = min(round(.8*ch), round(.48*cw)) if n == 2 else halo
        left, top = max(0,x-horizontal), max(0,y-vertical)
        right, bottom = min(w,r+horizontal), min(h,b+vertical)
        for ox,oy,ou,ov in protected:
            if ox < right and ou > left:
                if ov <= y: top = max(top,ov)
                if oy >= b: bottom = min(bottom,oy)
            if oy < bottom and ov > top:
                if ou <= x: left = max(left,ou)
                if ox >= r: right = min(right,ox)
        if i_slot in siblings and _clear_joined_pair(
                rgb, original, ink, slot, siblings[i_slot], (left,top,right,bottom)):
            continue
        left, top = max(left,x-halo), max(top,y-halo)
        right, bottom = min(right,r+halo), min(bottom,b+halo)
        # 单份或全班同选，用同栏同序、边缘没有其他涂痕的印刷格。
        # 连格在检测时可能取内缘，也可能取外缘，按中心平移而不拉伸框线。
        donors = [s for s in slots if s[4] == index and s[5] == n and abs(s[0]-x) < cw
                  and abs(s[2]-s[0]-cw) <= .22*cw and abs(s[3]-s[1]-ch) <= .24*ch
                  and abs(s[1]-y) > .6*ch]
        for donor in sorted(donors, key=lambda s: (s[:4] not in clear, abs(s[1]-y))):
            l,t,a,d,*_ = donor
            sx, sy = round((l+a-x-r)/2), round((t+d-y-b)/2)
            if min(left+sx,top+sy) < 0 or right+sx > w or bottom+sy > h:
                continue
            area = ink[top+sy:bottom+sy,left+sx:right+sx]
            if max(area[:,:pad].mean(), area[:,-pad:].mean(),
                   area[:pad,:].mean(), area[-pad:,:].mean()) > .32:
                continue
            rgb[top:bottom,left:right] = original[top+sy:bottom+sy,left+sx:right+sx,None]
            if donor[:4] not in clear:
                # 同栏其他题也填在同一序号时，仅保留未越界的外缘，不借用其内区。
                rgb[y+1:b-1,x+1:r-1] = 255
            break
        else:
            # 无同序未涂格时不抄其他字母，保留原框轮廓，抹去涂黑中心。
            rgb[y+pad:b-pad,x+pad:r-pad] = 255
        if (center < 218).mean() < .29:
            rgb[y+pad:b-pad,x+pad:r-pad] = center[:,:,None]
