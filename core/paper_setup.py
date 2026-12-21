"""Round-trip calibration in normalized sheet coordinates, and physical sheet selection."""
from pathlib import Path
import json,math,os,uuid
import fitz
import numpy as np
import cv2
from core.print_calibration import inset,output_calibration,validate_profile
from core.print_output import default_print_dir,print_artifact
from core.print_geometry import prepare_print_pdf


def select_sheets(plan,text):
    if not text.strip():return list(plan)
    numbers={p['sheet_no'] for p in plan}
    chosen=set()
    for part in text.replace('，',',').replace('–','-').split(','):
        bounds=part.strip().split('-')
        if len(bounds)>2 or not all(x.strip().isdecimal() and len(x.strip())<=6 for x in bounds):
            raise ValueError('请填写原纸编号，例如 1,3-5')
        a,b=int(bounds[0]),int(bounds[-1])
        if a<1 or a>b or b>max(numbers):raise ValueError('编号超出范围或顺序有误')
        group=set(range(a,b+1))
        if group-numbers:raise ValueError('范围包含已排除的原纸，请分段选择')
        chosen.update(group)
    return [p for p in plan if p['sheet_no'] in chosen]


def combine(front,back,paper,xy,cal,folder,mode):
    lookup={p['submission']:p for p in back}
    paired=[lookup[p['submission']] for p in front]
    if any(a['sheet_no']!=b['sheet_no'] for a,b in zip(front,paired)):
        raise ValueError('正背面纸张编号不匹配')
    (a,rows,_),_=print_artifact(front,1,paper,xy[0],folder,cal[0])
    (b,_,_),_=print_artifact(paired,2,paper,xy[1],folder,cal[1])
    import hashlib
    with fitz.open(a) as f,fitz.open(b) as r,fitz.open() as doc:
        if len(f)!=len(r) or len(f)!=len(front):raise ValueError('正背面页数不符')
        for i in range(len(f)):
            for src in (f,r):doc.insert_pdf(src,from_page=i,to_page=i)
        prepare_print_pdf(doc,paper)
        flip='Long' if mode=='duplexlong' else 'Short'
        doc.xref_set_key(doc.pdf_catalog(),'ViewerPreferences',f'<< /PrintScaling /None /Duplex /DuplexFlip{flip}Edge >>')
        path=Path(folder)/('双面批注_'+uuid.uuid4().hex[:12]+'.pdf')
        doc.save(path)
    return (path,[dict(row,面='双面') for row in rows],hashlib.sha256(path.read_bytes()).hexdigest()),False


def margin(w):return 22 if w>=110 else w*.18

def targets(paper):
    w,h=paper
    x0=margin(w);top=inset(h)
    return [(x,y) for y in (top,h-top) for x in (x0,w-x0)]+[(x0+19,top)]


def ruler_mm(paper):
    return min(100,int(min(paper)*.60))


def make_sheet(paper):
    folder=default_print_dir()
    folder.mkdir(parents=True,exist_ok=True)
    path=folder/('Calibration-'+uuid.uuid4().hex[:10]+'.pdf')
    mm=72/25.4
    w,h=paper
    with fitz.open() as doc:
        pg=doc.new_page(width=w*mm,height=h*mm)
        for x,y in targets(paper):
            pg.draw_circle((x*mm,y*mm),3*mm,color=None,fill=(0,0,0))
        pg.insert_text((min(17,w*.1)*mm,inset(h)*.48*mm),f'GradeDesk   TOP   /   {w:g} x {h:g} mm   /   100%',fontsize=min(10,w/14))
        # Keep the rulers connected and distinct from the five isolated dots.
        length=ruler_mm(paper)
        x,y=w/2,h/2
        def line(a,b,c,d):
            pg.draw_line((a*mm,b*mm),(c*mm,d*mm),width=.65)
        line(x-length/2,y,x+length/2,y)
        line(x,y-length/2,x,y+length/2)
        for sign in (-1,1):
            xx,yy=x+sign*length/2,y+sign*length/2
            line(xx,y-2,xx,y+2)
            line(x-2,yy,x+2,yy)
        pg.insert_text(((x+3)*mm,(y-3)*mm),f'{length} mm',fontsize=9)
        pg.insert_text(((x+3)*mm,(y+length*.35)*mm),f'{length} mm',fontsize=9)
        prepare_print_pdf(doc,paper)
        doc.save(path)
    return path


def _normalize_lighting(gray, dot_px=30.0):
    """Suppress uneven illumination and phone shadows while preserving dark dots."""
    h,w=gray.shape[:2]
    small_w=max(16,w//2);small_h=max(16,h//2)
    small=cv2.resize(gray,(small_w,small_h),interpolation=cv2.INTER_AREA)
    ksize=int(round(max(11.0,min(65.0,dot_px*1.15))))
    if ksize%2==0:ksize+=1
    kernel=cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(ksize,ksize))
    bg=cv2.morphologyEx(small,cv2.MORPH_CLOSE,kernel)
    bg=cv2.GaussianBlur(bg,(9,9),0)
    bg=cv2.resize(bg,(w,h),interpolation=cv2.INTER_LINEAR)
    norm=gray.astype(np.float32)*(255.0/np.maximum(bg.astype(np.float32),20.0))
    return np.clip(norm,0,255).astype(np.uint8)


