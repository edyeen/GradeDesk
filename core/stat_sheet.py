"""Printable worksheet with answer key and project-wide statistics."""
from core.image_store import pdf_image_bytes
from dataclasses import dataclass
from math import isfinite
from pathlib import Path

import re
import cv2
import fitz
import numpy as np

from core.geometry import decode
from core.marks import valid_box
from core.print_geometry import prepare_print_pdf
from core.project_stats import band_name, percentage

MM=72/25.4
SAFE=6*MM
INK=(.12,.17,.23)
MUTED=(.30,.37,.43)
ANSWER_COLOR='#17458C'
RATE_COLOR='#B42323'
SUMMARY_COLOR='#202C3B'


@dataclass(frozen=True)
class ReportOptions:
    answers: bool = True
    rates: bool = True
    summary: bool = True
    answer_color: str = ANSWER_COLOR
    rate_color: str = RATE_COLOR
    corner: str = 'right'
    summary_color: str = SUMMARY_COLOR
    attendance: bool = False
    choices: bool = False

    def __post_init__(self):
        if not (self.answers or self.rates or self.summary or self.attendance or self.choices):
            raise ValueError('请至少勾选一项打印内容。')
        rgb(self.answer_color)
        rgb(self.rate_color)
        rgb(self.summary_color)
        if self.corner not in ('left','right'):
            raise ValueError('请选择左上角或右上角。')


def rgb(value):
    import re
    if not re.fullmatch('#[0-9a-fA-F]{6}',value):
        raise ValueError('颜色应为 #RRGGBB，例如 #17458C。')
    return tuple(int(value[i:i+2],16)/255 for i in (1,3,5))


def saved_rate_color(prefs):
    color=prefs.get('rate_color',RATE_COLOR)
    if not prefs.get('rate_color_schema') and color=='#146542':
        # The previous version saved its default green even if never edited.
        return RATE_COLOR
    return color


class Canvas:
    def __init__(self,page,font,image=None,frame=None,footer_height=0):
        self.page,self.font=page,font
        self.width,self.height=page.rect.width,page.rect.height
        self.bounds=fitz.Rect(SAFE,SAFE,self.width-SAFE,self.height-SAFE)
        self.frame=frame
        self.reserved=[]
        self.mask=None
        self.attendance_band=None
        if image is not None:
            gray=cv2.cvtColor(decode(image),cv2.COLOR_RGB2GRAY)
            # Flag faint strokes and dark lines, without considering pale scan shading ink.
            blur=cv2.GaussianBlur(gray,(0,0),4).astype(np.int16)
            self.ink=((gray<190)|((gray<239)&(blur-gray.astype(np.int16)>20))).astype(np.uint8)
            self.mask=cv2.dilate(self.ink,np.ones((3,3),np.uint8))
            self.integral=cv2.integral(self.mask)
            if footer_height:
                band=fitz.Rect(self.bounds.x0,self.bounds.y1-footer_height,self.bounds.x1,self.bounds.y1)
                bottom_limit=band.y0-16
                footer_clearance=fitz.Rect(band.x0,bottom_limit,band.x1,band.y1)
                if frame.y0>0 or not self.open(footer_clearance):
                    # Leave independent room for the page footer and attendance.
                    scale=(bottom_limit-frame.y0)/frame.height
                    x=frame.x0+(frame.width-frame.width*scale)/2
                    self.frame=fitz.Rect(x,frame.y0,x+frame.width*scale,bottom_limit)
                self.attendance_band=band
                self.reserved.append(footer_clearance)
            page.insert_image(self.frame,stream=pdf_image_bytes(image),keep_proportion=False)
        self.writers={}

    def rect(self,box):
        f=self.frame
        return fitz.Rect(f.x0+box[0]*f.width,f.y0+box[1]*f.height,
                         f.x0+box[2]*f.width,f.y0+box[3]*f.height)

    def fits(self,r,avoid=()):
        return self.bounds.contains(r) and not any(r.intersects(t) for t in (*self.reserved,*avoid))

    def open(self,r,avoid=()):
        if not self.fits(r,avoid):return False
        if self.mask is None:return True
        overlap=self.frame & r
        if overlap.is_empty:return True
        h,w=self.mask.shape
        f=self.frame
        x0,y0=int((overlap.x0-f.x0)*w/f.width),int((overlap.y0-f.y0)*h/f.height)
        x1,y1=min(w,int(np.ceil((overlap.x1-f.x0)*w/f.width))),min(h,int(np.ceil((overlap.y1-f.y0)*h/f.height)))
        k=self.integral
        return k[y1,x1]-k[y0,x1]-k[y1,x0]+k[y0,x0]==0

    def text(self,x,y,s,size,color=INK):
        if color not in self.writers:self.writers[color]=fitz.TextWriter(self.page.rect)
        self.writers[color].append((x,y),s,font=self.font,fontsize=size)

    def finish(self):
        for color,writer in self.writers.items():writer.write_text(self.page,color=color)

    def annotation(self,r,x,y,text,size,color):
        # Printed ink may lie underneath, but never obscure another annotation.
        if not self.open(r):
            self.page.draw_rect(r,color=None,fill=(1,1,1),fill_opacity=.76)
        self.text(x,y,text,size,color)
        self.reserved.append(r)

    def place_near(self,text,box,color,avoid,numbers,*,answer=False,inside=False):
        if not box:return False
        # Each question owns only its half of the gap in a shared row.
        left,right=self.bounds.x0,self.bounds.x1
        for b in avoid:
            if b.y0>=box.y1 or b.y1<=box.y0:continue
            if b.x1<=box.x0:left=max(left,(b.x1+box.x0)/2)
            if b.x0>=box.x1:right=min(right,(b.x0+box.x1)/2)
        cx,cy=(box.x0+box.x1)/2,(box.y0+box.y1)/2
        lane=min(right-left,max(box.width,36*MM))
        for size in (9,8,7):
            lines=[text]
            if answer and self.font.text_length(text,size)>lane-2:
                lines=wrap(text,self.font,size,lane-2,keep_numbers=True)
                if not lines or len(lines)>4:continue
            height=size*(self.font.ascender-self.font.descender)
            w=max(self.font.text_length(line,size) for line in lines)+2
            h=(height+1)*len(lines)
            if w>right-left:continue
            x=max(left,min(right-w,cx-w/2))
            if x>box.x1 or x+w<box.x0:continue
            # No searching along the margin or at a distant question number.
            sides=[(sx,cy-h/2) for sx in (box.x1+2,box.x0-w-2)
                   if sx>=self.bounds.x0+3*MM and sx+w<=self.bounds.x1-3*MM]
            vertical=[(x,box.y1+1),(x,box.y0-h-1)]
            trials=vertical+sides if answer else sides+vertical
            # On tightly stacked blanks, try the space beside the answer
            # inside this slot only after exhausting both neighbouring lines.
            if inside and size==7 and box.width>=w+4 and box.height>=h:
                starts=[r.x1+3 for r in self.reserved if box.intersects(r)]
                trials.extend((sx,cy-h/2) for sx in starts+[cx-w/2]
                              if box.x0+2<=sx and sx+w<=box.x1-2)
            for x,y in trials:
                if x<left or x+w>right+.001:continue
                r=fitz.Rect(x,y,x+w,y+h)
                if not self.fits(r,avoid) or any(r.intersects(n) for n in numbers):continue
                for j,line in enumerate(lines):
                    top=y+j*(height+1)
                    area=fitz.Rect(x,top,x+w,top+height+1)
                    self.annotation(area,x+1,top+.5+size*self.font.ascender,line,size,color)
                return True
        return False


