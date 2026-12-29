"""WebScan acquisition and ordered, reversible colour enhancement."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import cv2
import numpy as np
from core.geometry import decode,encode
from core.hanvon_paper import ScanFrame
from core.scan_control import check, ScanStopped


def _document_tone(rgb, sample, noise):
    """根据本面纸白和噪声降噪，避免把淡铅笔和浅印刷格当作白底。"""
    # 取纸面中部，排除扫描仪外侧黑衬底和尾部白色填充。
    h,w = sample.shape
    middle = sample[h//5:h-h//5,w//5:w-w//5]
    paper = float(np.median(middle))
    if noise < 4 or paper < 165 or min(rgb.shape[:2]) < 450:
        return None
    # 某些驱动的三通道有成片色噪，不能把几粒相邻的噪点当成窄线恢复。
    # 在纸面亮区统计，避免红笔或印刷色块改变整页降噪强度。
    probe = rgb[::6,::6]
    light = (sample[::2,::2] >= paper-2*noise) & (sample[::2,::2] < 250)
    color_noise = noise>12 and light.mean()>.25 and np.median(np.ptp(probe,axis=2)[light]) > 10
    radius = 4 if color_noise else 2
    # 消除孤立噪点，再从有连续笔画的原像素恢复窄线。分带为形态学
    # 闭运算预留两倍核半径，避免横跨分带的笔画被截断。
    result = np.empty_like(rgb)
    horizontal = np.ones((1,radius+1),np.uint8)
    vertical = horizontal.T
    diagonal = np.eye(radius+1,dtype=np.uint8)
    for y in range(0,len(rgb),256):
        top = max(0,y-radius)
        part = rgb[top:y+256+radius]
        base = cv2.medianBlur(part,3)
        filtered = cv2.GaussianBlur(base,(5,5),1.05) if color_noise else cv2.GaussianBlur(base,(3,3),.85)
        def strokes(kernel):
            if color_noise:
                mean = cv2.filter2D(part,-1,kernel.astype(np.float32)/kernel.sum())
                # 方框拐角只能在笔画的一侧找到连续深色像素。
                return cv2.erode(mean,kernel)
            return cv2.morphologyEx(part,cv2.MORPH_CLOSE,kernel)
        lines = cv2.min(strokes(horizontal),strokes(vertical))
        for kernel in (diagonal,diagonal[:,::-1]):
            lines = cv2.min(lines,strokes(kernel))
        diff = cv2.cvtColor(cv2.subtract(filtered,lines), cv2.COLOR_RGB2GRAY)
        restore = cv2.compare(diff,max(24,min(85,noise*2)),cv2.CMP_GT)
        if color_noise:
            restore[(diff < noise*3) | (cv2.cvtColor(lines,cv2.COLOR_RGB2GRAY) >= paper*.50) |
                    (cv2.cvtColor(part,cv2.COLOR_RGB2GRAY) >= paper*.78)] = 0
        cv2.copyTo(lines,restore,filtered)
        result[y:y+256] = filtered[y-top:y-top+256]
    # 纸白随设备曝光变化，不能一律在 195 截白。
    margin = min(50,noise*2.25) if color_noise else min(12,noise*.5)
    return result, int(np.clip(paper-margin,160,250))


def enhance(page):
    if page.get('scan_enhanced'):
        return page
    rgb=page.rgb if isinstance(page,ScanFrame) and page.rgb is not None else decode(page)
    # Random scanner noise is strong even on clear paper. Preserve coloured strokes.
    sample=cv2.cvtColor(rgb[::3,::3],cv2.COLOR_RGB2GRAY)
    noise=float(np.percentile(cv2.absdiff(sample,cv2.medianBlur(sample,3)),65))
    noisy=noise>16
    document=_document_tone(rgb,sample,noise)
    if document is not None:
        base,white=document
    else:
        base=cv2.GaussianBlur(cv2.medianBlur(rgb,3),(5,5),1.05) if noisy else rgb
        white=195 if noisy else 232
    lut=np.clip((np.arange(256)-32)*255/(white-32),0,255).astype('uint8')
    result=cv2.LUT(base,lut)
    # 逐带保留彩笔，避免两个增强线程同时拆分整页三通道并分配多张掩码。
    for y in range(0,len(base),256):
        strip=base[y:y+256]
        r,g,b=cv2.split(strip)
        chroma=cv2.subtract(cv2.max(r,cv2.max(g,b)),cv2.min(r,cv2.min(g,b)))
        cv2.copyTo(strip,cv2.compare(chroma,54 if noisy else 28,cv2.CMP_GT),result[y:y+256])
    if not noisy:return dict(page,image=encode(result)['image'],image_mime='image/png',
                             scan_source='Hanvon WebScan SDK',scan_enhanced=True,raw_scan=dict(page))
    import base64
    ok,jpg=cv2.imencode('.jpg',cv2.cvtColor(result,cv2.COLOR_RGB2BGR),[cv2.IMWRITE_JPEG_QUALITY,95])
    if not ok:raise ValueError('扫描增强编码失败')
    data=dict(image=base64.b64encode(jpg).decode(),image_mime='image/jpeg')
    return dict(page,image=data['image'],image_mime=data.get('image_mime','image/png'),
                scan_source='Hanvon WebScan SDK',scan_enhanced=True,raw_scan=dict(page))

def enhanced_scan(scan,directory,paper,duplex,progress,notify,cancel):
    progress('汉王 WebScan · 免调图' + ('双面' if duplex else '单面') + '扫描 · 300 DPI 彩色增强，保留原图')
    pending=[];ready=[]
    with ThreadPoolExecutor(max_workers=2) as pool:
        def process(page):
            # 停止后跳过排队等待增强的图像，最多等当前两面处理完。
            check(cancel)
            if page.get('scan_enhanced'):
                return page
            working = page
            if paper is not None:
                # 原图已在采集线程完成核验和恢复暂存。纸边检测仅处理副本，
                # 不可用时沿用原始尺寸与 scan_policy，不能把 A4 强记为目标纸型。
                from core.hanvon_paper import fit_hanvon_page
                try:
                    working = fit_hanvon_page(ScanFrame(deepcopy(page)), paper) or page
                except ScanStopped:
                    raise
                except (ValueError, ArithmeticError, cv2.error):
                    working = page
                check(cancel)
            result = enhance(working)
            result['raw_scan'] = deepcopy(page)
            return result
        if notify and not duplex and getattr(cancel,'scan_grade_progress',None):
            from core.early_scan import stream_enhanced
            def acquire(accept):
                return scan(directory,paper,duplex,progress,accept,driver_ui=False,cancel=cancel)
            return stream_enhanced(acquire,pool,process,notify,cancel)

        def enqueue(pages):
            check(cancel)
            for page in pages[len(pending):]:pending.append(pool.submit(process,page))
            # 处理异常到收完原图后再抛出，避免中断后续扫描面回传。
            while len(ready)<len(pending):
                future = pending[len(ready)]
                if not future.done() or future.exception() is not None:
                    break
                ready.append(future.result())
                check(cancel)
                if notify:notify(ready)
        pages=scan(directory,paper,duplex,progress,enqueue,driver_ui=False,cancel=cancel)
        enqueue(pages)
        if len(pending)!=len(pages):raise ValueError('增强前后面数不一致，请核对进纸。')
        for f in pending[len(ready):]:
            check(cancel)
            ready.append(f.result())
            check(cancel)
            if notify:notify(ready)
            progress(f'汉王扫描已收齐 · 已增强 {len(ready)}/{len(pages)} 面')
        progress(f'汉王 SDK 已增强 {len(ready)} 面，原始图像已保留')
        return ready
