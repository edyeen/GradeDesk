"""Local redaction for model inputs and shareable diagnostics."""
from hashlib import sha256
import json
import math
import re

from core.image_store import image_fields


def name_pattern(names):
    tokens = sorted({str(n).strip() for n in names if n and str(n).strip()}, key=len, reverse=True)
    parts = [r'\s*'.join(map(re.escape, n)) if all('\u3400' <= c <= '\u9fff' for c in n)
             else re.escape(n) for n in tokens]
    return re.compile('|'.join(parts), re.IGNORECASE) if parts else None


def model_text(prompt, pages, pattern):
    def clean(value):
        return pattern.sub('［姓名已遮蔽］', value) if pattern else value
    return clean(prompt), [
        {'name': f'图像{i}', **image_fields(page), **({'tag': clean(page['tag'])} if page.get('tag') else {})}
        for i, page in enumerate(pages, 1)
    ]


def diagnostics(records):
    numbers = ('seconds','http_status','max_tokens','image_count','request_mb','task_tokens','request_number')
    flags = ('stream','stream_complete','usage_known','cached')
    stages = {'拼写转录','学生识别','判分','自动复读','自动复判','初判','精确复核',
              '改写扩框复读','改写专家','大字与混写专家','题组局部定位','手写 OCR 复读','OCR连接读图测试','名单识别','判断题字形识别','判断题字形复读','判断题字形仲裁','判断题判定划除','补课标知识点','靶向变式练习'}
    result = []
    for record in records:
        row = {k: record[k] for k in numbers if type(record.get(k)) in (int, float) and math.isfinite(record[k])}
        row.update((k, record[k]) for k in flags if type(record.get(k)) is bool)
        if record.get('stage') in stages:
            row['stage'] = record['stage']
        usage = record.get('usage')
        if isinstance(usage, dict):
            row['usage'] = {k:usage[k] for k in ('prompt_tokens','completion_tokens','total_tokens')
                            if type(usage.get(k)) is int}
        row['has_error'] = bool(record.get('error'))
        row['received_characters'] = len(record.get('output') or '')
        result.append(row)
    return {'version':2, 'records':result}


def mask_bands(image, bands):
    """Paint selected edge strips white without changing image dimensions."""
    top, bottom, left, right = bands
    h, w = image.shape[:2]
    if top: image[:math.ceil(h*top/100)] = 255
    if bottom: image[h-math.ceil(h*bottom/100):] = 255
    if left: image[:, :math.ceil(w*left/100)] = 255
    if right: image[:, w-math.ceil(w*right/100):] = 255
    return image


def suggestion_route(config):
    """一次预览只允许指定接收方、协议、凭据与遮罩，避免保存密钥原文。"""
    fields = ('url', 'model', 'protocol', 'provider', 'key', '_privacy_bands')
    return sha256(json.dumps([config.get(k) for k in fields],sort_keys=True,default=str).encode()).hexdigest()


def suggestion_record(record, stage, model):
    """可选重读只保存用量、状态和所选路由，不把候选答案或理由存进作业。"""
    clean, = diagnostics([record])['records']
    clean.update(stage=stage, model=model, output='')
    if record.get('finish_reason') in ('stop','length','max_tokens','content_filter','tool_calls'):
        clean['finish_reason'] = record['finish_reason']
    if (clean.get('has_error') or record.get('transport_failure')
            or record.get('finish_reason') not in (None,'stop')
            or not 200 <= clean.get('http_status',200) < 300):
        clean.update(has_error=True, error='模型请求未正常完成，未采用结果。')
    return clean


def optional_edge_mask(settings):
    # A saved v117 preview may still have percentages. Only a new explicit
    # opt-in enables them in a grading request.
    if not settings.get('privacy_mask_enabled'):
        return {}
    bands=settings.get('privacy_bands')
    if (isinstance(bands, (tuple, list)) and len(bands)==4
            and all(type(value) is int and 0<=value<=40 for value in bands)):
        return {'_privacy_bands':tuple(bands)}
    raise ValueError('已启用四边遮罩，但尺寸设置不完整。请检查遮罩的四个百分比（0 到 40）后再试。')


def card_header(page):
    """兼容旧作业的空框。损坏的卷头不能当成没有设置。"""
    from core.marks import valid_box
    header = page.get('header_box')
    if header is None or (isinstance(header, list) and not header):
        return None
    if not valid_box(header) or any(type(v) is bool for v in header):
        raise ValueError('请先核对卷头范围，当前图片未发送。')
    return header