def wrap(text,font,size,width,*,keep_numbers=False):
    if width<=0:return []
    text=' '.join(text.split())
    if not text:return []
    lines=[];line=''
    for word in text.split(' '):
        add=(line+' '+word).lstrip()
        if font.text_length(add,size)<=width:
            line=add;continue
        if line:lines.append(line)
        line=''
        if font.text_length(word,size)<=width:
            line=word;continue
        if keep_numbers and any(char.isdigit() for char in word):return []
        for char in word:
            if font.text_length(line+char,size)>width:
                if not line:return []
                lines.append(line);line=''
            line+=char
    if line:lines.append(line)
    return lines


def paper_size(source,template,fallback):
    for size in (source.get('pdf_mm'),template.get('pdf_mm'),fallback):
        if isinstance(size,(list,tuple)) and len(size)==2 and all(isinstance(v,(float,int)) and isfinite(v) and v>=50 for v in size):
            # Recover the exact original PDF box when that raster was made
            # from a PDF page. On scans use the stored physical paper size.
            return tuple(size)
    raise ValueError('无法识别空白卷纸张尺寸，请先设置图片原稿的纸型。')


def summary_box(corner,bounds,row=0):
    width=min(250,(bounds.width-12)/2)
    x=bounds.x0 if corner=='left' else bounds.x1-width
    top=bounds.y0+row*68
    return fitz.Rect(x,top,x+width,top+63)


def summary_positions(c, corner, count, avoid, *, compact=()):
    """卷头有文字时在同侧找连续留白。多班汇总一起移动，保持顺序及原卷大小。"""
    cards=[summary_box(corner,c.bounds,i) for i in range(count)]
    if not cards or c.frame.y0>0:
        return cards
    # 仅在卷首尝试。没有合适留白时保留教师指定角，不挤到题目中间或增加附页。
    room=min(100,int(c.height*.26-cards[-1].y1))
    for dy in range(0,room+1,2):
        positions=[r+(0,dy,0,dy) for r in cards]
        if all(c.open(r,avoid) for r in positions):
            return positions
    if compact:
        # 整题框之前常有教师的方法框。同侧收窄至实际文字宽度，保留原卷大小。
        required=0
        for stats in compact[:count]:
            title,average,progress,bands=_summary_labels(stats)
            required=max(required,c.font.text_length(title,10),c.font.text_length(average,9),
                         c.font.text_length(progress,8),*(4*c.font.text_length(s,8) for s in bands))
        width=required+14
        if width<cards[0].width:
            inset=cards[0].width-width
            shift=(inset,0,0,0) if corner=='right' else (0,0,-inset,0)
            narrow=[r+shift for r in cards]
            if all(c.fits(r,avoid) for r in narrow):
                return narrow
    return cards


