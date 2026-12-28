"""Align each sheet against printed template content before sending any image."""
import cv2
import numpy as np

from core.geometry import decode
from core.ink import _supported
from core.marks import valid_box
from core.reference_pair import STUDENT_REFERENCE


def check_coverage(template, aligned, reg, questions):
    reference=template if isinstance(template,np.ndarray) else decode(template)
    if (aligned if isinstance(aligned,np.ndarray) else decode(aligned)).shape!=reference.shape:
        raise ValueError('对齐图尺寸与空白模板不一致')
    coverage=_supported(reference,reg)>0
    if coverage.all():return
    import math
    h,w=coverage.shape
    covered=cv2.dilate(coverage.astype('uint8'),None)>0
    dark=cv2.cvtColor(reference,cv2.COLOR_RGB2GRAY)<160
    missing=[]
    def region(box,pad=0):
        x,y,u,v=box
        return np.s_[max(0,math.floor((y-pad)*h)):min(h,math.ceil((v+pad)*h)),
                     max(0,math.floor((x-pad)*w)):min(w,math.ceil((u+pad)*w))]
    for q in questions:
        label=q.get('label') or q['id']
        box=q.get('write_box') or q.get('bbox')
        if valid_box(box) and not covered[region(box,.0015)].all():
            missing.append(f'{label} 答题区')
        for key in ('number_bbox','prompt_bbox'):
            if not valid_box(q.get(key)):continue
            roi=region(q[key])
            printed=dark[roi]
            absent=(printed & ~covered[roi]).sum()
            if absent>max(2,printed.sum()*.008) or (not printed.any() and not covered[roi].all()):
                missing.append(f'{label} '+('题号' if key=='number_bbox' else '题干'))
    if missing:
        raise ValueError('题目超出扫描范围：'+'、'.join(missing)+'。请保留题区后重扫')
    reg['alignment_note']='部分题区之外的纸边超出扫描范围，已核对全部题目和答题区'


class _CardPrintMismatch(ValueError):
    """Corner geometry fits, but the interior print contradicts that fit."""


def _card_gray(rgb):
    return cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY) if rgb.ndim == 3 else rgb


