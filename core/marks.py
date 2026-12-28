import hashlib, math

DECIDED=('correct','partial','incorrect')
CHECK_VERDICTS=('correct','partial')
SCORES={'correct':1.0,'partial':0.5,'incorrect':0.0}

def mark_options(value=None):
    """Only rendering is configurable. Never edit the grade or template coordinates."""
    value=value if isinstance(value,dict) else {}
    opts={'wrong':'cross' if value.get('wrong')=='cross' else 'circle',
            'hide_correct':value.get('hide_correct') is True}

    for key in ('check_pct','wrong_pct'):
        pct=value.get(key)
        if type(pct) is int and 25<=pct<=300 and pct!=100:opts[key]=pct
    if value.get('placement') in ('write_br','write_center','question_br','question_center'):
        opts['placement']=value['placement']
    if value.get('sizing') in ('fixed','write','question'):opts['sizing']=value['sizing']
    if value.get('tick') in tuple(STYLES):opts['tick']=value['tick']
    return opts

def base_mark_box(box,verdict,options,paper=None,*,manual_size=False):
    """For wrong='cross', anchor a fixed-size corner box at the bottom-right of the writing area, matching checkmarks."""
    opts=mark_options(options)
    if verdict in CHECK_VERDICTS and paper and valid_box(box):
        # 旧项目把长句错题圈原样留给了改判的勾。保留右下锚点，避免放大后超出纸面。
        pw,ph=paper
        x,y,u,v=box
        if pw>10 and ph>10 and (u-x)*pw>24:
            return [max(x,u-6/pw),max(y,v-4.32/ph),u,v]
    if verdict=='incorrect' and opts['wrong']=='cross' and not manual_size and valid_box(box):
        pw,ph=paper if (paper and len(paper)==2 and paper[0]>10 and paper[1]>10) else (195.0,270.0)
        x,y,u,v=box
        cw,ch=5.2/pw,4.2/ph
        x0=max(min(x,max(.002,u-3.8/pw)),u-cw)
        y0=max(min(y,max(.002,v-3.2/ph)),v-ch)
        return [x0,y0,u,v]
    return box

def symbol_box(box,verdict,options):
    if verdict not in DECIDED:return box
    opts=mark_options(options)
    factor=opts.get('wrong_pct' if verdict=='incorrect' else 'check_pct',100)/100
    if factor==1:return box
    x,y,u,v=box
    if verdict in CHECK_VERDICTS or (verdict=='incorrect' and opts['wrong']=='cross'):
        return [u-(u-x)*factor,v-(v-y)*factor,u,v]
    dx=(u-x)*(factor-1)/2
    dy=(v-y)*(factor-1)/2
    return [x-dx,y-dy,u+dx,v+dy]

def display_mark_box(box,verdict,options,paper=None,*,manual_size=False):
    return symbol_box(base_mark_box(box,verdict,options,paper,manual_size=manual_size),verdict,options)

def paper_mark_inputs(row,question,run):
    """Return paper-space anchors without changing saved questions or local ink."""
    q=question or {}
    ink=row.get('ink_bbox')
    side=str(row.get('page',q.get('page',1)))
    frame=(run or {}).get('registrations',{}).get(side,{}).get('print_frame')
    if not frame:return q,ink
    from core.print_geometry import physical_box
    keys=('write_box','bbox','choice_slot_box','number_bbox','prompt_bbox')
    q={**q,**{k:physical_box(q[k],frame) for k in keys if k in q}}
    # T/F 已确认墨迹和改写后的最终答案与 mark_box 一样，已在复核图的纸面坐标中。
    if row.get('tf_status')!='resolved' and ink!=row.get('final_answer_bbox'):
        ink=physical_box(ink,frame)
    return q,ink