def _weighted_centroid(norm, labels, idx, x0, y0, bw, bh):
    sub_mask=(labels[y0:y0+bh,x0:x0+bw]==idx)
    weights=np.maximum(1.0,255.0-norm[y0:y0+bh,x0:x0+bw].astype(np.float32))*sub_mask
    total=float(weights.sum())
    if total<=0:return x0+bw/2.0,y0+bh/2.0
    xs=np.arange(x0,x0+bw,dtype=np.float32)[None,:]
    ys=np.arange(y0,y0+bh,dtype=np.float32)[:,None]
    return float((weights*xs).sum()/total),float((weights*ys).sum()/total)


def _measure_rectified(rgb, paper, *, px_per_mm=5.0, from_photo=False):
    """Measure five calibration dots on an image already aligned to paper edges.

    Returns (shifts, None) on success, or (None, (code, message)) on failure.
    """
    w,h=paper
    rw,rh=max(32,round(w*px_per_mm)),max(32,round(h*px_per_mm))
    interp=cv2.INTER_AREA if rgb.shape[1]>=rw and rgb.shape[0]>=rh else cv2.INTER_LINEAR
    img=cv2.resize(rgb,(rw,rh),interpolation=interp)
    gray=cv2.cvtColor(img,cv2.COLOR_RGB2GRAY)
    norm=_normalize_lighting(gray,dot_px=6.0*px_per_mm)
    d0=6.0*px_per_mm
    t_pts=np.array(targets(paper),dtype=np.float64)
    t_pts_180=np.array([(w-x,h-y) for x,y in targets(paper)],dtype=np.float64)
    tol_tb=2.4 if from_photo else 1.2
    tol_orient=1.25 if from_photo else 0.65
    best_err=('dots','需识别五个圆点，请扫描或拍清晰新校准纸，勿用旧十字纸')
    saw_upside_down=False

    for thr in (135,165,110,190):
        mask=(norm<thr).astype(np.uint8)
        n_labels,labels,stats,_=cv2.connectedComponentsWithStats(mask)
        cands=[]
        for idx in range(1,n_labels):
            x0,y0,a,b,n=stats[idx]
            if x0<=1 or y0<=1 or x0+a>=rw-1 or y0+b>=rh-1:continue
            if not (0.62*d0<=a<=1.45*d0 and 0.62*d0<=b<=1.45*d0):continue
            if not (0.68<=a/b<=1.47):continue
            fill=n/(a*b)
            if not (0.55<fill<0.92):continue
            cx,cy=_weighted_centroid(norm,labels,idx,x0,y0,a,b)
            diam=math.sqrt(4.0*n/math.pi)/px_per_mm
            dark=float(255.0-norm[y0:y0+b,x0:x0+a][labels[y0:y0+b,x0:x0+a]==idx].mean())
            cands.append((cx/px_per_mm,cy/px_per_mm,diam,dark,fill))
        if len(cands)<5:
            continue
        pts=np.array([(c[0],c[1]) for c in cands],dtype=np.float64)

        def match_targets(expected):
            # First try direct nearest-target matching within 9 mm (fast path).
            chosen=[]
            used=set()
            ok=True
            for pos in expected:
                dists=np.linalg.norm(pts-pos,axis=1)
                hits=[i for i,d in enumerate(dists) if d<9.0 and i not in used]
                if not hits:ok=False;break
                best_i=min(hits,key=lambda i:(abs(cands[i][2]-6.0)*1.5+dists[i]*0.35-cands[i][3]*0.005))
                used.add(best_i)
                chosen.append(pts[best_i])
            if ok:return np.array(chosen,dtype=np.float64)
            # Joint constellation matching for larger printer shifts (up to ±25 mm).
            rel=expected-expected[0]
            v04=rel[4]
            best_group=None;best_score=1e9
            for i in range(len(pts)):
                shift=pts[i]-expected[0]
                if abs(shift[0])>25.0 or abs(shift[1])>25.0:continue
                # Find Orient dot relative to TL using expected vector v04.
                d4=np.linalg.norm((pts-pts[i])-v04,axis=1)
                j=int(np.argmin(d4))
                if j==i or d4[j]>3.5:continue
                group=[i]
                used_g={i,j}
                total_err=float(d4[j])
                for t_idx in (1,2,3):
                    pred=pts[i]+rel[t_idx]
                    dd=np.linalg.norm(pts-pred,axis=1)
                    hits=[k for k in range(len(pts)) if k not in used_g and dd[k]<8.0]
                    if not hits:break
                    best_k=min(hits,key=lambda k:dd[k]+abs(cands[k][2]-6.0)*0.8)
                    used_g.add(best_k)
                    group.append(best_k)
                    total_err+=float(dd[best_k])
                if len(group)==4:
                    group.append(j)
                    score=total_err+float(np.linalg.norm(shift))*0.05
                    if score<best_score:
                        best_score=score
                        best_group=group
            return pts[best_group] if best_group is not None else None

        matched=match_targets(t_pts)
        if matched is None:
            if match_targets(t_pts_180) is not None:
                saw_upside_down=True
            best_err=('position','圆点位置不符，请将双圆点放在左上角，按实际大小打印')
            continue

        errors=matched-t_pts
        top=errors[1]-errors[0]
        bottom=errors[3]-errors[2]
        slope=(top+bottom)/(2*(w-2*margin(w)))
        if np.max(abs(top-bottom))>tol_tb or np.max(abs(errors[4]-errors[0]-19*slope))>tol_orient:
            best_err=('flatness','五点无法匹配同一张平整纸面，请检查纸张是否展平或折角后重试')
            continue
        try:
            shifts=output_calibration(*np.round(np.mean(errors[:2],0),2),*np.round(np.mean(errors[2:4],0),2),paper)
            if np.max(abs(slope))*(w-2*margin(w))>.12:shifts+=np.round(slope,7).tolist()
            return validate_profile(shifts,paper),None
        except ValueError as exc:
            best_err=('validate',str(exc))
            continue

    if saw_upside_down:
        return None,('upside_down','校准纸上下放反了（双圆点在右下角），请将双圆点朝左上角后重试')
    return None,best_err