def register_corner_fiducials(template, scan):
    """Fit printed corner blocks, then verify the warp on independent interior print."""
    from core.geometry import encode, warp_registered
    a = template if isinstance(template, np.ndarray) else decode(template)
    b = scan if isinstance(scan, np.ndarray) else decode(scan)
    h, w = a.shape[:2]
    sh, sw = b.shape[:2]
    if not .8 <= (sw / sh) / (w / h) <= 1.25:
        raise ValueError('纸面比例不一致')

    def find_four_corners(rgb, expected=None):
        ih, iw = rgb.shape[:2]
        dx, dy = round(iw * .20), round(ih * .18)
        blocks = []
        for i, (x0, y0) in enumerate(((0, 0), (iw-dx, 0), (0, ih-dy), (iw-dx, ih-dy))):
            mask = (_card_gray(rgb[y0:y0+dy, x0:x0+dx]) < 110).astype('uint8')
            _, labels, stats, centers = cv2.connectedComponentsWithStats(mask)
            candidates = []
            for k, (x, y, bw, bh, area) in enumerate(stats[1:], 1):
                if not (.007*iw <= bw <= .10*iw and .003*ih <= bh <= .04*ih):
                    continue
                # A clipped bar, hollow option frame or text outline is not a solid block.
                if x == 0 or y == 0 or x+bw == dx or y+bh == dy or area < .58*bw*bh:
                    continue
                component = (labels[y:y+bh, x:x+bw] == k).astype('uint8')
                _, (u, v), angle = cv2.minAreaRect(cv2.findNonZero(component))
                if abs(angle) > 45:
                    u, v = v, u
                u, v = u+1, v+1
                if not .60 <= u/v <= 6.5 or area < .80*u*v:
                    continue
                cx, cy = centers[k] + [x0, y0]
                block = np.array([cx, cy, u, v])
                # Prefer outer page marks to filled bubbles. On the scan, compare
                # with the corresponding corner, never with the other three bars.
                if expected is None:
                    score = min(cx, iw-cx)/iw + min(cy, ih-cy)/ih
                else:
                    delta = np.abs(block - expected[i])
                    score = delta[0]/iw + delta[1]/ih + .10*sum(delta[2:]/expected[i, 2:])
                candidates.append((score, block))
            if not candidates:
                raise ValueError('无四角定位块' if expected is None else '扫描件缺少四角定位块')
            blocks.append(min(candidates, key=lambda c: c[0])[1])
        return np.float32(blocks)

    src = find_four_corners(a)
    expected = src * [sw/w, sh/h, sw/w, sh/h]
    dst = find_four_corners(b, expected)
    if np.max(np.abs(dst[:, :2] - expected[:, :2]) / [sw, sh]) > .14:
        raise ValueError('四角定位块位置分布不一致')
    H = cv2.getPerspectiveTransform(src[:, :2].copy(), dst[:, :2].copy())
    # Predict each bar's dimensions from the local perspective, including DPI
    # and margin changes. The four bars may intentionally encode orientation.
    axes = src[:, None, :2] + np.eye(2, dtype=np.float32) * src[:, None, 2:]
    projected = cv2.perspectiveTransform(axes, H) - dst[:, None, :2]
    sizes = np.linalg.norm(projected, axis=2)
    if not np.isfinite(sizes).all() or np.any(abs(sizes - dst[:, 2:]) > np.maximum(2, .26*sizes)):
        raise ValueError('对应角的定位块尺寸不一致')
    reg = dict(source_size=[w, h], target_size=[sw, sh], inliers=4,
               mode='corner_fiducials', homography=H.tolist())
    aligned = warp_registered(b, reg, (w, h), border=(255, 255, 255))
    errors = _verify_card_print(a, aligned)
    reg.update(heldout_tiles=len(errors), heldout_p95_px=float(np.percentile(errors, 95)))
    return encode(aligned), reg


def _verify_card_print(reference, aligned):
    # The same corner pattern can be used on several pages. Independently
    # measure interior print offsets in disjoint tiles, excluding the header.
    ga, gb = _card_gray(reference), _card_gray(aligned)
    h, w = ga.shape
    radius = max(3, round(.005*w))
    xs = np.linspace(.08*w, .92*w, 8).astype(int)
    ys = np.linspace(.16*h, .88*h, 9).astype(int)
    errors = []
    printed_rows = verified_rows = strong = total = 0
    missing_row = False
    for y, v in zip(ys, ys[1:]):
        count = matches = 0
        for x, u in zip(xs, xs[1:]):
            patch = ga[y:v, x:u]
            # Blank areas and uninterrupted ruling cannot identify a page.
            if (patch < 180).mean() < .004 or any(
                    cv2.Sobel(patch, cv2.CV_16S, dx, dy).std() < 15 for dx, dy in ((1, 0), (0, 1))):
                continue
            count += 1
            window = gb[y-radius:v+radius, x-radius:u+radius]
            scores = cv2.matchTemplate(window, patch, cv2.TM_CCOEFF_NORMED)
            _, score, _, (i, j) = cv2.minMaxLoc(scores)
            error = np.hypot(i-radius, j-radius)
            # Filling an option lowers its correlation even at the right location.
            if score >= .44 and error <= max(1.6, .002*w):
                errors.append(error)
                matches += 1
                strong += score >= .60
        missing_row |= count >= 2 and matches == 0
        total += count
        printed_rows += count > 0
        verified_rows += matches > 0
    if total < 4 or printed_rows < 2:
        raise ValueError('四角对齐后可验证的印刷图样不足')
    if missing_row or len(errors) < .70*total or strong < .50*total or verified_rows < 2:
        raise _CardPrintMismatch('四角对齐后内部版面不匹配')
    return errors


