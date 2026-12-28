"""仅弱化独立学生卡模板上的书写笔迹，不把样本图的内容回填到模板。"""
import cv2
import numpy as np

from core.marks import valid_box


_NEAR_BELOW = .017  # 紧邻作答框的原探查深度，占页高的比例。


def _rules(gray, width, height, span, variable):
    """提取长横边和长竖边。垂直于线的方向少量扩展以容忍进纸偏斜。"""
    dark = (gray < 232).astype(np.uint8)

    def lines(length, vertical):
        length = max(11, round(length) | 1)
        cross = np.ones((2*max(1,round(length*.015))+1,1), np.uint8)
        along = np.ones((1,length), np.uint8)
        cross = cross.T if vertical else cross
        near = cv2.dilate(dark, cross)
        opened = cv2.morphologyEx(near, cv2.MORPH_OPEN, along.T if vertical else along,
                                  borderType=cv2.BORDER_CONSTANT, borderValue=0)
        line = cv2.erode(opened, cross)
        # 仅这一份上的长划改线也会通过形态学筛选。按整段核对，不能在
        # 印刷线上按像素开洞，否则轻微配准误差就会使细横线断开。
        n, labels, stats, _ = cv2.connectedComponentsWithStats(line)
        vanished = np.zeros(n,dtype=bool)
        if variable is not None:
            changed = np.bincount(labels[variable], minlength=n)
            vanished = changed > .45*stats[:,cv2.CC_STAT_AREA]
            line[vanished[labels]] = 0
        # 倾斜的细线在开运算后两端有阶梯状缺口，只扩展这些线的保护带。
        for i,(x,y,w,h,_) in enumerate(stats[1:],1):
            if vanished[i]:
                continue
            band = labels[y:y+h,x:x+w] == i
            ys,xs = np.nonzero(band.T if vertical else band)
            extent = h if vertical else w
            if abs(np.mean(ys[xs < extent*.25])-np.mean(ys[xs > extent*.75])) > .55:
                margin = max(1,round(.0012*width))
                local = np.s_[max(0,y-margin):y+h+margin,max(0,x-margin):x+w+margin]
                line[local] |= cv2.dilate((labels[local] == i).astype(np.uint8),
                                          np.ones((2*margin+1,)*2,np.uint8))
        return line

    horizontal = lines(min(width*.052, span*.56), False)
    vertical = lines(height*.035, True)
    return horizontal, vertical


def _ruled_area(horizontal, vertical, box, height):
    """单份或同笔迹时，只信与作答框匹配的实际横线，不清空整块题框。"""
    x,y,r,b = box
    area = np.zeros_like(horizontal, dtype=bool)
    for left,top,w,h,_ in cv2.connectedComponentsWithStats(horizontal)[2][1:]:
        start, end = max(x,left), min(r,left+w)
        if end-start < .60*(r-x) or h > max(7,.012*height):
            continue
        # 横贯局部取样区的分栏线不足以证明它上方是填空，尤其是紧邻的印刷题干。
        if left == 0 and left+w == horizontal.shape[1] and x > 0 and r < horizontal.shape[1]:
            continue
        line = top+h//2
        if not y+min(.35*(b-y),.012*height) < line <= b+.005*height:
            continue
        # 大框底边并非作答横线，不能据此清掉框内固定文字。
        if b-y > .045*height:
            ends = vertical[max(0,line-round(.023*height)):line]
            if ends[:,left:left+5].any() and ends[:,left+w-5:left+w].any():
                continue
        # 题干、单位和前一行题目可能与本题同处一框。只取每条实线正上方的书写带。
        area[max(y,line-round(.028*height)):line, start:end] = True
    return area


def _variable(gray, light, bounds, size):
    """差分只提供删笔证据。取亮图中的文字、个人信息、涂痕均不可写回。"""
    l,t,u,v = bounds
    w,h = size
    sh,sw = light.shape
    a,b = int(l*sw/w), int(t*sh/h)
    c,d = int(np.ceil(u*sw/w)), int(np.ceil(v*sh/h))
    # 留少量配准余量，避免抗锯齿和不同分辨率把印刷笔画边缘误判为差分。
    near = cv2.erode(light[b:d,a:c], np.ones((3,3),np.uint8))
    bright = cv2.resize(near, (u-l,v-t))
    return (bright > 204) & (cv2.subtract(bright, gray) > 48)