def _ordinary_box(row,question,options,paper,*,run=None):
    """Calculate the final box once, always starting from the saved original."""
    opts=mark_options(options)
    original=row.get('mark_box')
    verdict=row.get('verdict')
    if not valid_box(original) or verdict not in DECIDED:return original
    box=display_mark_box(original,verdict,opts,paper,manual_size=row.get('manual_cross_size'))
    position=opts.get('placement','') if not (row.get('manual_mark') or row.get('teacher_position')) else ''
    # 从自动涂卡标记转为手调后仍按单格尺寸绘制，不放大到整个选项行。
    sizing=None if row.get('manual_omr_size') else opts.get('sizing')
    # 错叉和放大的勾原以右下角缩放。自动居中时沿用样式尺寸，再按原中心对齐。
    centered=row.get('template_mark_fallback') and not (row.get('manual_mark') or row.get('teacher_position'))
    if not sizing and not position:
        if not centered or box == original:return box
        cx,cy=(original[0]+original[2])/2,(original[1]+original[3])/2
        dx,dy=min((box[2]-box[0])/2,cx,1-cx),min((box[3]-box[1])/2,cy,1-cy)
        return [cx-dx,cy-dy,cx+dx,cy+dy]
    q,ink=paper_mark_inputs(row,question,run)
    writing=q.get('write_box') if valid_box((question or {}).get('write_box')) else ink
    areas={'write':writing,'question':q.get('bbox')}
    target=areas.get(position.split('_')[0])
    size=areas.get(sizing)
    w,h=box[2]-box[0],box[3]-box[1]
    factor=opts.get('wrong_pct' if verdict=='incorrect' else 'check_pct',100)/100
    if sizing=='fixed':w,h=6*factor/paper[0],4.5*factor/paper[1]
    elif valid_box(size):w,h=(size[2]-size[0])*factor,(size[3]-size[1])*factor
    w,h=min(.994,w),min(.994,h)
    if not valid_box(target):target=original
    if position.endswith('_br'):x,y=target[2]-w,target[3]-h
    else:x,y=(target[0]+target[2]-w)/2,(target[1]+target[3]-h)/2
    x,y=max(.003,min(.997-w,x)),max(.003,min(.997-h,y))
    return [x,y,x+w,y+h]

def _display_boxes(row,q,options,paper,run,questions):
    if q and q.get('omr_boxes'):
        from core.omr_marks import automatic, mark_boxes
        if automatic(row,q):
            boxes=mark_boxes(row,q,paper,run=run,questions=questions)
            return [display_mark_box(box,row['verdict'],options,paper) for box in boxes]
    return [_ordinary_box(row,q,options,paper,run=run)]

def dragged_mark_box(row,question,options,paper,target,*,run=None):
    """Translate the displayed symbol, returning an unscaled manual mark_box."""
    if not valid_box(target) or not valid_box(row.get('mark_box')):
        raise ValueError('批注位置超出纸面，请重新拖动。')

    # 手动落点停用 placement。指定 sizing 时按原框中心重画，
    # 否则勾、叉从右下角缩放，圈从中心缩放。保留原始尺寸，避免重复放大。
    opts=mark_options(options)
    if row.get('manual_omr_size'):opts.pop('sizing',None)
    verdict=row.get('verdict')
    manual_size=row.get('manual_cross_size')
    original=row['mark_box']
    base=base_mark_box(original,verdict,opts,paper,manual_size=manual_size)
    for source in (original,base):
        reference=source if opts.get('sizing') else display_mark_box(source,verdict,opts,paper,manual_size=manual_size)
        dx=(target[0]+target[2]-reference[0]-reference[2])/2
        dy=(target[1]+target[3]-reference[1]-reference[3])/2
        moved=[x+d for x,d in zip(source,(dx,dy,dx,dy))]
        if opts.get('sizing') and not valid_box(moved):
            # 固定或跟随题框的尺寸可能远小于原笔迹，靠纸边时仅缩短不可见的定位框。
            cx,cy=(target[0]+target[2])/2,(target[1]+target[3])/2
            rx,ry=min((source[2]-source[0])/2,cx,1-cx),min((source[3]-source[1])/2,cy,1-cy)
            moved=[cx-rx,cy-ry,cx+rx,cy+ry]
        # 与复核保存精度一致，避免舍入后触发长勾或错叉尺寸阈值。
        moved=[round(float(n),5) for n in moved]
        if not valid_box(moved):continue
        manual=dict(row,manual_mark=True,mark_box=moved)
        check=styled_box(manual,question,opts,paper,run=run)
        if valid_box(check) and max(abs(i-j) for i,j in zip(check,target)) < 3e-5:
            return moved
    raise ValueError('该位置无法保留当前批注大小，请向纸内移动或调整样式。')