def _summary_labels(stats):
    title=stats.get('name','全部批次')
    title='全卷汇总' if title=='全部批次' else title+'汇总'
    n=stats.get('max_score',len(stats['items']))
    avg='—' if stats['average'] is None else f'{stats["average"]:.2f}/{n:g}'
    return (title, f'平均正确率 {percentage(stats["mean_rate"])}    平均分 {avg}',
            f'整卷已审核 {stats["complete"]}/{stats["papers"]} 人    正确率分段（半对计 ½ 题）',
            [f'{band_name(key)}: {count}' for key,count in stats['bands']])


def summary_card(c,r,stats,color):
    title,average,progress,bands=_summary_labels(stats)
    while c.font.text_length(title,10)>r.width-12:title=title[:-2]+'…'
    c.text(r.x0+3,r.y0+9,title,10,color)
    c.text(r.x0+3,r.y0+20,average,9,color)
    c.text(r.x0+3,r.y0+30,progress,8,color)
    for i,band in enumerate(bands):
        c.text(r.x0+3+(i%4)*(r.width-12)/4,r.y0+41+(i//4)*9,band,8,color)
    c.reserved.append(r)


def base_image(template):
    from core.report_background import requires_review, needs_background
    if requires_review(template) and not needs_background(template):
        raise ValueError('底图由学生卷合成，请在新版第 5 步逐页预览确认，或选择同版空白稿。')
    if template.get('student_card_template') or (template.get('answer_mode') and not template.get('student_consensus')):
        raise ValueError('当前底图来自学生原卷，为避免公开学生作答，请先选择同一套空白试题作讲评底图。')
    if template.get('report_teacher_sheet'):
        clean=template.get('clean_reference')
        if clean:return clean
        raise ValueError('此项目以教师填答卷作模板。请先在本窗口选择同一套空白试题作底图。')
    # The student-reference path already warped the blank PDF onto the
    # template. It does not contain pixels from a student's filled sheet.
    return template.get('clean_reference') or template


def anchor(c,q,keys):
    return next((c.rect(q[k]) for k in keys if valid_box(q.get(k))),None)


def printed_line(c,box):
    """Find the printed rule inside the saved answer slot, not a nearby gap."""
    height,width=c.ink.shape
    frame=c.frame
    sx,sy=width/frame.width,height/frame.height
    x0=max(0,round((box.x0-frame.x0-2)*sx));x1=min(width,round((box.x1-frame.x0+2)*sx))
    y0=max(0,round((box.y0-frame.y0-2)*sy));y1=min(height,round((box.y1-frame.y0+3)*sy))
    region=c.ink[y0:y1,x0:x1]
    if min(region.shape)<3 or region.shape[1]<17:return None
    # An underline may be slightly tilted in a scan. Bridge small gaps
    # horizontally and support a few rows of tilt without promoting text.
    merged=cv2.morphologyEx(region,cv2.MORPH_CLOSE,np.ones((1,5),np.uint8))
    span=max(13,round(region.shape[1]*.19))
    strokes=cv2.morphologyEx(merged,cv2.MORPH_OPEN,np.ones((1,span),np.uint8))
    candidates=[]
    for shape in cv2.findContours(cv2.dilate(strokes,np.ones((3,1),np.uint8)),cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)[0]:
        x,y,w,h=cv2.boundingRect(shape)
        if w<max(13,.58*box.width*sx) or h>max(6,.090*w):continue
        if x<=1 and x+w>=region.shape[1]-1:continue  # bordering a table across the entire search
        baseline=frame.y0+(y0+y+h/2)/sy
        candidates.append((w-.30*abs(baseline-box.y1)*sx,baseline))
    return max(candidates)[1] if candidates else None


def place_answer(c,text,box,q,color,avoid=()):
    if not box:return False
    slot=box & c.bounds
    if slot.is_empty:return False
    is_choice=valid_box(q.get('choice_slot_box')) or (slot.width<60 and len(text.strip())==1
                                                       and text.strip().isalnum())
    wrap_answer=not (q.get('answer_slot') or is_choice) and slot.width>=72 and len(text.split())>1
    rule=printed_line(c,box) if not (q.get('answer_slot') or is_choice) else None
    # The first line must start in the answer slot. Further lines may use
    # the same horizontal lane only, and stop at the next occupied region.
    x1,x2=slot.x0+2,slot.x1-2
    below=min((b.y0 for b in avoid if b.y0>=box.y1-2 and b.x0<x2 and b.x1>x1),default=c.bounds.y1)
    for size in (10,9,8,7.5):
        if wrap_answer:
            lines=wrap(text,c.font,size,x2-x1,keep_numbers=True)
            if not lines or len(lines)>8:continue
        else:
            lines=[' '.join(text.split())]
            if c.font.text_length(lines[0],size)>x2-x1:continue
        if rule is not None:
            bases=[rule-2.5,rule-3.5,rule-4.5,rule-5.5]
        else:
            center=(slot.y0+slot.y1)/2+size*.25
            bases=[center,center+2,center-2]
            if not is_choice:bases.extend((center+4,slot.y1-2.5,slot.y0+size*.78))
        for base in bases:
            if not box.y0+1<=base<=box.y1+1:continue
            placed=[]
            for n,line in enumerate(lines):
                pitch=size*(c.font.ascender-c.font.descender)+1
                y=base if n==0 else max(base+pitch,(rule or box.y1)+size*c.font.ascender+2)+(n-1)*pitch
                w=c.font.text_length(line,size)
                if wrap_answer or not (is_choice or q.get('answer_slot')):
                    xs=[x1,x1+1,x1+2,x1+3]
                else:
                    mid=(x1+x2-w)/2
                    xs=[mid+i for i in (0,-2,2,-4,4,-6,6)]
                for x in xs:
                    if x<x1 or x+w>x2+.01:continue
                    r=fitz.Rect(x-.5,y-size*c.font.ascender,x+w+.5,y-size*c.font.descender)
                    if n and r.y1>below:continue
                    if c.fits(r,avoid):
                        placed.append((x,y,line,r));break
                else:break
            if len(placed)==len(lines):
                for x,y,line,r in placed:
                    c.annotation(r,x,y,line,size,color)
                return True
    return False


def _math_lines(text,font,size,width):
    """中文列式不依赖空格断行。小数、分数和连续数字保持完整。"""
    lines=[]
    while text:
        end=stop=0
        length=0
        for token in re.finditer(r'\d+(?:[./]\d+)*|.',text):
            length+=font.text_length(token[0],size)
            if length>width:break
            end=token.end()
            if token[0] in '；。，; =）)' and length>=width*.60:
                stop=end
        else:
            lines.append(text)
            break
        end=stop or end
        if not end:return []
        lines.append(text[:end].rstrip())
        text=text[end:].lstrip()
    return lines


def _problem_space(c,slot,w,h,avoid):
    """在整题区域按约 2 pt 步长找最少遮墨的位置，留白相同时优先题目右下方。"""
    if slot.width<w or slot.height<h:return None
    def positions(start,end,ideal):
        values=np.linspace(start,end,int(np.ceil((end-start)/2))+1)
        return values[np.argsort(abs(values-ideal))]
    x=positions(slot.x0,slot.x1-w,slot.x1-w-14)
    y=positions(slot.y0,slot.y1-h,slot.y0+.70*slot.height-h/2)
    height,width=c.mask.shape
    f=c.frame
    xx=(x-f.x0)*width/f.width
    yy=(y-f.y0)*height/f.height
    x0=xx.astype(int)
    x1=np.minimum(width,np.ceil(xx+w*width/f.width).astype(int))
    y0=yy.astype(int)[:,None]
    y1=np.minimum(height,np.ceil(yy+h*height/f.height).astype(int))[:,None]
    k=c.integral
    ink=k[y1,x1]-k[y0,x1]-k[y1,x0]+k[y0,x0]
    blocked=np.iinfo(ink.dtype).max
    for rect in avoid:
        ink[np.ix_((y<rect.y1)&(y+h>rect.y0),(x<rect.x1)&(x+w>rect.x0))]=blocked
    i,j=np.unravel_index(ink.argmin(),ink.shape)
    if ink[i,j]==blocked:return None
    return int(ink[i,j]),float(x[j]),float(y[i])


def place_problem(c,box,answer,rate,answer_color,rate_color,numbers):
    """应用题框含题干和示范步骤，答案与正确率共用一处留白，避免落入相邻方法框。"""
    slot=box & c.bounds & c.frame
    if slot.is_empty:return False
    avoid=[r for r in (*numbers,*c.reserved) if slot.intersects(r)]
    best=None
    for size in (10,9,8,7,6):
        if size<7 and best:break
        # 数学减号等字符可能使用更高的后备字形。
        pitch=size*max(1.5,c.font.ascender-c.font.descender)+1
        rate_size=min(size,9)
        rw=c.font.text_length(rate,rate_size) if rate else 0
        seen=set()
        for fraction in ((1,.8,.65,.52,.42,.33,.25) if answer else (1,)):
            width=slot.width*fraction-4
            lines=_math_lines(answer,c.font,size,width) if answer else []
            if answer and not lines:continue
            lengths=[c.font.text_length(s,size) for s in lines]
            # 同行排不下时允许正确率另起一行，答案不截短。
            for inline in ((True,False) if answer and rate else (False,)):
                w=max([rw,*lengths]+([lengths[-1]+8+rw] if inline else []))+4
                h=(len(lines)+int(bool(rate) and not inline))*pitch+2
                if (w,h) in seen:continue
                seen.add((w,h))
                pos=_problem_space(c,slot,w,h,avoid)
                if not pos:continue
                ink,x,y=pos
                if best is None or ink<best[0]:
                    best=(ink,x,y,w,h,lines,size,pitch,rw,rate_size)
                if not ink:break
            if best and not best[0]:break
        if best and not best[0]:break
    if not best:return False
    _,x,y,w,h,lines,size,pitch,rw,rate_size=best
    for i,line in enumerate(lines):
        top=y+1+i*pitch
        r=fitz.Rect(x+1,top,x+3+c.font.text_length(line,size),top+pitch)
        c.annotation(r,x+2,top+size*c.font.ascender,line,size,answer_color)
    if rate:
        top=y+h-1-pitch
        r=fitz.Rect(x+w-rw-3,top,x+w-1,top+pitch)
        c.annotation(r,r.x0+1,top+rate_size*c.font.ascender,rate,rate_size,rate_color)
    return True


def fill_card_answer(c,q,solution,color):
    import re
    boxes=q.get('omr_boxes') or []
    letters=re.sub(r'[ ,，、;；]+','',solution.upper())
    if not boxes or not re.fullmatch('[A-H]+',letters):
        return False
    indices={ord(ch)-65 for ch in letters}
    if any(i>=len(boxes) or not valid_box(boxes[i]) for i in indices):
        return False
    selected=[c.rect(boxes[i]) for i in indices]
    if not all(c.fits(r) for r in selected):return False
    for r in selected:
        dx,dy=r.width*.12,r.height*.14
        c.page.draw_rect(fitz.Rect(r.x0+dx,r.y0+dy,r.x1-dx,r.y1-dy),color=None,fill=color,overlay=True)
        c.reserved.append(r)
    return True


def report_slot(c,q):
    cells=[c.rect(b) for b in q.get('omr_boxes') or [] if valid_box(b)]
    if cells:
        group=fitz.Rect(cells[0])
        for cell in cells[1:]:group.include_rect(cell)
        return group
    return anchor(c,q,('choice_slot_box','write_box','bbox'))


def mapped_question(q,registration):
    if not registration:return q
    from core.print_geometry import physical_box
    return {**q,'option_boxes':{k:physical_box(b,registration) for k,b in (q.get('option_boxes') or {}).items() if valid_box(b)},
            'omr_boxes':[physical_box(b,registration) for b in q.get('omr_boxes') or []],
            **{key:physical_box(q.get(key),registration)
                   for key in ('choice_slot_box','write_box','bbox','number_bbox','prompt_bbox')}}


def item_name(q):
    group,label=q.get('group',''),q.get('label',q['id'])
    label=group if group.endswith(' '+label) else label if label.startswith(group) else group+' · '+label
    slot=q.get('slot_name','')
    return label+(' · '+slot if slot else '')


def _rate_label(item):
    if item['rate'] is None:return '待统计'
    return percentage(item['rate'])+('*' if item['pending'] else '')


def report_pdf(templates,stats,paper,opts,overrides=None,summaries=None):
    if not templates:raise ValueError('当前项目没有试题底图。')
    answer_color,rate_color,summary_color=rgb(opts.answer_color),rgb(opts.rate_color),rgb(opts.summary_color)
    fonts=fitz.Font('china-s')
    missing_choices=set()
    overflow=[];total_inline=0;sizes=[];extra={}
    summaries={opts.corner:[stats]} if summaries is None else summaries
    with fitz.open() as pdf:
        for side,template in enumerate(templates,1):
            source,registration=overrides[side-1] if overrides else (base_image(template),None)
            original=paper_size(source,template,paper);sizes.append(original)
            w,h=(v*MM for v in original)
            page=pdf.new_page(width=w,height=h)
            attendance=stats.get('attendance') if side==1 else None
            lines=attendance_lines(attendance,fonts,w-2*SAFE-4) if attendance else []
            footer_height=6+sum(size+3 for _,size,_ in lines) if lines else 0
            if footer_height>h*.48:
                raise ValueError('未交名单无法在纸张正面底部清晰排完，请按班级分别导出讲评卷。')
            frame=page.rect
            if opts.summary and side==1 and (lines or source.get("report_only")) and any(summaries.values()):
                rows=min(max(len(groups) for groups in summaries.values()),max(1,int(h*.26)//68))
                top=SAFE+68*rows
                inset=w*top/h/2
                frame=fitz.Rect(inset,top,w-inset,h)
            c=Canvas(page,fonts,source,frame,footer_height)
            samples=[{**i,'question':mapped_question(i['question'],registration)}
                     for i in stats['items'] if i['question']['page']==side]
            slots={i['ordinal']:report_slot(c,i['question']) for i in samples}
            numbers=[c.rect(i['question']['number_bbox']) for i in samples if valid_box(i['question'].get('number_bbox'))]
            problems={i['ordinal'] for i in samples if i['question'].get('layout_source')=='math_problem'
                      and not i['question'].get('omr_boxes')}
            if opts.summary and side==1:
                max_rows=max(1,int(h*.26)//68)
                avoid=numbers+[r for r in slots.values() if r]
                for it in samples:
                    q=it['question']
                    if valid_box(q.get('prompt_bbox')):
                        avoid.append(c.rect(q['prompt_bbox']))
                    if isinstance(q.get('option_boxes'),dict):
                        avoid.extend(c.rect(b) for b in q['option_boxes'].values() if valid_box(b))
                for corner in ('left','right'):
                    groups=summaries.get(corner,[])
                    positions=summary_positions(c,corner,min(len(groups),max_rows),avoid,
                                                compact=groups if problems else ())
                    for pos,group in zip(positions,groups):
                        summary_card(c,pos,group,summary_color)
                    extra[corner]=groups[max_rows:]
            left={}
            solved=set()
            # Reserve answers before rates so a percentage never displaces a solution.
            for kind,enabled in (('answer',opts.answers),('rate',opts.rates)):
                if not enabled:continue
                for i in samples:
                    q=i['question']; key=i['ordinal']; box=slots[key]
                    if key in solved:continue
                    target=box or anchor(c,q,('number_bbox','prompt_bbox'))
                    exclude=[b for k,b in slots.items() if k!=key and b and not (box and box.intersects(b))]
                    eligible=kind=='answer' and q.get('confirmed') and not q.get('needs_context') and (q.get('answer') or '').strip()
                    if box and key in problems and (kind=='answer' or not opts.answers):
                        answer=(' '.join(q['answer'].split()) if eligible else '未确认') if opts.answers else ''
                        rate=_rate_label(i) if opts.rates else ''
                        # 极长参考先试本框，确实放不下才借上下各一行，不能侵入相邻题框。
                        if (place_problem(c,box,answer,rate,answer_color,rate_color,numbers)
                                or place_problem(c,box+(0,-15,0,15),answer,rate,answer_color,rate_color,numbers+exclude)):
                            solved.add(key)
                            total_inline+=int(opts.answers)+int(opts.rates)
                            continue
                    if kind=='answer':
                        value='未确认'
                        if eligible:
                            from core.spelling import printed_initial_suffix
                            value=printed_initial_suffix(q,q['answer']) or q['answer']
                            value=' '.join(value.split())
                        placed=eligible and (fill_card_answer(c,q,value,answer_color) if q.get('omr_boxes')
                                             else place_answer(c,value,box,q,answer_color,exclude))
                        if not placed:
                            placed=c.place_near(value,target,answer_color,exclude,numbers,answer=True)
                    else:
                        value=_rate_label(i)
                        placed=c.place_near(value,target,rate_color,exclude,numbers,
                                            inside=bool(box and not q.get('omr_boxes') and valid_box(q.get('write_box'))))
                    if placed:total_inline+=1
                    elif key in problems:
                        raise ValueError(f'第 {side} 页第 {q.get("label") or key} 题在原页无法完整排下，请核对题框或分开导出答案和正确率。')
                    else:left.setdefault(key,{})[kind]=value
            overflow.extend((i,left[i['ordinal']]) for i in samples if i['ordinal'] in left)
            if opts.choices:
                from core.choice_stats import locate_options,shared_picture_bank
                previous=[i for i in stats['items'] if i['question']['page']==side-1]
                bank,shared=shared_picture_bank(source,previous,samples)
                if bank and draw_picture_counts(c,bank,shared,rate_color):
                    missing_choices.difference_update(i['question']['id'] for i in bank)
                positions=locate_options(source,samples)
                # Print only counts attached to actual choices. Blank / ambiguous
                # responses are still in the statistics, never another printed page.
                avoid=numbers+[c.rect(b) for boxes in positions.values() for b in boxes.values()]
                for item in samples:
                    if not item.get('choice_counts'):continue
                    qid=item['question']['id']
                    if not draw_counts(c,item,positions.get(qid,{}),rate_color,avoid):
                        missing_choices.add(qid)
            footer=f'第 {side}/{len(templates)} 页'
            if opts.rates and (stats.get('name','全部批次')!='全部批次' or (opts.summary and any(
                    group.get('name','全部批次')!='全部批次' for groups in summaries.values() for group in groups))):
                label=stats.get('name','全部批次')
                while fonts.text_length(label,8)>120:label=label[:-2]+'…'
                footer+='    逐题正确率：'+label
            if opts.rates and stats['pending']:footer+='    * 部分已审核；正确率以该题已审核人数为分母'
            if left:footer+='    部分题目见末尾附表'
            footer_y=c.attendance_band.y0-4 if c.attendance_band else c.bounds.y1
            footer_box=fitz.Rect(SAFE,footer_y-8,SAFE+fonts.text_length(footer,8)+1,footer_y)
            if c.attendance_band or c.open(footer_box):c.text(SAFE,footer_y-1,footer,8,MUTED)
            if lines:render_attendance(c,lines)
            c.finish()
        if overflow:
            render_appendix(pdf,fonts,sizes[0],overflow,answer_color,rate_color)
        if any(extra.values()):
            w,h=(v*MM for v in sizes[0])
            count=max(map(len,extra.values()))
            rows=max(1,int(h-2*SAFE-26)//68)
            for first in range(0,count,rows):
                c=Canvas(pdf.new_page(width=w,height=h),fonts)
                c.text(SAFE,SAFE+13,'其他批次汇总',13,summary_color)
                bounds=fitz.Rect(SAFE,SAFE+24,w-SAFE,h-SAFE)
                for corner,groups in extra.items():
                    for row,group in enumerate(groups[first:first+rows]):
                        summary_card(c,summary_box(corner,bounds,row),group,summary_color)
                c.finish()
        if opts.choices and not any(i.get('choice_counts') for i in stats['items']):
            raise ValueError('未找到选择题，请取消「在每个选项前打印选择人数」后导出。')
        same=all(max(abs(a-b) for a,b in zip(sizes[0],size))<.05 for size in sizes)
        if same:prepare_print_pdf(pdf,sizes[0])
        else:pdf.xref_set_key(pdf.pdf_catalog(),'ViewerPreferences','<< /PrintScaling /None >>')
        # Use MuPDF's built-in subsetter, which does not require fontTools.
        # If optional compaction fails, leave the full font embedded.
        try:
            pdf.subset_fonts()
        except (fitz.mupdf.FzErrorBase, RuntimeError, ValueError):
            pass
        return pdf.tobytes(deflate=True,garbage=3),dict(pages=len(pdf),choice_fallback=0,choice_skipped=len(missing_choices),appendix=len(overflow),inline=total_inline,
                                                         paper=sizes[0] if same else None)


def draw_picture_counts(c,bank,boxes,color):
    rows=[]
    for item in bank:
        match=re.search(r'(\d+)$',item['question'].get('label',''))
        if not match:return False
        rows.append((match[1],item['choice_counts']))
    if len({n for n,_ in rows})!=len(rows):return False
    labels=[]
    for key,box in boxes.items():
        r=c.rect(box)
        for n,(index,counts) in enumerate(rows):
            label=f'{index}·{counts[key]}人'
            size=7.5
            x=r.x0-2-c.font.text_length(label,size)
            y=r.y0+size+10*n
            area=fitz.Rect(x,y-size,r.x0-2,y+2)
            if not c.open(area,[a for a,*_ in labels]):return False
            labels.append((area,x,y,label,size))
    for area,x,y,label,size in labels:
        c.text(x,y,label,size,color)
        c.reserved.append(area)
    return True


def draw_counts(c,item,boxes,color,avoid=()):
    from core.marks import valid_box
    if not boxes or not all(valid_box(b) for b in boxes.values()):return False
    rects={k:c.rect(b) for k,b in boxes.items()}
    labels=[]
    obstacles=[*avoid,*rects.values()]
    for k,r in rects.items():
        text=f"{item['choice_counts'][k]}人"
        # Card cells are usually contiguous. Keep each number centered over
        # its own cell. Ordinary choices prefer the space before the letter.
        above=min(7,max(5,r.width/c.font.text_length(text,1)))
        trials=[(True,above),(True,5),(False,6)] if item['question'].get('omr_boxes') else [
            (False,8),(True,7),(False,6),(True,6),(True,5)]
        for top,size in trials:
            width=c.font.text_length(text,size)
            x=(r.x0+r.x1-width)/2 if top else r.x0-width-2
            y=(r.y0-1+size*c.font.descender if top else
               (r.y0+r.y1+size*(c.font.ascender-c.font.descender))/2)
            area=fitz.Rect(x,y-size*c.font.ascender,x+width,y-size*c.font.descender)
            if not c.fits(area,obstacles):continue
            labels.append((area,x,y,text,size))
            obstacles.append(area)
            break
        else:return False
    for area,x,y,text,size in labels:
        c.text(x,y,text,size,color)
        c.reserved.append(area)
    return True


def render_choices(pdf,font,paper,stats,color):
    """Standalone distribution table, never appended to a worksheet."""
    items=[i for i in stats['items'] if i.get('choice_counts')]
    if not items:raise ValueError('未找到选择题，请取消「在每个选项前打印选择人数」后导出。')
    w,h=(v*MM for v in paper)
    y=h
    c=None
    for item in items:
        counts=item['choice_counts']
        lines=wrap('    '.join(f'{k} {v}人' for k,v in counts.items())+f"    待核对 {item['pending']}人",font,10,w-2*SAFE)
        if y+32+16*len(lines)>h-SAFE:
            if c:c.finish()
            c=Canvas(pdf.new_page(width=w,height=h),font)
            c.text(SAFE,SAFE+15,'选择题 · 选项人数',15,color)
            c.text(SAFE,SAFE+34,'仅统计已核对作答。多选按选项分别计数，不明表示无法确定所选项。',8)
            y=SAFE+60
        q=item['question']
        title=f"第{q['page']}面   {item_name(q)}"
        c.text(SAFE,y,wrap(title,font,10,w-2*SAFE)[0],10,color)
        y+=16
        for line in lines:
            c.text(SAFE,y,line,10)
            y+=16
        y+=10
    c.finish()


def attendance_lines(attendance,font,width):
    def names(students):
        return '、'.join(f"{s['number']} {s['name']}" if s.get('number') else s['name'] for s in students)

    lines=[]
    def add(text,size,color):
        lines.extend((line,size,color) for line in wrap(text,font,size,width))
    for group in attendance['classes']:
        name=group['name']
        if group.get('roster_unavailable'):
            add(f'{name} · 本机缺少花名册，未交情况无法确认。',8,MUTED)
            continue
        absent=group['absent'];unknown=group['unconfirmed']
        add(f"{name} · 确认未交（{len(absent)} 人）  "+(names(absent) if absent else '无'),8.5,INK)
        if unknown:
            add(f"提交状态待确认（{len(unknown)} 人）  "+names(unknown),8,MUTED)
    return lines


def render_attendance(canvas,lines):
    band=canvas.attendance_band
    y=band.y0+4
    canvas.page.draw_line((band.x0,y-2),(band.x1,y-2),color=(.78,.82,.85),width=.45)
    for text,size,color in lines:
        canvas.text(band.x0+2,y+size,text,size,color)
        y+=size+3


def render_appendix(pdf,font,paper,items,answer_color,rate_color):
    w,h=[v*MM for v in paper]
    def new(continued):
        c=Canvas(pdf.new_page(width=w,height=h),font)
        c.text(SAFE,SAFE+17,'答案与正确率附表' + ('（续）' if continued else ''),15)
        c.text(SAFE,SAFE+34,'卷面空间不足的项目列在这里，按原卷页码和题号查阅。',9,MUTED)
        return c,SAFE+47
    c,y=new(False)
    for i,missing in items:
        q=i['question']
        width=c.bounds.width-14
        heading=f'第 {q["page"]} 页 · '+item_name(q)
        lines=[(line,INK,9) for line in wrap(heading,font,9,width)]
        if 'answer' in missing:
            lines.extend((line,answer_color,10) for line in wrap('标准答案：'+missing['answer'],font,10,width))
        if 'rate' in missing:
            lines.append((f'正确率：{missing["rate"]}    已审核 {i["reviewed"]} 人，待完成 {i["pending"]} 人',rate_color,10))
        if y+len(lines)*13+10>h-SAFE and y>SAFE+47:
            c.finish();c,y=new(True)
        for line,color,size in lines:
            if y+16>h-SAFE:
                c.finish();c,y=new(True)
                c.text(SAFE+7,y+9,heading+'（续）',9);y+=15
            c.text(SAFE+7,y+11,line,size,color);y+=13
        c.page.draw_line((SAFE,y+3),(w-SAFE,y+3),color=(.83,.86,.89),width=.45)
        y+=10
    c.finish()


def blank_overrides(templates,path,items=()):
    """Use a separate blank PDF for the report without touching saved results."""
    from core.engine import load_pages
    from core.pdf_reference import fit_reference
    from core.scan_alignment import check_coverage
    pages=load_pages(str(path))
    if Path(path).suffix.lower()!='.pdf' and len(pages)==1:
        from PIL import Image
        with Image.open(path) as image:
            dpi=image.info.get('dpi')
            if isinstance(dpi,(list,tuple)) and len(dpi)==2 and all(isinstance(v,(float,int)) and 72<=v<=1200 for v in dpi):
                mm=tuple(px*25.4/d for px,d in zip(image.size,dpi))
                if all(100<=v<=500 for v in mm):pages[0]['pdf_mm']=mm
    if len(pages)!=len(templates):raise ValueError('所选空白稿页数与当前试题不一致。')
    result=[]
    for n,(template,blank) in enumerate(zip(templates,pages),1):
        try:
            _,reg,_=fit_reference(template,blank)
            check_coverage(template,template,reg,[i['question'] for i in items if i['question']['page']==n])
            result.append(({**blank,'report_only':True},reg))
        except (ValueError,cv2.error) as exc:
            raise ValueError(f'第 {n} 页未与本项目试题对齐，请选择同版空白稿。') from exc
    return result


def write_report(path,templates,stats,paper,opts,blank_path=None,summaries=None,*,prepared=None):
    overrides=blank_overrides(templates,blank_path,stats['items']) if blank_path else prepared
    output,details=report_pdf(templates,stats,paper,opts,overrides,summaries)
    Path(path).write_bytes(output)
    return details