def register_print_tiles(template, scan):
    """Recover small feed offsets from distinctive printed patches across the page."""
    import numpy as np
    from core.geometry import encode
    a,b=decode(template),decode(scan)
    h,w=a.shape[:2];sh,sw=b.shape[:2]
    if abs((sw/sh)/(w/h)-1)>.05:raise ValueError('纸面比例不一致')
    def gray(im):return cv2.cvtColor(im,cv2.COLOR_RGB2GRAY)
    src=gray(a);dst=cv2.resize(gray(b),(w,h))
    points=[];matches=[]
    for cy in np.linspace(.08*h,.94*h,13).astype(int):
        for cx in np.linspace(.09*w,.91*w,11).astype(int):
            dx,dy=round(w*.049),round(h*.022)
            x,y=cx-dx,cy-dy;patch=src[y:cy+dy,x:cx+dx]
            if (patch<155).mean()<.035 or patch.std()<30:continue
            ax=max(0,x-round(w*.065));ay=max(0,y-round(h*.055))
            search=dst[ay:cy+dy+round(h*.055),ax:cx+dx+round(w*.065)]
            scores=cv2.matchTemplate(search,patch,cv2.TM_CCOEFF_NORMED)
            _,score,_,(u,v)=cv2.minMaxLoc(scores)
            if score<.68:continue
            scores[max(0,v-5):v+6,max(0,u-5):u+6]=-1
            if score-scores.max()<.055:continue
            points.append([cx,cy]);matches.append([ax+u+dx,ay+v+dy])
    def reject():raise ValueError('未能在全页独立验证印刷图块')
    if len(points)<10:reject()
    pts=np.float32(points);targets=np.float32(matches)
    check=np.arange(len(pts))%3==1
    # A feeder can introduce slight perspective. Both transforms must predict
    # independently matched print in every vertical third of the page.
    corners=np.float32([[0,0],[w,0],[w,h],[0,h]])
    for perspective in (False,True):
        if perspective:
            M,_=cv2.findHomography(pts[~check],targets[~check],cv2.RANSAC,3)
            transform=cv2.perspectiveTransform
        else:
            M,_=cv2.estimateAffine2D(pts[~check],targets[~check],method=cv2.RANSAC,ransacReprojThreshold=3)
            transform=cv2.transform
        if M is None:continue
        displacement=(transform(corners[None],M)[0]-corners)/[w,h]
        if not np.isfinite(displacement).all() or np.max(np.abs(displacement))>.08:continue
        errors=np.linalg.norm(transform(pts[None],M)[0]-targets,axis=1)
        good=errors<3.5;held=check & good
        if (held.sum()<4 or held.sum()<.75*check.sum() or good.sum()<.75*len(pts) or
            np.ptp(pts[good,0])<.45*w or np.ptp(pts[good,1])<.60*h or np.ptp(pts[held,1])<.45*h):continue
        if any((held & (pts[:,1]>=low*h) & (pts[:,1]<high*h)).sum()<2
               for low,high in ((0,1/3),(1/3,2/3),(2/3,1))):continue
        reg=dict(source_size=[w,h],target_size=[sw,sh],inliers=int(good.sum()),
                 heldout_p95_px=float(np.percentile(errors[held],95)),mode='printed_tiles')
        if perspective:
            M=np.diag([sw/w,sh/h,1])@M
            reg['homography']=M.tolist()
            aligned=cv2.warpPerspective(b,np.linalg.inv(M),(w,h),borderValue=(255,255,255))
        else:
            M=np.diag([sw/w,sh/h])@M
            reg['matrix']=M.tolist()
            aligned=cv2.warpAffine(b,cv2.invertAffineTransform(M),(w,h),borderValue=(255,255,255))
        return encode(aligned),reg
    reject()