def _strokes(gray, keep, ruled, variable, box, height):
    """按连通笔画处理，覆盖交叠答案的残笔和伸出书写框的笔锋。"""
    ink = ((gray < 220) & ~keep).astype(np.uint8)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(ink)
    area = stats[:,cv2.CC_STAT_AREA]
    xs,ys,ws,hs = stats[:,:4].T
    x,y,r,b = box
    on_line = np.bincount(labels[ruled],minlength=n)
    # 有印刷横线且主体在书写带中，允许单份以及多份完全同选同写。
    selected = on_line > .45*area
    if variable is not None:
        changed = np.bincount(labels[variable],minlength=n)
        # 差分可清理未触及横线的改写字，须有明显的消失证据。
        different = (changed >= 3) & (changed >= .19*area)
        # 远离横线的整词可能紧邻下一题印刷字。新增探查区只接受本列内、
        # 大部分墨迹在其他样本中消失的独立笔画，不能凭横线位置擦掉整行。
        below = (ys >= b) & (ys+hs >= b+round(_NEAR_BELOW*height))
        strong = (xs >= x) & (xs+ws <= r) & (changed >= .55*area)
        selected |= different & (~below | strong)
    selected[0] = False
    # 不删与长段印刷内容相连、延伸到局部取样范围之外的笔画。
    selected &= (xs > 0) & (ys > 0) & (xs+ws < gray.shape[1]) & (ys+hs < gray.shape[0])
    # 除了四角，还可能有紧贴答题区的实心定位块。
    blocks = (ws > .009*height) & (hs > .005*height) & (area > .9*ws*hs)
    selected &= ~blocks
    remove = selected[labels]
    # 横线本身被保护后，穿过横线的下半截已成为独立笔画，仅追踪邻近的短尾。
    gap = max(3,round(.006*height))
    above = cv2.dilate((remove & ruled).astype(np.uint8), np.ones((gap,2*gap+1),np.uint8),
                       anchor=(gap,gap-1))
    tails = np.bincount(labels[(above > 0) & ~ruled],minlength=n) > 0
    tails &= (ys >= b-.013*height) & (ys+hs <= b+.01*height) & (hs <= .013*height)
    tails &= (xs >= x) & (xs+ws <= r)
    tails &= ~blocks
    tails[0] = False
    remove |= tails[labels]
    # 只处理原始笔迹邻接的浅灰边缘，不覆盖周围底色和受保护的框线。
    return (cv2.dilate(remove.astype(np.uint8),np.ones((3,3),np.uint8)) > 0) & ~keep & (gray < 250)


def clean_writing(rgb, light, questions, count):
    """原位清理已做页眉遮挡和选项去涂的独立 RGB 模板，绝不修改取亮图和题目。"""
    h,w = rgb.shape[:2]
    boxes, protected = [], []
    dims = np.array([w,h,w,h])
    for q in questions:
        bubbles = q.get('omr_boxes') or []
        box = q.get('write_box')
        if not bubbles and valid_box(box):
            boxes.append(np.rint(np.asarray(box)*dims).astype(int))
        for rect in [q.get('number_bbox'),q.get('prompt_bbox'),*bubbles,box if bubbles else None]:
            if valid_box(rect):
                protected.append(np.rint(np.asarray(rect)*dims).astype(int))
    if not boxes:
        return
    gray = cv2.cvtColor(rgb,cv2.COLOR_RGB2GRAY)
    pad = max(1,round(.002*w))
    for x,y,r,b in boxes:
        if y < .10*h or r-x < 12 or b-y < 6 or b-y > .55*h:
            continue
        # 探查邻近的越界笔迹，但不进入页眉或沿纸边排列的定位块。
        l,u = max(round(.055*w),x-round(.033*w)), min(round(.945*w),r+round(.033*w))
        # 多份对齐时给框下独立改写词留出一行，避免在字腰截断连通域。
        depth = round(_NEAR_BELOW*h)
        if count > 1:
            depth = max(depth,min(b-y,round(.028*h)))
        t,v = max(round(.10*h),y-round(.022*h)), min(round(.96*h),b+depth)
        if l >= r or u <= x or v <= y:
            continue
        patch = gray[t:v,l:u]
        box = max(0,x-l), y-t, min(r,u)-l, min(b,v)-t
        variable = _variable(patch,light,(l,t,u,v),(w,h)) if count > 1 else None
        horizontal, vertical = _rules(patch,w,h,r-x,variable)
        keep = (horizontal | vertical).astype(bool)
        for px,py,pr,pb in protected:
            if px-pad < u and pr+pad > l and py-pad < v and pb+pad > t:
                keep[max(0,py-t-pad):pb-t+pad,max(0,px-l-pad):pr-l+pad] = True
        ruled = _ruled_area(horizontal,vertical,box,h)
        remove = _strokes(patch,keep,ruled,variable,box,h)
        rgb[t:v,l:u][remove] = 255