def styled_box(row,question,options,paper,*,run=None):
    boxes=_display_boxes(row,question,options,paper,run,())
    return boxes[0] if boxes else None

def output_rows(rows,project,options,paper,*,run=None):
    questions=project.get('questions',[])
    qs={q['id']:q for q in questions}
    output=[]
    for row in rows:
        boxes=_display_boxes(row,qs.get(row['id']),options,paper,run,questions)
        if not boxes:
            raise ValueError(f"{row.get('label') or row['id']} 填涂或题号位置待确认，请先在第 4 步核对。")
        # 此处只展开绘制副本，多选仍是一条判分记录。
        output.extend(dict(row,_display_box=box) for box in boxes)
    return output

def review_symbol(row,q,options,paper,*,run=None,questions=()):
    boxes=_display_boxes(row,q,options,paper,run,questions)
    if not boxes or not all(valid_box(b) for b in boxes) or row.get('position_pending'):return None
    opts=mark_options(options)
    verdict=row.get('verdict')
    paths=[]
    for b in boxes:
        box=[v*paper[i%2] for i,v in enumerate(b)]
        if verdict in CHECK_VERDICTS:
            style=opts.get('tick') or row.get('check_style') or '轻快勾'
            if verdict!='correct' or not opts['hide_correct']:
                paths.append(check_points(style,box))
                if verdict=='partial':paths.append(partial_slash_points(style,box))
        elif verdict=='incorrect' and opts['wrong']=='cross':paths.extend(cross_lines(box))
    symbol=dict(box=boxes[0],paper=paper,paths=paths,circle=verdict=='incorrect' and opts['wrong']=='circle')
    if len(boxes)>1:symbol['boxes']=boxes
    return symbol

def wrong_symbol(options):
    return '×' if mark_options(options)['wrong']=='cross' else '○'

def cross_lines(box):
    """Keep the X centred and legible even for a long sentence."""
    x,y,u,v=box
    cx,cy=(x+u)/2,(y+v)/2
    d=.44*min(u-x,v-y)
    return (((cx-d,cy-d),(cx+d,cy+d)),((cx-d,cy+d),(cx+d,cy-d)))

def score(row):
    return 0.0 if row.get('is_blank') else SCORES.get(row.get('verdict'),0.0)
# Smooth, reusable vector pen strokes; deterministic variant stays fixed across preview/export.
STYLES={
 '轻快勾':[(.05,.49),(.17,.63),(.28,.81),(.36,.71),(.52,.45),(.73,.20),(.96,.04)],
 '长尾勾':[(.02,.57),(.13,.67),(.23,.83),(.31,.74),(.46,.48),(.70,.20),(1,.01)],
 '圆润勾':[(.03,.40),(.13,.61),(.24,.78),(.32,.79),(.42,.66),(.65,.35),(.96,.08)],
 '短促勾':[(.06,.34),(.19,.49),(.31,.69),(.39,.68),(.55,.45),(.74,.23),(.94,.06)]}