def prepare_submission(templates,submission,questions,progress=lambda _:None):
    from core.pdf_reference import fit_reference,register_clean
    from core.alignment_refinement import refine_alignment
    from core.local_alignment import refine_print_near_answers
    from core.geometry import register,encode
    mapping=submission['mapping']
    pages=submission['pages']
    from core.scan_size import scan_problem,dimensions
    if issue:=scan_problem(templates,teacher=True):raise ValueError('教师卷'+issue)
    if issue:=scan_problem(pages):raise ValueError('待补扫：'+issue)
    if not mapping or len(mapping)!=len(pages) or len(set(mapping))!=len(mapping) or any(not 1<=p<=len(templates) for p in mapping):
        raise ValueError('扫描页和模板页未正确配对，请核对正反面及张数')
    if submission.get('batch_id') and set(mapping)!=set(range(1,len(templates)+1)) and submission.get('confirmed_template_pages')!=mapping:
        raise ValueError('此批次未扫齐模板对应的正反面，整份未发送给模型')
    prepared={}
    for side,scan in zip(mapping,pages):
        template=templates[side-1];basis=template.get('clean_reference') or template
        description='学生原卷纸面' if template.get('reference_kind')==STUDENT_REFERENCE else '空白模板'
        progress(f'第{side}面：对齐并裁到{description}')
        relevant=[q for q in questions if q['page']==side]
        arrays=decode(basis),decode(scan)
        coverage_basis=arrays[0] if template.get('teacher_layout') or basis is template else template
        card=any(q.get('omr_boxes') for q in relevant)
        def feed_align(basis,scan):
            a,b=arrays
            h,w=a.shape[:2];sh,sw=b.shape[:2]
            reasons=[]
            def approved_candidate(reg):
                dense=card and reg.get('inliers',0)>=30
                try:
                    aligned,checked=refine_alignment(basis,scan,reg,relevant,arrays=arrays,raw=True,dense=dense)
                except ValueError:
                    if not dense:raise
                    aligned,checked=refine_alignment(basis,scan,reg,relevant,arrays=arrays,raw=True)
                check_coverage(coverage_basis,aligned,checked,relevant)
                return aligned,checked
            # Same paper dimensions give a second rough seed when a distorted
            # band happens to dominate the global feature fit.
            seeds=[]
            try:
                _,reg,_=fit_reference(basis,scan,provisional=True,arrays=arrays)
                seeds.append(reg)
            except (ValueError,cv2.error) as exc:reasons.append(str(exc))
            if abs(sw/w-1)<.035 and abs(sh/h-1)<.035:
                seeds.append(dict(matrix=[[sw/w,0,0],[0,sh/h,0]],source_size=[w,h],target_size=[sw,sh]))
            for reg in seeds:
                try:return approved_candidate(reg)
                except (ValueError,cv2.error) as exc:reasons.append(str(exc))
            try:
                _,reg,_=fit_reference(basis,scan,provisional=True,rotation=180,arrays=arrays)
                return approved_candidate(reg)
            except (ValueError,cv2.error) as exc:reasons.append(str(exc))
            raise ValueError(next((r for r in reasons if '超出扫描范围' in r),
                                  next((r for r in reasons if '试题' in r),reasons[0])))
        faults=[]
        verify_card_print=False
        methods=(register_clean,register,register_print_tiles)
        fallback=(feed_align,)+methods if card else methods+(feed_align,)
        for method in (register_corner_fiducials,)+fallback:
            try:
                aligned,reg=(method(basis,scan,arrays=arrays) if method is register_clean
                             else method(arrays[0],arrays[1]) if method is register_corner_fiducials
                             else method(basis,scan))
                if method in (register_clean,register) and reg.get('heldout_p95_px',reg.get('residual_px',0))>2.5 and relevant:
                    # When broad feature evidence shows a borderline fit, try
                    # to substantiate/localize the offset with printed tiles.
                    aligned,reg=refine_alignment(basis,scan,reg,relevant,arrays=arrays,raw=True)
                check_coverage(coverage_basis,aligned,reg,relevant)
                improved,candidate=refine_print_near_answers(basis,scan,aligned,reg,relevant,arrays=arrays)
                if candidate is not reg:
                    try:
                        check_coverage(coverage_basis,improved,candidate,relevant)
                    except ValueError:
                        pass  # Keep the previously verified transform.
                    else:
                        aligned,reg=improved,candidate
                if verify_card_print:
                    # A different page can share both the four bars and the
                    # printed question numbers. Require the fallback to resolve
                    # the earlier contradiction on the actual corrected image.
                    _verify_card_print(arrays[0], aligned if isinstance(aligned,np.ndarray) else decode(aligned))
                if isinstance(aligned,np.ndarray):aligned=encode(aligned)
                reg['mode']=reg.get('mode','registered')
                reg['accepted']=True
                reg['alignment_checked']=True
                if scan.get('scan_mm'):
                    reg['scan_mm']=scan['scan_mm'][:]
                    if scan.get('scan_policy') in ('fit','verify'):
                        reg['alignment_note']=(reg.get('alignment_note','')+' 实扫 '+dimensions(scan)+'，已按模板印刷内容对齐。').strip()
                if template.get('reference_kind')==STUDENT_REFERENCE:reg['reference_kind']=STUDENT_REFERENCE
                aligned['name']=f'第{side}面 · 已对齐并裁到{description}'
                aligned['pdf_mm']=template.get('pdf_mm')
                prepared[side]=(aligned,reg)
                break
            except (ValueError,cv2.error) as exc:
                if isinstance(exc,_CardPrintMismatch):verify_card_print=True
                faults.append(str(exc))
        else:
            why=next((f for f in faults if '超出扫描范围' in f or '缺少模板印刷内容' in f),faults[-1])
            detail=('实扫 '+dimensions(scan)+'。') if scan.get('scan_mm') else ''
            raise ValueError(f'第{side}面对齐未通过，整份未发送给模型。{detail}{why}；请核对本面页序、纸边和进纸方向。')
    return prepared