def mask_card_headers(image, *pages):
    """覆盖当前页与同版底图的卷头框，给纸边差异略留余量。只在解码副本上执行。"""
    h,w = image.shape[:2]
    for page in pages:
        header = card_header(page)
        if header is None:
            continue
        x,y,u,v = header
        image[max(0,int((y-.01)*h)):math.ceil((v+.01)*h),
              max(0,int((x-.01)*w)):math.ceil((u+.01)*w)] = 255
    return image


def masked_source_page(page, config, *, card_template=None):
    """Only mask uncropped full-page inputs. Never change the local image or its reference."""
    bands = config.get('_privacy_bands')
    cover = card_template is not None and (card_header(page) or card_header(card_template))
    if not cover and not (bands and any(bands)):
        return page
    from core.geometry import decode, encode
    # A PDF text layer or an original image reference would defeat a visible mask.
    image = decode(page)
    if cover:
        mask_card_headers(image,page,card_template)
    result = encode(mask_bands(image, bands) if bands else image, '已遮罩页面')
    if page.get('tag'):
        result['tag'] = page['tag']
    return result


def masked_card_sources(source, templates, config):
    """尚无题框时一并发送底图和示范卡。其他资料不参与卡面配对。"""
    demos = [page for page in source[len(templates):] if page.get('teacher_demo')]
    if demos and len(demos) != len(templates):
        raise ValueError('请核对示范卡与答题卡的页数，当前图片未发送。')
    result = []
    demo_side = 0
    for i, page in enumerate(source):
        if i < len(templates):
            template = templates[i]
        elif page.get('teacher_demo'):
            template = templates[demo_side]
            demo_side += 1
        else:
            template = {}
        result.append(masked_source_page(page, config, card_template=template))
    return result


def mask_aligned(image, registration, bands, questions, evidence=None):
    import cv2
    import numpy as np
    from core.marks import valid_box

    if not any(bands):
        return image
    matrix = registration.get('homography') or registration.get('matrix')
    size = registration.get('target_size') or registration.get('scan_size')
    if not matrix or not size:
        raise ValueError('纸面配准信息不足，无法按设置遮罩。该页未发送，请核对扫描方向和纸面定位。')
    if registration.get('rotation')==180:
        top,bottom,left,right=bands
        bands=(bottom,top,right,left)
    src = mask_bands(np.zeros((size[1],size[0]),np.uint8),bands)
    h,w = image.shape[:2]
    from core.geometry import warp_registered
    mask=warp_registered(src,registration,(w,h),flags=cv2.INTER_NEAREST)
    mask = cv2.dilate(mask,np.ones((5,5),np.uint8)).astype(bool)
    for q in questions:
        owned=(evidence or {}).get(q.get('id'),{})
        for box in (q.get('write_box') or q.get('bbox'),owned.get('ink_bbox'),owned.get('all_ink_bbox')):
            if valid_box(box):
                x,y,u,v=box
                mask[int(y*h):math.ceil(v*h),int(x*w):math.ceil(u*w)]=False
    out=image.copy()
    out[mask]=255
    return out


def protect_fallback_header(image, template, questions, evidence):
    """Keep full-page fallback coordinates while excluding the identity area."""
    from core.marks import valid_box
    header=template.get('header_box')
    if not valid_box(header):
        starts=[box[1] for q in questions for box in (q.get('number_bbox'),q.get('bbox'),q.get('write_box'),
                    evidence.get(q['id'],{}).get('all_ink_bbox')) if valid_box(box)]
        bottom=min(.14,min(starts,default=.14))
        if bottom<=0:
            return image
        header=[0,0,1,bottom]
    h,w=image.shape[:2]
    x,y,u,v=header
    out=image.copy()
    out[int(y*h):math.ceil(v*h),int(x*w):math.ceil(u*w)]=255
    for q in questions:
        local=evidence.get(q['id'],{})
        for box in (q.get('write_box'),q.get('number_bbox'),q.get('bbox'),
                    local.get('ink_bbox'),local.get('all_ink_bbox')):
            if valid_box(box):
                x,y,u,v=box
                yy=slice(int(y*h),math.ceil(v*h))
                xx=slice(int(x*w),math.ceil(u*w))
                out[yy,xx]=image[yy,xx]
    return out