def variant(key):return list(STYLES)[int(hashlib.sha256(key.encode()).hexdigest()[:8],16)%len(STYLES)]
def curve(points):
 # Catmull-Rom interpolation, shared by canvas and PDF output.
 out=[];p=[points[0]]+points+[points[-1]]
 for i in range(1,len(p)-2):
  a,b,c,d=p[i-1:i+3]
  for j in range(12):
   t=j/12
   out.append(tuple(.5*((2*b[k])+(-a[k]+c[k])*t+(2*a[k]-5*b[k]+4*c[k]-d[k])*t*t+(-a[k]+3*b[k]-3*c[k]+d[k])*t*t*t) for k in [0,1]))
 return out+[points[-1]]
def check_points(style,box):
 x0,y0,x1,y1=box
 return [(x0+x*(x1-x0),y0+y*(y1-y0)) for x,y in curve(STYLES.get(style,STYLES['轻快勾']))]
def partial_slash_points(style,box):
 x0,y0,x1,y1=box
 shift=.045 if style=='圆润勾' else 0
 stroke=curve([(.46,.22+shift),(.62,.34+shift),(.78,.48+shift)])
 return [(x0+x*(x1-x0),y0+y*(y1-y0)) for x,y in stroke]

def preview_geometry(options):
    """SVG preview geometry for the three verdicts, using the same strokes as PDF export."""
    opts=mark_options(options)
    tick=opts.get('tick','沿用原勾形')
    result={}
    for i,verdict in enumerate(DECIDED):
        cx=60+i*120
        if verdict=='incorrect' and opts['wrong']=='cross':
            raw=[cx-32,17,cx+32,43]
        else:
            raw=[cx-32,17,cx+32,43] if verdict=='incorrect' else [cx-14,20,cx+14,44]
        outline=None
        box=symbol_box(raw,verdict,opts)
        strokes=[]
        if verdict=='incorrect':
            if opts['wrong']=='circle':
                strokes.append(['ellipse',(box[0]+box[2])/2,(box[1]+box[3])/2,(box[2]-box[0])/2,(box[3]-box[1])/2])
            else:
                strokes.extend(['line',*a,*b] for a,b in cross_lines(box))
        elif verdict=='partial':
            strokes.append(['polyline',check_points(tick,box)])
            strokes.append(['polyline',partial_slash_points(tick,box)])
        else:
            strokes.append(['polyline',check_points(tick,box)])
        result[verdict]={'center':cx,'outline':outline,'strokes':strokes,
                         'hide':verdict=='correct' and opts['hide_correct']}
    return result

def valid_box(b):return isinstance(b,list) and len(b)==4 and all(isinstance(x,(int,float)) and math.isfinite(x) and 0<=x<=1 for x in b) and b[0]<b[2] and b[1]<b[3]

def model_normalized_box(box):
    """Accept normalized model coordinates and the common 0–1000 integer scale."""
    if valid_box(box):return box
    if (isinstance(box,list) and len(box)==4 and all(type(v) in (int,float) and 0<=v<=1000 for v in box)
        and max(box)>1):
        scaled=[v/1000 for v in box]
        if valid_box(scaled):return scaled
    return None

def padded(b,px=.008,py=.005):return [max(.003,b[0]-px),max(.003,b[1]-py),min(.997,b[2]+px),min(.997,b[3]+py)]
def init_mark(r,q=None,reset=False):
 r.setdefault('check_style',variant(r['id']))
 if 'mark_box' in r and not reset:return
 blank=r.get('is_blank',False)
 b=r.get('number_bbox') if blank else r.get('answer_bbox')
 r['position_pending']=not valid_box(b)
 if r['position_pending']:
  r['mark_box']=[.48,.48,.52,.52];r['geometry_note']='缺少学生卷坐标，请选择此题后点击真实作答位置'
 elif r['verdict'] in CHECK_VERDICTS:
  x=(b[0]+b[2])/2;y=(b[1]+b[3])/2
  r['mark_box']=[max(.003,x-.02),max(.003,y-.013),min(.997,x+.02),min(.997,y+.013)]
  r['geometry_note']='红勾位于学生最终作答范围中心'
 else:r['mark_box']=padded(b);r['geometry_note']='学生卷识别范围'
 r['mark_target']='题号' if blank else '作答'
