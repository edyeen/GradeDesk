"""Keep feeder measurements separate from the physical print frame.

The feeder's bitmap is never trimmed, stretched or used as a print offset.
The teacher establishes the page in millimetres. Each student image is warped
once, by the existing verified print registration, directly into that frame.
"""
from math import isfinite


def measurement(pixels,paper,dpi=None,*,canvas_mm=None):
    width,height=pixels
    dims=[float(x) for x in paper]
    if not all(isfinite(x) and x>0 for x in dims) or len(dims)!=2:
        raise ValueError('纸张尺寸无效')
    resolution=300
    # Some PNG encoders report screen DPI. Trust a different driver resolution
    # only if both axes independently reproduce the specified physical size.
    if isinstance(dpi,(tuple,list)) and len(dpi)==2 and 180<=dpi[0]<=600.5 and abs(dpi[0]-dpi[1])<1:
        candidate=round(dpi[0])
        # 汉王可能把小纸放在更大的固定画布中。只接受两轴都精确对应画布的
        # 分辨率，之后仍用实际纸型定策略，不能将整张画布标为已裁好。
        measured_canvas=(canvas_mm is not None and len(canvas_mm)==2 and
                         all(abs(px-mm*candidate/25.4)<4 for px,mm in zip(pixels,canvas_mm)))
        if measured_canvas or all(abs(px*25.4/candidate-mm)<=min(8,.035*mm) for px,mm in zip(pixels,dims)):
            resolution=candidate
    mm=[round(px*25.4/resolution,2) for px in pixels]
    errors=[abs(actual-expected) for actual,expected in zip(mm,dims)]
    if all(error<=max(.1,min(8,.035*dim)) for error,dim in zip(errors,dims)):
        policy='fit' if max(errors)>3 else 'normal'
    elif min(width,height)>=450 and all(.80<=x/y<=1.20 for x,y in zip(mm,dims)):
        policy='verify'
    else:
        policy='rescan'
    return dict(scan_px=list(pixels),scan_dpi=resolution,scan_mm=mm,scan_policy=policy,
                pdf_mm=list(paper) if policy in ('fit','normal') else mm[:])


def dimensions(page):
    if not page.get('scan_mm'):return ''
    w,h=page['scan_mm']
    return f'{w:g} × {h:g} mm（{page["scan_dpi"]} DPI）'


def scan_problem(pages,*,teacher=False):
    for side,page in enumerate(pages,1):
        if not isinstance(page,dict):continue
        if page.get('suspect_feed'):return '疑似粘纸，核对原纸后补扫。'
        if page.get('scan_grade_hold'):return f'第 {side} 面{page["scan_grade_hold"]}，请核对并补扫。'
        state=page.get('scan_policy')
        if state=='rescan' or (teacher and state=='verify'):
            return f'第 {side} 面图像尺寸为 {dimensions(page)}，请核对纸型或只补扫这张纸。'
    return ''


def scan_summary(pages,paper):
    if not pages or not pages[0].get('scan_mm'):return ''
    sizes=[p['scan_mm'] for p in pages if p.get('scan_mm')]
    w,h=zip(*sizes)
    return (f'纸型 {paper[0]:g} × {paper[1]:g} mm，实扫宽 {min(w):g}–{max(w):g} mm，'
            f'高 {min(h):g}–{max(h):g} mm。')


def paper_status(sub):
    if sub.get('excluded'):return '已移除（可恢复）'
    if sub.get('last_error'):return sub['last_error']
    pages=sub['pages']
    if any(p.get('suspect_feed') for p in pages):return '疑似粘纸 · 请分开补扫'
    if issue:=scan_problem(pages):return '待补扫 · '+issue
    if any(p.get('scan_policy')=='verify' for p in pages):return '尺寸不同 · 按印刷位置核验'
    if any(p.get('scan_policy')=='fit' for p in pages):return '轻微尺寸偏差 · 随模板对齐'
    return str(sub['mapping'])


def check_feed(rows):
    from statistics import median
    def size(page):
        return page.get('scan_mm') or page.get('pdf_mm')
    dims=[size(s['pages'][0]) for s in rows if size(s['pages'][0])]
    if len(dims)<5:return []
    width,height=map(median,zip(*dims))
    bad=[]
    for i,s in enumerate(rows,1):
        for page in s['pages']:
            w,h=size(page) or (0,0)
            if abs(w-width)<width*.05 and h>height*1.10:
                page['suspect_feed']=True
        if any(p.get('suspect_feed') for p in s['pages']):bad.append(f'{i:03d}')
    return bad


def split_rescan(project,index,pages):
    from core.batching import pair_pages
    old=project['submissions'][index]
    n=len(old['pages'])
    if len(pages)!=2*n or old.get('student_id') or project['runs'] or not any(p.get('suspect_feed') for p in old['pages']):
        raise ValueError('仅可在批改前拆分未绑定的粘纸卷。')
    batch=next(b for b in project['batches'] if b['id']==old['batch_id'])
    extra=pair_pages([pages[n]],[pages[n+1]] if n==2 else None)[0]
    extra.update(name=old['name']+'B',batch_id=batch['id'],paper_confirmed=True)
    if issue:=scan_problem(pages):raise ValueError(issue)
    replace_scan(project,index,pages[:n])
    project['submissions'].insert(index+1,extra)
    batch['count']+=1


def change_stack_paper(project,size):
    """Re-evaluate pending scans after correcting a wrongly selected paper size."""
    if project.get('questions') or project.get('runs'):return
    pages=list(project.get('blank',[]))
    for sub in project.get('submissions',[]):pages.extend(sub['pages'])
    for p in pages:
        if p.get('scan_px'):
            p.update(measurement(p['scan_px'],size,[p['scan_dpi']]*2))


def replace_scan(project,index,pages):
    """Replace only one ungraded physical sheet. Never reuse marks on new paper."""
    sub=project['submissions'][index]
    if any(r.get('submission')==index and r.get('revision')==project.get('revision')
           and not r.get('comparison_only') for r in project['runs']):
        raise ValueError('这张纸已有批改结果，不能直接覆盖。请用新批次试扫。')
    if len(pages)!=len(sub['pages']) or len(pages)!=len(sub['mapping']):
        raise ValueError('请只放选中的一张纸，正反面数量需与原来一致。原扫描未变。')
    if issue:=scan_problem(pages):raise ValueError(issue+'原扫描未变。')
    sub['pages']=[pages[side-1] for side in sub['mapping']]
    sub.pop('last_error',None)
    bid=sub.get('batch_id')
    for entries in project.get('batch_print_frames',{}).get(bid,{}).values():
        entries.pop(sub.get('id'),None)
    project.get('calibrations',{}).pop(bid,None)
