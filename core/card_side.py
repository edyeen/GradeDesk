"""学生单面卡的采集质量预检。只看印刷结构，不解题、不旋转或覆盖原卡。"""
import cv2
import numpy as np

from core.image_store import ImageAssetError, cached_rgb
from core.scan_control import check


def _markers(gray):
    """忽略扫描黑边，统计四角实心定位块。"""
    total = 0
    for y in (9, 867):
        for x in (9, 587):
            tile = (gray[y:y+124, x:x+124] < 110).astype('uint8')
            stats = cv2.connectedComponentsWithStats(tile)[2][1:]
            if any(7 <= w <= 85 and 5 <= h <= 48 and area >= 80 and area >= .75*w*h
                   for _, _, w, h, area in stats):
                total += 1
    return total


def _local_ink(gray):
    """即使整页很白，一排选项框或一小段清晰作答也不能当作无内容。"""
    inside = gray[26:975, 20:700]
    for limit, density in ((120, .03), (180, .07)):
        ink = (inside < limit).astype('uint8')
        if ink.sum() >= 84*56*density:
            window = cv2.boxFilter(ink, cv2.CV_32F, (84, 56), borderType=cv2.BORDER_CONSTANT)
            if window.max() >= density:
                return True
    return False


def print_quality(gray):
    """固定取样尺度，区分明确印刷、近空白/透印和证据不足。"""
    small = cv2.resize(gray, (720, 1000), interpolation=cv2.INTER_AREA)
    body = small[90:958, 32:-32]
    ink = (body < 150).astype('uint8')
    lines = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((1, 48), np.uint8))
    rules = int(lines.sum())
    dark = int(ink.sum())
    marks = _markers(small)
    # 单条黑边、阴影或污渍也可能连成长线，要求印刷横线分布在不同高度。
    bands = np.flatnonzero(lines.any(axis=1))
    spread = rules >= 400 and bands[-1]-bands[0] >= .15*len(body)
    if dark >= .009*ink.size and (spread or marks >= 3):
        return 'printed'
    if (dark < .002*ink.size and not rules and marks < 2
            and np.count_nonzero(body < 210) < .012*ink.size and not _local_ink(small)):
        return 'faint'
    return 'uncertain'


def _quality(page):
    return print_quality(np.asarray(cached_rgb(page).convert('L')))


def check_single_sides(pages, progress, cancel):
    """只给新采集的单面卡做标记，原件照常入批。补扫替换原图后提示随之消失。"""
    checked = []
    for i, page in enumerate(pages, 1):
        check(cancel)
        progress(f'正在检查卡面 · 第 {i}/{len(pages)} 张')
        checked.append(dict(page, card_scan_faint=True) if _quality(page) == 'faint' else page)
    check(cancel)
    return checked


def select_printed_sides(pages, progress, cancel):
    """按驱动逐张返回的连续两面选取，证据不全时不跨张补配、不提交部分批次。"""
    check(cancel)
    if not pages or len(pages) % 2:
        raise ValueError('未收到完整的正背面。请关闭跳过空白页，核对扫描页数。')
    selected = []
    for i in range(0, len(pages), 2):
        check(cancel)
        progress(f'正在核对印刷面 · 第 {i//2+1}/{len(pages)//2} 张')
        pair = pages[i:i+2]
        quality = [_quality(page) for page in pair]
        check(cancel)
        if set(quality) != {'printed', 'faint'}:
            reason = ('两面都有印刷内容' if quality == ['printed']*2 else
                      '两面都过浅' if quality == ['faint']*2 else '无法确定唯一印刷面')
            raise ValueError(f'第 {i//2+1} 张{reason}。请核对正背顺序，双面有题请选择每份双面。')
        selected.append(pair[quality.index('printed')])
    return selected


def scan_warning(project):
    """旧项目也能在打开时提示。无题框才检查旧底图，不改保存内容。"""
    templates = project.get('blank') or []
    if not templates or not all(t.get('student_card_template') for t in templates):
        return ''
    for i, page in enumerate(templates, 1):
        if any(q.get('page', 1) == i for q in project.get('questions', [])):
            continue
        if 'image' not in page and 'image_ref' not in page:
            continue
        try:
            quality = _quality(page)
        except (ImageAssetError, OSError):
            return f'第 {i} 面底图无法读取，请检查作业文件是否完整。'
        if quality == 'faint':
            return (f'第 {i} 面过浅，可能是空白背面或透印。原卡已保留。'
                    '请另开作业导入清晰 PDF，或检查纸张朝向后试扫一张。')
    faint = [f'{i:03d}' for i, sub in enumerate(project.get('submissions', []), 1)
             if not sub.get('excluded') and any(p.get('card_scan_faint') for p in sub.get('pages', []) if p)]
    if faint:
        numbers = '、'.join(faint[:8]) + ('…' if len(faint) > 8 else '')
        return f'原纸 {numbers} 共 {len(faint)} 张过浅，已保留。批改前请核对纸面，必要时补扫。'
    return ''
