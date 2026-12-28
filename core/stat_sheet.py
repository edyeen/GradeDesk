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

    def open(self,r,avoid=()):
        if not self.bounds.contains(r) or any(r.intersects(t) for t in (*self.reserved,*avoid)):
            return False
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

    def place_rate(self,text,anchor,color,*,avoid=(),margin=False,same_row=False):
        if not anchor:return False
        limit=self.bounds.width
        for size in (9,8):
            w=self.font.text_length(text,size)+4
            h=size+1.6
            if w>limit:continue
            y=(anchor.y0+anchor.y1-h)/2
            trials=[(anchor.x1+3,y),(anchor.x1-w-1,y),(anchor.x0-w-3,y)]
            if not same_row:
                trials.extend(((anchor.x1-w,anchor.y0-h-1),(anchor.x0+1,anchor.y0-h-1),(anchor.x1-w,anchor.y1+1)))
            if margin:
                for shift in (7,12,18,25,33,42):
                    trials.extend(((anchor.x1+shift,y),(anchor.x0-w-shift,y)))
            if margin:
                edges=[self.bounds.x0,self.bounds.x1-w]
                if anchor.x0+anchor.x1>self.width:edges.reverse()
                trials.extend((edge,y) for edge in edges)
            for x,y in trials:
                x=max(self.bounds.x0,min(self.bounds.x1-w,x))
                r=fitz.Rect(x,y,x+w,y+h)
                if self.open(r,avoid):
                    self.text(x+2,y+size*.82,text,size,color)
                    self.reserved.append(r)
                    return True
        return False


def wrap(text,font,size,width):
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