def _find_constellation_in_photo(rgb, paper):
    """Locate the 5 printed calibration dots in an unrectified photo at any angle/scale.

    Returns (H_mm_to_img, dot_pts_img) or None.
    """
    H_img,W_img=rgb.shape[:2]
    scale=min(1.0,1400.0/max(H_img,W_img))
    if scale<1.0:
        work=cv2.resize(rgb,(max(16,round(W_img*scale)),max(16,round(H_img*scale))),interpolation=cv2.INTER_AREA)
    else:
        work=rgb
    H_w,W_w=work.shape[:2]
    gray=cv2.cvtColor(work,cv2.COLOR_RGB2GRAY)
    est_max_dot=max(26.0,min(60.0,min(H_w,W_w)*(6.0/min(paper))*1.3))
    norm=_normalize_lighting(gray,dot_px=est_max_dot)

    w,h=paper
    t_pts=np.array(targets(paper),dtype=np.float64)
    W_d=float(t_pts[1,0]-t_pts[0,0])
    H_d=float(t_pts[2,1]-t_pts[0,1])
    f_orient=19.0/W_d
    aspect_d=W_d/H_d
    src_4=np.float32([t_pts[0],t_pts[1],t_pts[3],t_pts[2]])
    corners_mm=np.float32([[0,0],[w,0],[w,h],[0,h]]).reshape(-1,1,2)

    best=None
    best_score=1e9
    max_blob_dim=max(68,int(0.15*max(H_w,W_w)))

    for thr in (155,180,130,200):
        mask=(norm<thr).astype(np.uint8)
        n_labels,labels,stats,_=cv2.connectedComponentsWithStats(mask)
        blobs=[]
        for idx in range(1,n_labels):
            x0,y0,bw,bh,area=stats[idx]
            if min(bw,bh)<5 or max(bw,bh)>max_blob_dim:continue
            if not (0.45<=bw/bh<=2.25):continue
            fill=area/(bw*bh)
            if not (0.48<=fill<=0.95):continue
            sub=(labels[y0:y0+bh,x0:x0+bw]==idx).astype(np.uint8)
            cnts,_=cv2.findContours(sub,cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)
            if not cnts:continue
            hull_area=cv2.contourArea(cv2.convexHull(cnts[0]))
            if hull_area<=0 or area/hull_area<0.80:continue
            cx,cy=_weighted_centroid(norm,labels,idx,x0,y0,bw,bh)
            diam=math.sqrt(4.0*area/math.pi)
            dark=float(255.0-norm[y0:y0+bh,x0:x0+bw][sub>0].mean())
            blobs.append((cx,cy,diam,dark,fill))
        if len(blobs)<5:continue
        if len(blobs)>65:
            blobs.sort(key=lambda b:b[3]*b[4],reverse=True)
            blobs=blobs[:65]

        coords=np.array([(b[0],b[1]) for b in blobs],dtype=np.float64)
        diams=np.array([b[2] for b in blobs],dtype=np.float64)
        n=len(blobs)

        for i in range(n):
            p0=coords[i];d0=diams[i]
            for j in range(n):
                if j==i:continue
                d4=diams[j]
                if not (0.60<=d4/d0<=1.68):continue
                v04=coords[j]-p0
                dist04=float(np.linalg.norm(v04))
                avg_d04=0.5*(d0+d4)
                if not (1.5<=dist04/avg_d04<=5.8):continue
                u_est=v04/f_orient
                L_u=float(np.linalg.norm(u_est))
                if L_u<20.0:continue
                dir04=v04/dist04

                for k in range(n):
                    if k==i or k==j:continue
                    if not (0.55<=diams[k]/d0<=1.85):continue
                    u=coords[k]-p0
                    lu=float(np.linalg.norm(u))
                    if not (0.55*L_u<=lu<=1.55*L_u):continue
                    if float(np.dot(u,dir04))/lu<0.93:continue
                    v_est=np.array([-u[1],u[0]],dtype=np.float64)/aspect_d
                    L_v=float(np.linalg.norm(v_est))
                    if L_v<20.0:continue

                    # Candidate BL and BR points.
                    p2_est=p0+v_est
                    p3_est=coords[k]+v_est
                    bl_cands=[m for m in range(n) if m not in (i,j,k)
                              and 0.50<=diams[m]/d0<=2.0
                              and np.linalg.norm(coords[m]-p2_est)<=0.55*L_v
                              and (u[0]*(coords[m,1]-p0[1])-u[1]*(coords[m,0]-p0[0]))>0]
                    if not bl_cands:continue
                    br_cands=[m for m in range(n) if m not in (i,j,k)
                              and 0.50<=diams[m]/d0<=2.0
                              and np.linalg.norm(coords[m]-p3_est)<=0.55*L_v
                              and (u[0]*(coords[m,1]-p0[1])-u[1]*(coords[m,0]-p0[0]))>0]
                    if not br_cands:continue

                    for m in bl_cands:
                        for r in br_cands:
                            if r==m:continue
                            quad=np.float32([p0,coords[k],coords[r],coords[m]])
                            if not cv2.isContourConvex(quad.reshape(-1,1,2)):continue
                            H_w_mat=cv2.getPerspectiveTransform(src_4,quad)
                            if abs(np.linalg.det(H_w_mat))<1e-9:continue
                            H_inv=np.linalg.inv(H_w_mat)
                            # Check projective consistency of the 5th (orientation) dot.
                            t4_got=cv2.perspectiveTransform(np.float32([[coords[j]]]),H_inv)[0,0]
                            err_mm=float(np.linalg.norm(t4_got-t_pts[4]))
                            if err_mm>2.8:continue
                            # Check paper corners stay convex and finite under H.
                            c_proj=cv2.perspectiveTransform(corners_mm,H_w_mat)
                            if not np.all(np.isfinite(c_proj)) or not cv2.isContourConvex(c_proj.astype(np.float32)):
                                continue
                            # Check apparent dot diameter in mm is roughly 6mm.
                            mm_per_px=W_d/lu
                            est_diam_mm=float(np.median([d0,d4,diams[k],diams[m],diams[r]])*mm_per_px)
                            if not (2.8<=est_diam_mm<=11.5):continue
                            diam_spread=float(np.std([d0,d4,diams[k],diams[m],diams[r]])/max(d0,1.0))
                            score=err_mm+diam_spread*2.0+abs(est_diam_mm-6.0)*0.15
                            if score<best_score:
                                best_score=score
                                full_quad=(quad/scale).astype(np.float32)
                                H_full=cv2.getPerspectiveTransform(src_4,full_quad)
                                full_dots=np.array([p0,coords[k],coords[m],coords[r],coords[j]],dtype=np.float64)/scale
                                best=(H_full,full_dots)
        if best is not None and best_score<1.2:
            break
    return best


