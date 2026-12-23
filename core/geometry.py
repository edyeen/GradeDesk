"""Template pixels -> scan pixels, then paper millimetres. No model coordinates for checks."""
import base64, io, math
import cv2
import numpy as np
from PIL import Image
from core.image_store import cached_rgb

def decode(page):
    return np.array(cached_rgb(page))

def encode(a, name='已对齐页面'):
    # Internal processing stays lossless; exact pixels are required by
    # alignment, privacy masks, print-frame recovery and annotated overlays.
    f=io.BytesIO(); Image.fromarray(a).save(f,format='PNG',compress_level=2)
    return {'name':name,'image':base64.b64encode(f.getvalue()).decode(),'pdf_mm':None}

def print_gray(im):
    """Suppress coloured annotation when measuring printed features."""
    r,g,b=cv2.split(im)
    mask=cv2.subtract(cv2.max(cv2.max(r,g),b),cv2.min(cv2.min(r,g),b))>45
    gray=cv2.cvtColor(im,cv2.COLOR_RGB2GRAY)
    gray[mask]=255
    return gray


def warp_registered(image,reg,size,*,flags=cv2.INTER_LINEAR,border=0):
    """Sample the original scan once into template coordinates."""
    matrix=np.asarray(reg.get('homography') or reg['matrix'],np.float64)
    if not reg.get('feed_bands') and not reg.get('print_offset_grid'):
        if matrix.shape==(3,3):
            return cv2.warpPerspective(image,matrix,size,flags=flags|cv2.WARP_INVERSE_MAP,borderValue=border)
        return cv2.warpAffine(image,matrix,size,flags=flags|cv2.WARP_INVERSE_MAP,borderValue=border)
    from core.alignment_refinement import band_offsets
    w,h=size
    # Bound peak memory for concurrent full-resolution colour scans.
    out=np.empty((h,w)+image.shape[2:],dtype=image.dtype)
    grid=np.asarray(reg.get('print_offset_grid',[]),np.float32)
    for top in range(0,h,128):
        bottom=min(top+128,h)
        x,y=np.meshgrid(np.arange(w,dtype=np.float32),np.arange(top,bottom,dtype=np.float32))
        if grid.size:
            offsets=cv2.remap(grid,x*((grid.shape[1]-1)/w),y*((grid.shape[0]-1)/h),
                              cv2.INTER_LINEAR,borderMode=cv2.BORDER_REPLICATE)
            x+=offsets[:,:,0];y+=offsets[:,:,1]
        if reg.get('feed_bands'):
            dx,dy=band_offsets(*reg['feed_bands'],x,y,w,h)
            x=x+dx;y=y+dy
        sx=matrix[0,0]*x+matrix[0,1]*y+matrix[0,2]
        sy=matrix[1,0]*x+matrix[1,1]*y+matrix[1,2]
        if matrix.shape==(3,3):
            den=matrix[2,0]*x+matrix[2,1]*y+matrix[2,2]
            sx/=den;sy/=den
        out[top:bottom]=cv2.remap(image,sx.astype(np.float32),sy.astype(np.float32),flags,borderValue=border)
    return out


def register(template, scan):
    a,b=decode(template),decode(scan)
    # Match only dark ink: suppress coloured old teacher annotations.
    def prep(im):
        g=print_gray(im)
        scale=min(1,1400/max(g.shape));return cv2.resize(g,None,fx=scale,fy=scale),scale
    ga,sa=prep(a);gb,sb=prep(b)
    detector=cv2.SIFT_create(nfeatures=5000)
    ka,da=detector.detectAndCompute(ga,None);kb,db=detector.detectAndCompute(gb,None)
    if da is None or db is None:raise ValueError('页面印刷特征不足，无法自动对齐')
    pairs=cv2.BFMatcher().knnMatch(da,db,k=2)
    matches=[m for pair in pairs if len(pair)==2 for m,n in [pair] if m.distance<.7*n.distance]
    if len(matches)<18:raise ValueError('匹配点不足：请检查页序、方向或是否同一套题')
    src=np.float32([ka[m.queryIdx].pt for m in matches])/sa
    dst=np.float32([kb[m.trainIdx].pt for m in matches])/sb
    M,inliers=cv2.estimateAffinePartial2D(src,dst,method=cv2.RANSAC,ransacReprojThreshold=3/sb,maxIters=5000)
    if M is None:raise ValueError('无法求得页面变换')
    good=inliers.ravel().astype(bool);pts=src[good]
    coverage=np.ptp(pts,axis=0)/[a.shape[1],a.shape[0]]
    residual=float(np.median(np.linalg.norm(cv2.transform(src[None],M)[0][good]-dst[good],axis=1)))
    scale=math.hypot(M[0,0],M[1,0]); angle=math.degrees(math.atan2(M[1,0],M[0,0]))
    expected=b.shape[1]/a.shape[1]
    if good.sum()<18 or good.mean()<.4 or min(coverage)<.35 or residual>3/sb or not .75<scale/expected<1.3 or abs(angle)>15:
        raise ValueError('页面对齐质量不足：需检查错页、裁切或旋转；不会使用猜测位置')
    inv=cv2.invertAffineTransform(M)
    aligned=cv2.warpAffine(b,inv,(a.shape[1],a.shape[0]),borderValue=(255,255,255))
    return encode(aligned),{'matrix':M.tolist(),'template_size':[a.shape[1],a.shape[0]],'scan_size':[b.shape[1],b.shape[0]],'inliers':int(good.sum()),'residual_px':residual,'angle':angle,'accepted':False}

def map_point(p, registration):
    tw,th=registration['template_size'];sw,sh=registration['scan_size'];M=registration['matrix'];x,y=p[0]*tw,p[1]*th
    return [(M[0][0]*x+M[0][1]*y+M[0][2])/sw,(M[1][0]*x+M[1][1]*y+M[1][2])/sh]

def map_box(box, registration):
    pts=[map_point(p,registration) for p in [(box[0],box[1]),(box[2],box[1]),(box[2],box[3]),(box[0],box[3])]]
    return [min(p[0] for p in pts),min(p[1] for p in pts),max(p[0] for p in pts),max(p[1] for p in pts)]

def check_box(center, paper, size_mm=8):
    w,h=paper;dx=size_mm/w/2;dy=size_mm*.72/h/2
    return [center[0]-dx,center[1]-dy,center[0]+dx,center[1]+dy]

def paper_ok(page, paper):
    im=decode(page);ratio=im.shape[1]/im.shape[0]
    return abs(ratio/(paper[0]/paper[1])-1)<.025