def summary_card(c,r,stats,color):
    title=stats.get('name','全部批次')
    title='全卷汇总' if title=='全部批次' else title+'汇总'
    while c.font.text_length(title,10)>r.width-12:title=title[:-2]+'…'
    c.text(r.x0+3,r.y0+9,title,10,color)
    n=len(stats['items'])
    avg='—' if stats['average'] is None else f'{stats["average"]:.2f}/{n}'
    c.text(r.x0+3,r.y0+20,f'平均正确率 {percentage(stats["mean_rate"])}    平均分 {avg}',9,color)
    c.text(r.x0+3,r.y0+30,f'整卷已审核 {stats["complete"]}/{stats["papers"]} 人    分段人数（半对计 ½ 分）',8,color)
    for i,(key,count) in enumerate(stats['bands']):
        c.text(r.x0+3+(i%4)*(r.width-12)/4,r.y0+41+(i//4)*9,
               f'{band_name(key)}: {count}',8,color)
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
            lines=wrap(text,c.font,size,x2-x1)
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
                y=base if n==0 else max(base+size+2.7,(rule or box.y1)+size*.80+3)+(n-1)*(size+2.7)
                w=c.font.text_length(line,size)
                if wrap_answer or not (is_choice or q.get('answer_slot')):
                    xs=[x1,x1+1,x1+2,x1+3]
                else:
                    mid=(x1+x2-w)/2
                    xs=[mid+i for i in (0,-2,2,-4,4,-6,6)]
                for x in xs:
                    if x<x1 or x+w>x2+.01:continue
                    r=fitz.Rect(x-.5,y-size*.80,x+w+.5,y+size*.20)
                    if n and (r.y1>below or not c.open(fitz.Rect(x1-.5,r.y0,x2+.5,r.y1),avoid)):
                        continue
                    if c.open(r,avoid):
                        placed.append((x,y,line,r));break
                else:break
            if len(placed)==len(lines):
                for x,y,line,r in placed:
                    c.text(x,y,line,size,color);c.reserved.append(r)
                return True
    return False


def fill_card_answer(c,q,solution,color):
    import re
    boxes=q.get('omr_boxes') or []
    letters=re.sub(r'[ ,，、;；]+','',solution.upper())
    if not boxes or not re.fullmatch('[A-H]+',letters):
        return False
    indices={ord(ch)-65 for ch in letters}
    if any(i>=len(boxes) or not valid_box(boxes[i]) for i in indices):
        return False
    for i in indices:
        r=c.rect(boxes[i])
        dx,dy=r.width*.12,r.height*.14
        c.page.draw_rect(fitz.Rect(r.x0+dx,r.y0+dy,r.x1-dx,r.y1-dy),color=None,fill=color,overlay=True)
    return True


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


def report_pdf(templates,stats,paper,opts,overrides=None,summaries=None):
    if not templates:raise ValueError('当前项目没有试题底图。')
    answer_color,rate_color,summary_color=rgb(opts.answer_color),rgb(opts.rate_color),rgb(opts.summary_color)
    fonts=fitz.Font('china-s')
    missing_choices=[]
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
            if opts.summary and side==1:
                max_rows=max(1,int(h*.26)//68)
                for corner in ('left','right'):
                    groups=summaries.get(corner,[])
                    for row,group in enumerate(groups[:max_rows]):
                        summary_card(c,summary_box(corner,c.bounds,row),group,summary_color)
                    extra[corner]=groups[max_rows:]
            samples=[{**i,'question':mapped_question(i['question'],registration)}
                     for i in stats['items'] if i['question']['page']==side]
            slots={i['ordinal']:anchor(c,i['question'],('choice_slot_box','write_box','bbox')) for i in samples}
            left={}
            for i in samples:
                q=i['question']; key=i['ordinal']; box=slots[key]
                eligible=q.get('confirmed') and not q.get('needs_context') and (q.get('answer') or '').strip()
                solution=q['answer'] if eligible else '未确认'
                if opts.answers:
                    if eligible:
                        from core.spelling import printed_initial_suffix
                        solution=printed_initial_suffix(q,solution) or solution
                    exclude=[b for k,b in slots.items() if k!=key and b and not (box and box.intersects(b))]
                    if eligible and (fill_card_answer(c,q,solution,answer_color) or
                                     place_answer(c,solution,box,q,answer_color,exclude)):
                        total_inline+=1
                    elif box and eligible and len(solution)<=48:
                        # A faint rule or a speck inside the answer slot can reject all placements.
                        # Reserve a short answer before attempting rates so they never cover it.
                        baseline=printed_line(c,box) if len(solution)>1 else None
                        size=min(9,(box.width-1)/max(.1,fonts.text_length(solution,1)))
                        width=fonts.text_length(solution,size)
                        x=box.x0+max(.5,(box.width-width)/2)
                        y=baseline-1.5 if baseline else (box.y0+box.y1)/2+size*.29
                        area=fitz.Rect(x,y-size*.8,x+width,y+size*.22)
                        if size>=6 and c.bounds.contains(area) and not any(r.intersects(area) for r in c.reserved):
                            c.text(x,y,solution,size,answer_color)
                            c.reserved.append(area)
                            total_inline+=1
                        else:left.setdefault(key,{})['answer']=solution
                    else:left.setdefault(key,{})['answer']=solution
            for i in samples:
                q=i['question']; key=i['ordinal']; box=slots[key]
                rate=percentage(i['rate']) if i['rate'] is not None else '待统计'
                if opts.rates:
                    exclude=[b for k,b in slots.items() if k!=key and b and not (box and box.intersects(b))]
                    label=rate+('*' if i['pending'] and i['rate'] is not None else '')
                    if c.place_rate(label,box,rate_color,avoid=exclude,same_row=True) or (not q.get('answer_slot') and
                            c.place_rate(label,anchor(c,q,('number_bbox','prompt_bbox')) or box,rate_color,
                                         avoid=exclude,margin=True,same_row=True)) or c.place_rate(label,box,rate_color,avoid=exclude,margin=True):
                        total_inline+=1
                    else:left.setdefault(key,{})['rate']=rate
            # Keep coloured text on the question even if the original ink occupies its slot.
            for item in samples:
                key=item['ordinal']
                if key not in left:continue
                target=slots[key] or anchor(c,item['question'],('number_bbox','prompt_bbox'))
                if not target:continue
                for kind,value in list(left[key].items()):
                    if kind=='rate':
                        # On dense originals prefer a line beside the slot, clear of other annotations.
                        width=c.font.text_length(value,7)
                        rects=[fitz.Rect(x,target.y0,x+width,target.y0+9)
                               for x in (target.x1+3,target.x0-width-3)]
                        free=next((r for r in rects if c.bounds.contains(r)
                                   and not any(b.intersects(r) for b in c.reserved)
                                   and not any(b and b.intersects(r) for b in slots.values())),None)
                        if not free:continue
                        c.reserved.append(free)
                        c.text(free.x0,free.y0+7,value,7,rate_color)
                        total_inline+=1
                        del left[key][kind]
                        if not left[key]:del left[key]
                        continue
                    del left[key][kind]
                    if not left[key]:del left[key]
                    size=9
                    width=c.font.text_length(value,fontsize=size)
                    x=max(4,min(target.x0,w-width-4))
                    y=target.y1-1
                    for n,line in enumerate(wrap(value,c.font,size,w-8)):
                        c.text(max(4,min(x,w-c.font.text_length(line,fontsize=size)-4)),max(size,min(h-5,y+n*(size+1))),line,size,answer_color)
                    total_inline+=1
            overflow.extend((i,left[i['ordinal']]) for i in samples if i['ordinal'] in left)
            if opts.choices:
                from core.choice_stats import locate_options,shared_picture_bank
                previous=[i for i in stats['items'] if i['question']['page']==side-1]
                bank,shared=shared_picture_bank(source,previous,samples)
                notes=[]
                if bank and draw_picture_counts(c,bank,shared,rate_color):
                    ids={i['question']['id'] for i in bank}
                    missing_choices[:]=[i for i in missing_choices if i['question']['id'] not in ids]
                    notes.extend((i,shared) for i in bank)
                positions=locate_options(source,samples)
                for item in samples:
                    if not item.get('choice_counts'):continue
                    boxes=positions.get(item['question']['id'],{})
                    if draw_counts(c,item,boxes,rate_color):notes.append((item,boxes))
                    else:missing_choices.append(item)
                draw_choice_notes(c,notes,missing_choices)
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
        if opts.choices:
            if missing_choices:render_choices(pdf,fonts,sizes[0],dict(items=missing_choices),summary_color)
            elif not any(i.get('choice_counts') for i in stats['items']):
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
        return pdf.tobytes(deflate=True,garbage=3),dict(pages=len(pdf),choice_fallback=len(missing_choices),appendix=len(overflow),inline=total_inline,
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


def draw_choice_notes(c,notes,missing):
    # Keep blank, ambiguous and out-of-range responses visible even on three-option sheets.
    rows=[]
    for item,boxes in notes:
        other=[f'{key} {v}人' for key,v in item['choice_counts'].items() if v and key not in boxes]
        if other:rows.append((item,item_name(item['question'])+'    '+'    '.join(other)))
    if not rows:return
    height=len(rows)*11+4
    width=max(c.font.text_length(t,8) for _,t in rows)+6
    for bottom in range(int(c.bounds.y1)-12,int(c.height*.5),-5):
        r=fitz.Rect(c.bounds.x0,bottom-height,c.bounds.x0+width,bottom)
        if c.open(r):
            for n,(_,t) in enumerate(rows):
                c.text(r.x0+2,r.y0+10+11*n,t,8,MUTED)
            c.reserved.append(r)
            return
    missing.extend(i for i,_ in rows)


def draw_counts(c,item,boxes,color):
    from core.marks import valid_box
    if not boxes or not all(valid_box(b) for b in boxes.values()):return False
    rects={k:c.rect(b) for k,b in boxes.items()}
    labels=[]
    for k,r in rects.items():
        text=f"{item['choice_counts'][k]}人"
        size=8
        width=c.font.text_length(text,size)
        x=r.x0-width-2
        y=(r.y0+r.y1)/2+size*.34
        area=fitz.Rect(x,y-size,x+width,y+2)
        if x<5 or any(area.intersects(b) for b in rects.values()) or item['question'].get('omr_boxes'):
            size=min(7,max(5,r.width/c.font.text_length(text,1)))
            x=r.x0
            y=r.y0-2
            area=fitz.Rect(x,y-size,x+c.font.text_length(text,size),y+1)
        if (area.x0<2 or area.y0<2 or area.x1>c.width-2 or area.y1>c.height-2
                or any(area.intersects(b) for b in rects.values())
                or any(area.intersects(label[0]) for label in labels)):return False
        labels.append((area,x,y,text,size))
    for area,x,y,text,size in labels:
        c.text(x,y,text,size,color)
        c.reserved.append(area)
    return True


def render_choices(pdf,font,paper,stats,color):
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