def _fit_edge_line_ransac(samples):
    """Fit t = a * u + b to (u, t, score) edge points with small slope |a| <= 0.08."""
    if len(samples)<12:return None
    u=np.array([s[0] for s in samples],dtype=np.float64)
    t=np.array([s[1] for s in samples],dtype=np.float64)
    w=np.array([s[2] for s in samples],dtype=np.float64)
    n=len(samples)
    best_inliers=None
    best_weight=-1.0
    step=max(1,n//22)
    idxs=list(range(0,n,step))
    for a_idx in range(len(idxs)):
        i=idxs[a_idx]
        for b_idx in range(a_idx+1,len(idxs)):
            j=idxs[b_idx]
            du=u[j]-u[i]
            if abs(du)<10.0:continue
            slope=(t[j]-t[i])/du
            if abs(slope)>0.08:continue
            intercept=t[i]-slope*u[i]
            res=np.abs(t-(slope*u+intercept))
            mask=res<=0.95
            wt=float(w[mask].sum())
            if wt>best_weight:
                best_weight=wt
                best_inliers=mask
    if best_inliers is None or int(best_inliers.sum())<12:
        return None
    pts=np.column_stack([u[best_inliers],t[best_inliers]]).astype(np.float32)
    vx,vy,x0,y0=cv2.fitLine(pts,cv2.DIST_HUBER,0,0.01,0.01).ravel()
    if abs(vx)<1e-6:return None
    slope=float(vy/vx)
    if abs(slope)>0.08:return None
    intercept=float(y0-slope*x0)
    final_mask=np.abs(t-(slope*u+intercept))<=1.0
    inlier_count=int(final_mask.sum())
    if inlier_count<12:return None
    return slope,intercept,inlier_count,float(np.median(w[final_mask]))


def _find_paper_edges_guided(rgb, paper, H_mm_to_img):
    """Find the 4 physical paper edges around the 5 detected dots and rectify.

    Returns (rectified_rgb, None) on success, or (None, (status, detail_message)).
    """
    w,h=paper
    pad=min(28.0,max(16.0,0.14*min(w,h)))
    s=min(6.0,2600.0/max(w+2*pad,h+2*pad))
    cw,ch=max(64,round((w+2*pad)*s)),max(64,round((h+2*pad)*s))

    # Map canonical padded canvas px -> canonical mm -> raw image px.
    M_canvas_to_mm=np.array([[1.0/s,0.0,-pad],[0.0,1.0/s,-pad],[0.0,0.0,1.0]],dtype=np.float64)
    M_canvas_to_img=H_mm_to_img@M_canvas_to_mm
    if abs(np.linalg.det(M_canvas_to_img))<1e-12:
        return None,('fail','无法建立透视变换，请正对整张校准纸重拍')
    M_img_to_canvas=np.linalg.inv(M_canvas_to_img)

    canvas=cv2.warpPerspective(rgb,M_img_to_canvas,(cw,ch),flags=cv2.INTER_LINEAR,borderMode=cv2.BORDER_REPLICATE)
    ones=np.full(rgb.shape[:2],255,dtype=np.uint8)
    valid=cv2.warpPerspective(ones,M_img_to_canvas,(cw,ch),flags=cv2.INTER_NEAREST,borderValue=0)
    # Keep erosion minimal (~0.3 mm) so tightly framed phone photos are not clipped.
    valid=cv2.erode(valid,np.ones((3,3),np.uint8))

    lab=cv2.cvtColor(canvas,cv2.COLOR_RGB2LAB).astype(np.float32)
    x0=margin(w);top=inset(h)

    def detect_side(name):
        # Define scanlines along axis u, stepping outward along coordinate t
        # (t = 0 is the nominal paper edge, t < 0 is inside paper, t > 0 is outside).
        n_lines=84
        if name in ('left','right'):
            u_vals=np.linspace(top+6.0,h-top-6.0,n_lines)
            in_start=min(24.0,max(9.0,(w-ruler_mm(paper))/2.0-8.0))
            ref_lo,ref_hi=x0-2.0,x0+10.0
        else:
            u_vals=np.linspace(max(x0+6.0,w*0.12),min(w-x0-6.0,w*0.88),n_lines)
            in_start=min(24.0,max(9.0,top-4.0))
            ref_lo,ref_hi=top-2.0,top+10.0
        out_limit=pad-3.0
        t_step=0.25
        t_vals=np.arange(-in_start,out_limit+1e-6,t_step,dtype=np.float64)
        n_t=len(t_vals)
        win_px=max(2,round(3.5/t_step))
        min_out_px=max(2,round(0.75/t_step))
        gap_px=max(1,round(0.5/t_step))

        samples=[]
        boundary_samples=[]
        deep_crop_deficits=[]
        valid_lines=0

        for u in u_vals:
            # Sample clean local white paper reference LAB color near this scanline.
            if name=='left':
                ref_xs=np.round((np.linspace(ref_lo,min(ref_hi,w*0.42),16)+pad)*s).astype(int)
                ref_ys=np.full_like(ref_xs,round((u+pad)*s))
                xs=np.round((-t_vals+pad)*s).astype(int)
                ys=np.full(n_t,round((u+pad)*s),dtype=int)
            elif name=='right':
                ref_xs=np.round((w-np.linspace(ref_lo,min(ref_hi,w*0.42),16)+pad)*s).astype(int)
                ref_ys=np.full_like(ref_xs,round((u+pad)*s))
                xs=np.round((w+t_vals+pad)*s).astype(int)
                ys=np.full(n_t,round((u+pad)*s),dtype=int)
            elif name=='top':
                ref_ys=np.round((np.linspace(ref_lo,min(ref_hi,h*0.42),16)+pad)*s).astype(int)
                ref_xs=np.full_like(ref_ys,round((u+pad)*s))
                ys=np.round((-t_vals+pad)*s).astype(int)
                xs=np.full(n_t,round((u+pad)*s),dtype=int)
            else:
                ref_ys=np.round((h-np.linspace(ref_lo,min(ref_hi,h*0.42),16)+pad)*s).astype(int)
                ref_xs=np.full_like(ref_ys,round((u+pad)*s))
                ys=np.round((h+t_vals+pad)*s).astype(int)
                xs=np.full(n_t,round((u+pad)*s),dtype=int)

            ref_ok=(ref_xs>=0)&(ref_xs<cw)&(ref_ys>=0)&(ref_ys<ch)
            if not np.any(ref_ok):continue
            ref_lab=lab[ref_ys[ref_ok],ref_xs[ref_ok]]
            bright_cut=np.percentile(ref_lab[:,0],45)
            clean_ref=ref_lab[ref_lab[:,0]>=bright_cut]
            if len(clean_ref)==0:clean_ref=ref_lab
            ref_color=np.median(clean_ref,axis=0)

            in_bounds=(xs>=0)&(xs<cw)&(ys>=0)&(ys<ch)
            v_line=np.zeros(n_t,dtype=bool)
            v_line[in_bounds]=valid[ys[in_bounds],xs[in_bounds]]>0
            valid_idx=np.flatnonzero(v_line)
            if len(valid_idx)<win_px+min_out_px+2:
                deep_crop_deficits.append(in_start)
                continue
            max_valid_k=int(valid_idx[-1])
            max_valid_t=float(t_vals[max_valid_k])
            if max_valid_t<-6.5:
                deep_crop_deficits.append(-max_valid_t)
            boundary_samples.append((float(u),max_valid_t,10.0))
            valid_lines+=1

            xs_c=np.clip(xs,0,cw-1);ys_c=np.clip(ys,0,ch-1)
            prof=lab[ys_c,xs_c]
            diff=prof-ref_color[None,:]
            dist=np.sqrt(diff[:,0]**2+(1.8*diff[:,1])**2+(1.8*diff[:,2])**2)
            k_g=np.array([-1,-2,0,2,1],dtype=np.float32)/6.0
            g0=np.convolve(prof[:,0],k_g,mode='same')
            g1=np.convolve(prof[:,1],k_g,mode='same')*1.8
            g2=np.convolve(prof[:,2],k_g,mode='same')*1.8
            grad=np.sqrt(g0*g0+g1*g1+g2*g2)

            csum=np.concatenate([[0.0],np.cumsum(dist)])
            lo_k=win_px+gap_px
            hi_k=min(n_t-min_out_px-gap_px,max_valid_k-min_out_px-gap_px+1)
            if hi_k<=lo_k+1:continue
            scores=np.zeros(n_t,dtype=np.float64)
            steps=np.zeros(n_t,dtype=np.float64)
            for k in range(lo_k,hi_k):
                if not v_line[k-gap_px]:continue
                out_end=min(k+gap_px+win_px,max_valid_k+1)
                out_len=out_end-(k+gap_px)
                if out_len<min_out_px:continue
                in_mean=(csum[k-gap_px]-csum[k-gap_px-win_px])/win_px
                out_mean=(csum[out_end]-csum[k+gap_px])/out_len
                step=out_mean-1.25*in_mean
                if step<6.0 or out_mean<8.5:continue
                paper_wt=math.exp(-((in_mean/14.0)**2))
                sc=float(grad[k])*step*paper_wt
                scores[k]=sc;steps[k]=step
            max_sc=float(scores.max())
            if max_sc<18.0:continue
            thresh=max(18.0,0.42*max_sc)
            peak_k=int(np.argmax(scores))
            for k in range(lo_k+1,hi_k-1):
                if scores[k]>=thresh and scores[k]>=scores[k-1] and scores[k]>=scores[k+1]:
                    peak_k=k
                    break
            t_hat=float(t_vals[peak_k])
            if 0<peak_k<n_t-1:
                y_l,y_m,y_r=scores[peak_k-1],scores[peak_k],scores[peak_k+1]
                den=y_l-2*y_m+y_r
                if abs(den)>1e-9:
                    delta=max(-0.5,min(0.5,0.5*(y_l-y_r)/den))
                    t_hat+=delta*t_step
            samples.append((float(u),t_hat,float(steps[peak_k])))

        # 1) Prefer a verified paper-to-background edge inside the frame.
        fit=_fit_edge_line_ransac(samples)
        if fit is not None and fit[2]>=max(16,int(valid_lines*0.26)):
            return ('edge',fit)
        # 2) If this edge is genuinely cut off deep inside the sheet, report how many mm are missing.
        if len(deep_crop_deficits)>n_lines*0.45:
            return ('cropped',float(np.median(deep_crop_deficits)))
        # 3) Flush-edge fallback: paper edge sits right at the image border (e.g. tight phone framing or scanner crop).
        if len(boundary_samples)>=max(18,int(n_lines*0.45)):
            med_b=float(np.median([b[1] for b in boundary_samples]))
            if -6.5<=med_b<=8.5:
                bfit=_fit_edge_line_ransac(boundary_samples)
                if bfit is not None and bfit[2]>=max(16,int(len(boundary_samples)*0.65)):
                    return ('boundary',bfit)
        return ('weak',None)

    edge_labels={'left':'左边','right':'右边','top':'上边','bottom':'下边'}
    results={side:detect_side(side) for side in ('left','right','top','bottom')}
    cropped=[(edge_labels[k],val) for k,(st,val) in results.items() if st=='cropped']
    if cropped:
        detail='、'.join(f'{lbl}（约缺 {val:.0f} mm）' if val else lbl for lbl,val in cropped)
        return None,('cropped',f'照片中缺少完整纸边：{detail}，请将整张校准纸（四个纸角）完整拍进画面后重试')
    weak=[edge_labels[k] for k,(st,_) in results.items() if st not in ('edge','boundary')]
    if weak:
        return None,('weak',f'未能清晰识别校准纸的{"、".join(weak)}（背景与白纸颜色过近或有遮挡），请平放在深色或木色桌面、露出四边后重拍')
    edge_count=sum(1 for st,_ in results.values() if st=='edge')
    used_boundary=edge_count<4

    # An image boundary alone cannot distinguish a flush edge from a small crop.
    # Compare opposite edges in dot coordinates so a common printer shift cancels.
    for first,second,span in (('left','right',h),('top','bottom',w)):
        if {results[first][0],results[second][0]} != {'edge','boundary'}:continue
        missing=next(side for side in (first,second) if results[side][0]=='boundary')
        offsets=[results[side][1][:2] for side in (first,second)]
        if sum(a*span/2+b for a,b in offsets)<-2.4:
            return None,('cropped',f'无法确认校准纸的{edge_labels[missing]}是否完整，请露出四边后重拍')

    # Convert fitted (slope, intercept) lines into canonical mm equations:
    # left:   x = -t = -(a_l*y + b_l)  =>  x + a_l*y = -b_l
    # right:  x = w + (a_r*y + b_r)    =>  x - a_r*y = w + b_r
    # top:    y = -t = -(a_t*x + b_t)  =>  a_t*x + y = -b_t
    # bottom: y = h + (a_b*x + b_b)    => -a_b*x + y = h + b_b
    a_l,b_l=results['left'][1][:2]
    a_r,b_r=results['right'][1][:2]
    a_t,b_t=results['top'][1][:2]
    a_b,b_b=results['bottom'][1][:2]

    def intersect(lx_a,lx_c,ly_a,ly_c):
        det=1.0-lx_a*ly_a
        if abs(det)<1e-6:return None
        x=(lx_c-lx_a*ly_c)/det
        y=(ly_c-ly_a*lx_c)/det
        return (x,y)

    c_tl=intersect(a_l,-b_l,a_t,-b_t)
    c_tr=intersect(-a_r,w+b_r,a_t,-b_t)
    c_br=intersect(-a_r,w+b_r,-a_b,h+b_b)
    c_bl=intersect(a_l,-b_l,-a_b,h+b_b)
    if any(c is None for c in (c_tl,c_tr,c_br,c_bl)):
        return None,('fail','纸张四边交点异常，请重新对正拍摄')

    corners_mm=np.array([c_tl,c_tr,c_br,c_bl],dtype=np.float64)
    w_top=float(np.linalg.norm(corners_mm[1]-corners_mm[0]))
    w_bot=float(np.linalg.norm(corners_mm[2]-corners_mm[3]))
    h_left=float(np.linalg.norm(corners_mm[3]-corners_mm[0]))
    h_right=float(np.linalg.norm(corners_mm[2]-corners_mm[1]))
    w_meas=0.5*(w_top+w_bot);h_meas=0.5*(h_left+h_right)
    dim_tol=0.065 if used_boundary else 0.10
    if not ((1.0-dim_tol)<=w_meas/w<=(1.0+dim_tol) and (1.0-dim_tol)<=h_meas/h<=(1.0+dim_tol)) or abs(w_top-w_bot)/w>0.08 or abs(h_left-h_right)/h>0.08:
        return None,('mismatch',f'识别到的纸张外框尺寸与 {w:g}×{h:g} mm 不符（实测约 {w_meas:.0f}×{h_meas:.0f} mm），请把整张纸平放在背景对比清晰的桌面上、露出完整四边重拍')

    corners_img=cv2.perspectiveTransform(corners_mm.astype(np.float32).reshape(-1,1,2),H_mm_to_img).reshape(4,2)
    out_s=min(6.0,2400.0/max(w,h))
    out_w,out_h=max(64,round(w*out_s)),max(64,round(h*out_s))
    dst=np.float32([[0,0],[out_w-1,0],[out_w-1,out_h-1],[0,out_h-1]])
    M_rect=cv2.getPerspectiveTransform(corners_img.astype(np.float32),dst)
    rectified=cv2.warpPerspective(rgb,M_rect,(out_w,out_h),flags=cv2.INTER_LINEAR,borderMode=cv2.BORDER_REPLICATE)
    return (rectified,edge_count),None


def _order_quad_corners(pts):
    pts=np.asarray(pts,dtype=np.float32).reshape(4,2)
    s=pts.sum(axis=1);d=np.diff(pts,axis=1).ravel()
    return np.array([pts[np.argmin(s)],pts[np.argmin(d)],pts[np.argmax(s)],pts[np.argmax(d)]],dtype=np.float32)


def _find_quad_fallback(rgb, paper):
    """Fallback global white-paper contour detector for phone photos."""
    H_img,W_img=rgb.shape[:2]
    scale=min(1.0,900.0/max(H_img,W_img))
    work=cv2.resize(rgb,(max(16,round(W_img*scale)),max(16,round(H_img*scale))),interpolation=cv2.INTER_AREA) if scale<1.0 else rgb
    H_w,W_w=work.shape[:2]
    lab=cv2.cvtColor(work,cv2.COLOR_RGB2LAB).astype(np.float32)
    L=lab[:,:,0]
    chroma=np.hypot(lab[:,:,1]-128.0,lab[:,:,2]-128.0)
    whiteness=np.clip(L-1.2*chroma,0,255).astype(np.uint8)
    gray=cv2.cvtColor(work,cv2.COLOR_RGB2GRAY)

    masks=[]
    for src in (whiteness,gray):
        blur=cv2.GaussianBlur(src,(5,5),0)
        _,otsu=cv2.threshold(blur,0,255,cv2.THRESH_BINARY+cv2.THRESH_OTSU)
        masks.append(otsu)
        for q in (45,60,72):
            thr=float(np.percentile(blur,q))
            masks.append((blur>=thr).astype(np.uint8)*255)
        for lo,hi in ((30,100),(50,150)):
            edges=cv2.Canny(blur,lo,hi)
            masks.append(cv2.dilate(edges,np.ones((5,5),np.uint8)))

    w,h=paper
    out_s=min(5.0,2200.0/max(w,h))
    out_w,out_h=max(64,round(w*out_s)),max(64,round(h*out_s))
    dst=np.float32([[0,0],[out_w-1,0],[out_w-1,out_h-1],[0,out_h-1]])

    seen=[]
    for m in masks:
        closed=cv2.morphologyEx(m,cv2.MORPH_CLOSE,np.ones((9,9),np.uint8))
        cnts,_=cv2.findContours(closed,cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)
        for cnt in sorted(cnts,key=cv2.contourArea,reverse=True)[:3]:
            area=cv2.contourArea(cnt)
            if area<0.15*H_w*W_w or area>0.97*H_w*W_w:continue
            hull=cv2.convexHull(cnt)
            peri=cv2.arcLength(hull,True)
            for eps in (0.02,0.035,0.05):
                approx=cv2.approxPolyDP(hull,eps*peri,True)
                if len(approx)!=4 or not cv2.isContourConvex(approx):continue
                quad=_order_quad_corners(approx)/scale
                # Deduplicate similar quads.
                if any(np.max(np.abs(quad-prev))<18.0/scale for prev in seen):break
                seen.append(quad)
                # Try all 4 corner rotations so sideways/upside-down photos work too.
                for rot in range(4):
                    q_rot=np.roll(quad,-rot,axis=0)
                    qw=0.5*(np.linalg.norm(q_rot[1]-q_rot[0])+np.linalg.norm(q_rot[2]-q_rot[3]))
                    qh=0.5*(np.linalg.norm(q_rot[3]-q_rot[0])+np.linalg.norm(q_rot[2]-q_rot[1]))
                    if qh<=1 or not (0.65<=((qw/qh)/(w/h))<=1.55):continue
                    M=cv2.getPerspectiveTransform(q_rot,dst)
                    rect=cv2.warpPerspective(rgb,M,(out_w,out_h),flags=cv2.INTER_LINEAR,borderMode=cv2.BORDER_REPLICATE)
                    shifts,_=_measure_rectified(rect,paper,px_per_mm=out_s,from_photo=True)
                    if shifts is not None:
                        return shifts,{'source':'photo','rotated':rot*90}
                break
    return None


def _visible_desk_margin(rgb):
    """A photo can have the exact paper aspect ratio while still showing the desk."""
    thumb=cv2.resize(rgb,(256,256),interpolation=cv2.INTER_AREA).astype(np.int16)
    # Compare the outer edge with the adjacent paper, ignoring corners and isolated ink.
    for axis in (thumb,thumb.swapaxes(0,1)):
        for side in (axis,axis[::-1]):
            contrast=side[12,48:208]-side[0,48:208]
            if np.median(np.max(contrast,axis=1))>24:return True
    return False


def measure_with_info(rgb, paper):
    """Measure calibration shifts from either a full-page scan or a phone photo."""
    w,h=paper
    height,width=rgb.shape[:2]
    ratio=width/height
    target_ratio=w/h
    direct_err=None
    full_page=not _visible_desk_margin(rgb)

    # 1) Direct full-page scan path (upright).
    if full_page and abs(ratio/target_ratio-1)<=.035:
        shifts,direct_err=_measure_rectified(rgb,paper,px_per_mm=5.0,from_photo=False)
        if shifts is not None:
            return shifts,{'source':'scan','rotated':0}

    # 2) Direct full-page scan rotated 90° CW/CCW (when paper is non-square).
    if full_page and abs(w-h)>1e-3 and abs((height/width)/target_ratio-1)<=.035:
        for code,deg in ((cv2.ROTATE_90_CLOCKWISE,90),(cv2.ROTATE_90_COUNTERCLOCKWISE,270)):
            shifts,_=_measure_rectified(cv2.rotate(rgb,code),paper,px_per_mm=5.0,from_photo=False)
            if shifts is not None:
                return shifts,{'source':'scan','rotated':deg}

    # 3) Phone photo path: locate 5 dots first, then fit the 4 physical paper edges.
    photo_err=None
    found=_find_constellation_in_photo(rgb,paper)
    if found is not None:
        H_mm_to_img,dot_pts=found
        guided_res,photo_err=_find_paper_edges_guided(rgb,paper,H_mm_to_img)
        if guided_res is not None:
            rectified,edge_count=guided_res
            # Keep upright full-page 180° flipped scans rejected unless real desk edges prove it's a desk photo.
            if not (direct_err and direct_err[0]=='upside_down' and edge_count<2):
                shifts,rect_err=_measure_rectified(rectified,paper,px_per_mm=min(6.0,2400.0/max(w,h)),from_photo=True)
                if shifts is not None:
                    vec=dot_pts[1]-dot_pts[0]
                    deg=int((round(math.degrees(math.atan2(vec[1],vec[0]))/90.0)*90)%360)
                    return shifts,{'source':'photo','rotated':deg}
                photo_err=rect_err

    # 4) A contour clipped by the frame cannot disprove a detected crop.
    if not (direct_err and direct_err[0]=='upside_down') and not (photo_err and photo_err[0]=='cropped'):
        fallback=_find_quad_fallback(rgb,paper)
        if fallback is not None:
            return fallback

    # 5) Raise the most specific diagnostic error available.
    if direct_err and direct_err[0]=='upside_down':
        raise ValueError(direct_err[1])
    if photo_err is not None:
        code,msg=photo_err
        if code=='cropped' and abs(ratio/target_ratio-1)>.035:
            hint='（若是扫描件，请检查是否默认选了 Letter 纸型或开了自动裁边）' if abs(ratio-215.9/279.4)<.05 else ''
            raise ValueError(f'{msg}；当前图宽高比 {ratio:.2f}，目标 {w:g}×{h:g} mm 为 {target_ratio:.2f}{hint}')
        raise ValueError(msg)
    if direct_err is not None:
        raise ValueError(direct_err[1])
    raise ValueError(
        f'未能在图片中识别完整校准纸与五个圆点（当前图 {width}×{height}，宽高比 {ratio:.2f}，'
        f'目标 {w:g}×{h:g} mm 为 {target_ratio:.2f}）。手机拍照请平放在深色或木色桌面、拍全四个纸角且勿裁切。'
    )


def measure(rgb,paper):
    return measure_with_info(rgb,paper)[0]


def read_calibration_detail(pages,paper):
    from core.geometry import decode
    if not 1<=len(pages)<=2:raise ValueError('请只放一张校准纸')
    if len(pages)==1:return measure_with_info(decode(pages[0]),paper)
    valid=[]
    last_err=None
    for page in pages:
        try:valid.append(measure_with_info(decode(page),paper))
        except ValueError as exc:last_err=exc
    if len(valid)!=1:
        if not valid and last_err is not None:raise last_err
        raise ValueError('请仅保留一面带五个圆点的校准纸，另一面留空')
    return valid[0]


def read_calibration(pages,paper):
    return read_calibration_detail(pages,paper)[0]


def profile(settings,side,paper,values=False):
    path=default_print_dir()/'paper_profiles.json'
    key=json.dumps([settings.get('printer_name',''),settings.get('scanner_profile',''),list(map(float,paper)),side])
    data=json.loads(path.read_text('utf8')) if path.exists() else {}
    if values is not False:
        if values is None:data.pop(key,None)
        else:data[key]=validate_profile(values,paper)
        path.parent.mkdir(parents=True,exist_ok=True)
        tmp=path.with_suffix('.tmp')
        tmp.write_text(json.dumps(data),encoding='utf8')
        os.replace(tmp,path)
    return validate_profile(data[key],paper) if key in data else None
