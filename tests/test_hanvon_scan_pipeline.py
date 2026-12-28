"""仅用合成光栅，检查 WebScan 裁边到增强的中间像素和最终输出。"""
import base64
from copy import deepcopy
from threading import Event
from unittest import TestCase
from unittest.mock import patch

import cv2
import numpy as np

from core import hanvon_paper, scan_quality
from core.geometry import decode, encode
from core.scan_size import measurement


PAPER = [195, 270]


def sheet(slope,tail):
    rgb = np.full((3507,2480,3),255,np.uint8)
    for y in range(24,3165):
        x = 95 + round((y-1594)*slope)
        rgb[y,24:x] = rgb[y,x+2303:-24] = 0
        rgb[y,x:x+2303] = 229
        rgb[y,x+100:x+120] = [195,160,190]
    # 跨过分带边界，色差正好在彩笔保护阈值两侧。
    rgb[252:261,700:850] = [225,197,210]
    rgb[510:515,700:850] = [225,196,210]
    if tail:
        rgb[3333:3380,300:500] = 0
    return dict(encode(rgb,'合成扫描'),**measurement([2480,3507],PAPER,(300,300)))


def full_page_reference(page):
    """原有整页增强计算，连同输出编码作逐字节对照。"""
    rgb = decode(page)
    sample = cv2.cvtColor(rgb,cv2.COLOR_RGB2GRAY)[::3,::3].copy()
    noisy = np.percentile(cv2.absdiff(sample,cv2.medianBlur(sample,3)),65)>16
    base = cv2.GaussianBlur(cv2.medianBlur(rgb,3),(5,5),1.05) if noisy else rgb
    r,g,b = cv2.split(base)
    chroma = cv2.subtract(cv2.max(r,cv2.max(g,b)),cv2.min(r,cv2.min(g,b)))
    white = 195 if noisy else 232
    lut = np.clip((np.arange(256)-32)*255/(white-32),0,255).astype('uint8')
    result = cv2.LUT(base,lut)
    cv2.copyTo(base,cv2.compare(chroma,54 if noisy else 28,cv2.CMP_GT),result)
    if noisy:
        _,data = cv2.imencode('.jpg',cv2.cvtColor(result,cv2.COLOR_RGB2BGR),[cv2.IMWRITE_JPEG_QUALITY,95])
        return base64.b64encode(data).decode()
    return encode(result)['image']


class ScanPipeline(TestCase):
    def test_one_decode_no_intermediate_png_even_if_edge_uncertain(self):
        for slope,tail in ((0.,False),(.009,False),(0.,True)):
            with self.subTest(slope=slope,tail=tail):
                page = sheet(slope=slope,tail=tail)
                original = deepcopy(page)
                fitted = hanvon_paper.fit_hanvon_page(page,PAPER)
                expected = full_page_reference(fitted)
                with patch.object(hanvon_paper,'encode',side_effect=AssertionError('重复编码')), \
                        patch.object(hanvon_paper,'decode',wraps=decode) as read, \
                        patch.object(scan_quality,'decode',side_effect=AssertionError('重复解码')):
                    result, = scan_quality.enhanced_scan(
                        lambda *a,**kw:[page],None,PAPER,False,lambda _:None,None,Event())
                    self.assertEqual(read.call_count,1)
                self.assertEqual(original,page)
                self.assertEqual(result['raw_scan'],original)
                self.assertIs(type(result),dict)
                self.assertIs(type(result['raw_scan']),dict)
                self.assertEqual(result['image_mime'],'image/png')
                self.assertTrue(result['image']==expected)
                for key in ('scan_px','scan_policy','pdf_mm','hanvon_rotation','hanvon_crop_px','hanvon_paper_check'):
                    self.assertEqual(result.get(key),fitted.get(key))
                self.assertEqual(result['scan_policy'],'verify' if tail else 'normal')

    def test_noisy_jpeg_and_strip_boundaries_match_original(self):
        rgb = np.random.default_rng(15).integers(0,256,(769,395,3),dtype=np.uint8)
        rgb[252:263,111:275] = [220,60,10]
        page = encode(rgb)
        result = scan_quality.enhance(page)
        self.assertEqual(result['image_mime'],'image/jpeg')
        self.assertTrue(result['image']==full_page_reference(page))

    def test_forty_pages_keep_order_distinct_originals_and_notifications(self):
        pages = []
        for n in range(40):
            rgb = np.full((160,120,3),235,np.uint8)
            rgb[12+n:15+n,20:65] = [220,50,90]
            pages.append(dict(encode(rgb,str(n)),**measurement([120,160],PAPER)))
        delivered = []
        def feed(directory,paper,duplex,progress,enqueue,**kwargs):
            for n in range(1,41):
                enqueue(pages[:n])
            return pages
        results = scan_quality.enhanced_scan(feed,None,PAPER,False,lambda _:None,
                                             lambda ready:delivered.append(ready[-1]['name']),Event())
        self.assertEqual(delivered,[str(i) for i in range(40)])
        self.assertEqual([p['raw_scan'] for p in results],pages)
        self.assertEqual([p['image'] for p in results],[full_page_reference(p) for p in pages])
