"""Keep model reading in template space; place print marks on the physical sheet."""
import math

from core.geometry import decode
from core.marks import valid_box


def needs_paper_frame(template,paper):
    size=template.get('pdf_mm')
    if size:
        return any(abs(a-b)>1 for a,b in zip(size,paper))
    a=decode(template)
    return abs(a.shape[1]/a.shape[0]/(paper[0]/paper[1])-1)>.009


def get_paper_frame(template,scan,paper):
    from core.pdf_reference import fit_reference
    size=scan.get('pdf_mm')
    if size and any(abs(a-b)>1 for a,b in zip(size,paper)):
        raise ValueError('首份扫描的纸张尺寸与打印设置不一致，请按实际纸张重新扫描')
    a=decode(scan)
    verified_scan=(scan.get('scan_policy') in ('normal','fit') and size==list(paper)
                   and scan.get('scan_px')==[a.shape[1],a.shape[0]])
    if not verified_scan and abs(a.shape[1]/a.shape[0]/(paper[0]/paper[1])-1)>.009:
        raise ValueError('首份扫描不是所选纸型的完整纸面，请确认扫描范围')
    source=template.get('clean_reference') or template
    _,reg,_=fit_reference(source,scan)
    if decode(source).shape != decode(template).shape:
        raise ValueError('空白参考与题目模板不是同一坐标系')
    reg['paper_mm']=list(paper)
    return reg


def physical_box(box,frame):
    if not valid_box(box):
        return None
    m=frame.get('homography') or frame['matrix'];w,h=frame['source_size'];u,v=frame['target_size']
    pts=[]
    for x in (box[0],box[2]):
        for y in (box[1],box[3]):
            x0,y0=x*w,y*h
            z=m[2][0]*x0+m[2][1]*y0+m[2][2] if len(m)==3 else 1.
            if not math.isfinite(z) or abs(z)<1e-9:return None
            pts.append(((m[0][0]*x0+m[0][1]*y0+m[0][2])/(u*z),
                        (m[1][0]*x0+m[1][1]*y0+m[1][2])/(v*z)))
    b=[min(x for x,y in pts),min(y for x,y in pts),max(x for x,y in pts),max(y for x,y in pts)]
    return b if valid_box(b) else None


def physical_page(page,frame):
    import cv2,numpy as np
    from core.geometry import encode
    im=decode(page)
    warp=cv2.warpPerspective if frame.get('homography') else cv2.warpAffine
    a=warp(im,np.array(frame.get('homography') or frame['matrix']),tuple(frame['target_size']),borderValue=(255,255,255))
    return encode(a,'已映射到实际纸面的审核图')


def prepare_print_pdf(doc,paper):
    """Check actual page geometry and request no print scaling where supported."""
    for p in doc:
        if p.rotation or any(not math.isclose(a*25.4/72,b,abs_tol=.05)
                             for a,b in zip((p.rect.width,p.rect.height),paper)):
            raise ValueError('PDF 页面尺寸或方向与所选纸型不一致')
    doc.xref_set_key(doc.pdf_catalog(),'ViewerPreferences',
                     '<< /PrintScaling /None /Duplex /Simplex /NumCopies 1 >>')


def verified_scan_trim(template,reg,paper):
    """Accept minor edge trimming only on registered, same-scale scans."""
    student=(template.get('answer_mode')=='student' and reg.get('mode') in ('clean_affine','clean_homography')
             and bool(reg.get('matrix') or reg.get('homography')))
    if (not (student or template.get('report_teacher_sheet')) or template.get('native_fields')
            or not reg.get('alignment_checked') or not reg.get('accepted')
            or reg.get('mode')=='ai_local' or reg.get('print_frame')):
        return False
    size=template.get('pdf_mm')
    source=reg.get('source_size')
    target=reg.get('target_size')
    if not all(isinstance(v,(list,tuple)) and len(v)==2 and all(
            isinstance(x,(float,int)) and math.isfinite(x) and x>0 for x in v)
            for v in (paper,size,source,target)):return False
    if student:
        from core.scan_size import measurement
        scan=measurement(source,paper)
        if scan['scan_policy']!='normal' or any(abs(x-y)>.15 for x,y in zip(size,scan['scan_mm'])):
            return False
        if any(abs(px*25.4/scan['scan_dpi']-mm)>min(4,mm*.015) for px,mm in zip(target,paper)):
            return False
        # 同尺寸的扫描图片也可能经过缩印，核对印刷内容的位置后再共用模板。
        inset=[.1,.1,.9,.9]
        try:
            mapped=physical_box(inset,reg)
        except (IndexError,KeyError,TypeError,ValueError,OverflowError):
            return False
        return bool(mapped and all(abs(x-y)*mm<=min(4,mm*.015)
                                   for x,y,mm in zip(mapped,inset,(*paper,*paper))))
    # One dimension must still match. Do not silently scale a different paper format.
    def close(actual):
        delta=[abs(a-b) for a,b in zip(actual,paper)]
        return min(delta)<=1 and all(d<=min(3,b*.015) for d,b in zip(delta,paper))
    if not close(size):return False
    dpi=[25.4*n/mm for n,mm in zip(source,size)]
    if abs(dpi[0]/dpi[1]-1)>.005:return False
    return close([n*25.4/d for n,d in zip(target,dpi)])


def check_print_frame(run,template,side,paper):
    frame=run.get('registrations',{}).get(str(side),{}).get('print_frame')
    if frame and frame.get('paper_mm')!=list(paper):
        raise ValueError('打印纸型与批改时的实际纸面不同，请恢复原纸型或重新批改')
    if not frame and needs_paper_frame(template,paper):
        reg=run.get('registrations',{}).get(str(side),{})
        if run.get('coordinate_space')=='template' and verified_scan_trim(template,reg,paper):
            return
        if template.get('report_teacher_sheet') and template.get('pdf_mm'):
            w,h=template['pdf_mm']
            raise ValueError(f'第{side}面教师卷扫描尺寸 {w:.1f} × {h:.1f} mm，所选纸型 {paper[0]:g} × {paper[1]:g} mm。请核对纸型和裁边，或用学生原卷重新对齐套印。')
        if reg.get('alignment_checked'):
            raise ValueError('电子模板与实际打印纸尺寸不同。要套印，请在第1步用同批空白原卷或「电子 PDF ＋ 学生原卷」确定实际纸面。')
        raise ValueError('这一面的原模板与实际纸型不同；旧批注未映射到实际纸面。请用新版重新批改后再导出。')