def _label_header(template):
    # Cached printed labels work even on worksheets without horizontal rules.
    rows=(template.get('local_ocr') or {}).get('rows',[])
    boxes=[r['box'] for r in rows if valid_box(r.get('box')) and r['box'][1]<.28
           and str(r.get('text','')).strip(' ：:').replace(' ','') in ('姓名','名字','学号','座号')]
    if boxes and max(b[3] for b in boxes)-min(b[1] for b in boxes)<.075:
        return [0,max(0,min(b[1] for b in boxes)-.035),1,min(1,max(b[3] for b in boxes)+.035)]
    return None


def roster_front(template, submission, questions, aligned=None):
    """Use verified template coordinates if available; raw front is a local fallback."""
    from core.geometry import encode
    from core.marks import valid_box

    if 1 not in submission.get('mapping', ()):
        raise ValueError('缺少原卷正面')
    raw = submission['pages'][submission['mapping'].index(1)]
    if raw.get('scan_policy')=='rescan':
        raise ValueError('正面尺寸异常，补扫后再识别卷头')
    if aligned is None and template and not template.get('header_box') and any(q.get('omr_boxes') for q in questions):
        # A readable header does not depend on the grading alignment passing.
        from core.card_layout import header_region
        image=decode(raw)
        detected=header_region(image)
        if valid_box(detected):
            h,w=image.shape[:2]
            return encode(image[int(detected[1]*h):round(detected[3]*h)], '卷头姓名与学号')
    if aligned is None and template:
        try:
            aligned, _ = prepare_submission([template], {'mapping':[1], 'pages':[raw]},
                                            [q for q in questions if q['page'] == 1])[1]
        except (ValueError, cv2.error):
            pass
    box = (template or {}).get('header_box') if aligned is not None else None
    if not valid_box(box):
        box = [0,0,1,.14]
        # A labeled name/number row may be below a multi-line title.
        if template and aligned is not None and not template.get('header_box'):
            from core.card_layout import header_region
            box=header_region(decode(template)) or _label_header(template) or box
        elif template and aligned is None:
            from core.card_layout import header_region
            box=header_region(decode(raw)) or header_region(decode(template)) or _label_header(template) or box
    image = decode(aligned if aligned is not None else raw)
    h,w = image.shape[:2]
    x,y,u,v = box
    return encode(image[int(y*h):max(int(y*h)+1,round(v*h)),
                        int(x*w):max(int(x*w)+1,round(u*w))], '卷头姓名与学号')
