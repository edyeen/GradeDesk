"""WebScan acquisition and ordered, reversible colour enhancement."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import cv2
import numpy as np
from core.geometry import decode,encode
from core.hanvon_paper import ScanFrame
from core.scan_control import check, ScanStopped

def enhance(page):
    if page.get('scan_enhanced'):
        return page
    rgb=page.rgb if isinstance(page,ScanFrame) and page.rgb is not None else decode(page)
    # Random scanner noise is strong even on clear paper. Preserve coloured strokes.
    sample=cv2.cvtColor(rgb[::3,::3],cv2.COLOR_RGB2GRAY)
    noisy=np.percentile(cv2.absdiff(sample,cv2.medianBlur(sample,3)),65)>16
    base=cv2.medianBlur(rgb,3) if noisy else rgb
    if noisy:
        base=cv2.GaussianBlur(base,(5,5),1.05)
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
