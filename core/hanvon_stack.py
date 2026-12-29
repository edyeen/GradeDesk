"""Colour ADF acquisition and teacher-first stacks in physical feed order."""
import base64
from pathlib import Path
import subprocess

import fitz
from PIL import Image

from core.batching import pair_pages
from core.scan_size import measurement,dimensions,scan_problem,scan_summary


HANVON_PROFILE = '汉王 HW-3125（直连）'
TWAIN_DEVICE = 'HW-3100 系列-TWAIN'
DEFAULT_CONSOLE = r'C:\Program Files\NAPS2\NAPS2.Console.exe'


def split_stack(pages, duplex):
    faces = 2 if duplex else 1
    if len(pages) < 2 * faces:
        raise ValueError('至少需要一张教师卷和一张学生卷，请检查选择的单面或双面。')
    if len(pages) % faces:
        raise ValueError('双面页数为奇数，缺少一面。请检查页序，保留空白背面后重新导入。')
    students = pages[faces:]
    return pages[:faces], pair_pages(students[::faces], students[1::2] if duplex else None)


def scan_stack(executable, directory, paper, duplex, progress,profile=HANVON_PROFILE,notify=None,cancel=None,*,flatbed=False,live=False):
    if flatbed and (duplex or profile==HANVON_PROFILE):
        raise ValueError('请使用支持稿台的设备进行单面扫描。')
    if not Path(executable).is_file():
        raise ValueError('找不到 NAPS2.Console.exe，请在扫描设备设置中选择已安装的 NAPS2。')
    folder = Path(directory)
    driver,device=('twain',TWAIN_DEVICE) if profile==HANVON_PROFILE else profile.split(':',1)
    if driver not in ('twain','wia') or not device.strip():
        raise ValueError('请在设备设置中重新选择 TWAIN 或 WIA 扫描仪。')
    source = 'glass' if flatbed else ('duplex' if duplex else 'feeder')
    is_hanvon = profile == HANVON_PROFILE
    if live and (duplex or flatbed or is_hanvon or not notify or cancel is None):
        raise ValueError('边扫边批只允许已确认的单面输稿器任务。')
    suffix = 'png' if is_hanvon else 'jpg'
    args = [str(executable), '--noprofile', '--driver', driver, '--device', device,
            '--source', source, '--dpi', '300', '--bitdepth', 'color',
            '--pagesize', f'{paper[0]:g}x{paper[1]:g}mm']
    on_line=None
    reported=0
    if not is_hanvon:
        args.extend(['--jpegquality', '92', '-v'])
        import re
        scanned_re=re.compile(r'Scanned page (\d+)\.')
        export_re=re.compile(r'Exporting image (\d+) of (\d+)')
        def on_line(line):
            nonlocal reported
            match=scanned_re.search(line)
            if match:
                reported=max(reported,int(match.group(1)))
                if live and (update:=getattr(cancel,'scan_grade_progress',None)):
                    update(reported,'driver')
                progress(f'已扫描 {match.group(1)} 面')
                return
            match=export_re.search(line)
            if match:
                reported=max(reported,int(match.group(2)))
                if live and (update:=getattr(cancel,'scan_grade_progress',None)):
                    update(reported,'export')
                progress(f'已扫描 {match.group(2)} 面，正在保存 {match.group(1)}/{match.group(2)}')
    args.extend(['-o', str(folder / f'page-$(nnnn).{suffix}')])
    progress('正在扫描稿台 · 300 DPI 彩色' if flatbed else '扫描仪正在连续进纸 · 300 DPI 彩色')
    from core.early_scan import NapsPages, run_feeder, run_naps_feeder
    from core.scan_control import check,console
    stream = NapsPages(folder,paper,notify,cancel) if live else None
    def run():
        return console(args,stream or cancel,timeout=1200,on_line=on_line,
                       creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    try:
        result = run_naps_feeder(run,stream) if stream else run_feeder(run,folder,paper,notify)
    except subprocess.TimeoutExpired as exc:
        raise ValueError('扫描超过 20 分钟，请先确认进纸已停止。') from exc
    check(cancel)
    def output_detail():
        parts = []
        for value in (result.stderr, result.stdout):
            if not isinstance(value, (bytes, bytearray)) or not value:
                continue
            try:
                parts.append(value.decode('utf-8-sig'))
            except UnicodeDecodeError:
                parts.append(value.decode('mbcs', errors='replace'))
        return '\n'.join(parts).strip()
    if result.returncode:
        detail = output_detail()
        if flatbed:
            raise ValueError('请检查所选设备是否支持稿台扫描，或用厂商软件扫描后导入 PDF 或图片。' + detail[-450:])
        raise ValueError('扫描未完成，请检查纸道和设备连接，关闭占用扫描仪的软件。也可以用厂商软件扫描后导入 PDF 或图片。' + detail[-450:])
    files = sorted(folder.glob(f'page-*.{suffix}'))
    if not files or [p.stem for p in files] != [f'page-{i:04d}' for i in range(1,len(files)+1)]:
        detail = output_detail()
        raise ValueError('驱动返回的扫描页为空或编号不连续，请核对纸张。' + (detail[-450:] if detail else ''))
    if stream:
        if reported>len(files):
            raise ValueError('驱动报数超过最终扫描文件数，请核对是否缺页。')
        if any(path not in files for path in folder.iterdir()):
            raise ValueError('扫描目录存在额外或未完成的文件，请核对页面。')
        pages=stream.finish(files)
        progress(scan_summary(pages,paper))
        return pages
    pages = []
    for i, path in enumerate(files, 1):
        check(cancel)
        progress(f'读取彩色原图 {i}/{len(files)}')
        with Image.open(path) as image:
            info=measurement(image.size,paper,image.info.get('dpi'))
            image.verify()
        pages.append({'name':f'扫描第 {i} 面','image':base64.b64encode(path.read_bytes()).decode(),
                      **info})
        if info['scan_policy']!='normal':progress(f'第 {i} 面实扫 {dimensions(info)}，已保留原图')
    if len(pages)==1 and (issue:=scan_problem(pages)):raise ValueError(issue)
    progress(scan_summary(pages,paper))
    return pages


def scan_jpeg(page, *, raster=None):
    # A mixed page (including invisible OCR) must keep the full PNG rendering.
    if page.rotation or page.first_annot or page.first_widget:return
    images=page.get_images()
    if len(images)!=1:return
    x,mask,w,h,bpc,space,_,_,codec,*_=images[0]
    if mask or codec!='DCTDecode' or bpc!=8:return
    if space not in ('DeviceGray','DeviceRGB') and not (raster is not None and space=='ICCBased'):return
    if max(w,h)>3600 or abs(w-page.rect.width*300/72)>1 or abs(h-page.rect.height*300/72)>1:return
    if page.parent.xref_get_key(x,'Decode')[0]!='null':return
    if [t[0] for t in page.get_bboxlog()] != ['fill-image']:return
    # A clipping path or transparency group need not add any bboxlog entry.
    if page.get_drawings(extended=True):return
    info=page.get_image_info()
    if len(info)!=1 or info[0].get('has-mask'):return
    if any(abs(a-b)>.01 for a,b in zip(info[0]['transform'],(page.rect.width,0,0,page.rect.height,0,0))):return
    data=page.parent.xref_stream_raw(x)
    if not data or not data.startswith(b'\xff\xd8'):return
    import io
    with Image.open(io.BytesIO(data)) as im:
        if im.size!=(w,h) or im.getexif().get(274,1)!=1 or im.mode not in ('L','RGB'):return
        if raster is not None:
            # Ordinary import used MuPDF pixels. JPEG decoders can disagree on
            # chroma interpolation, clipping and profiles. Require exact parity.
            from core.image_store import reusable_jpeg
            if (w,h)!=(raster.width,raster.height) or not reusable_jpeg(im,data):return
            pixels=raster.samples_mv
            for top in range(0,h,128):
                end=min(h,top+128)
                strip=im.crop((0,top,w,end)).convert('RGB')
                if strip.tobytes()!=pixels[top*raster.stride:end*raster.stride]:return
        return data


def pdf_page_bytes(page, *, raster=None):
    from core.engine import page_raster
    try:
        data=scan_jpeg(page,raster=raster)
    except MemoryError:
        raise
    except Exception:
        data=None
    if raster is None:
        # Stack import must stay pagewise and never render an eligible JPEG.
        return data or page_raster(page,scan=True).tobytes('png')
    # Sparse worksheets can be smaller in PNG even when the input was JPEG.
    png=raster.tobytes('png')
    return data if data and len(data)<len(png) else png


def read_stack_pdf(path, duplex, progress, *, staging=None):
    """Read scan PDFs from disk pagewise. Only the teacher may supply printed-field hints."""
    from core.pdf_reference import extract_fields
    try:
        document = fitz.open(path)
    except fitz.FileDataError as exc:
        raise ValueError('无法打开整叠 PDF，请检查文件是否完整，或重新导出后再试。') from exc
    with document as doc:
        if not doc.is_pdf or doc.needs_pass or not 1 <= len(doc) <= 200:
            raise ValueError('请使用未加密、最多 200 面的整叠 PDF。')
        if duplex and len(doc) % 2:
            raise ValueError('双面页数为奇数，缺少一面。请检查页序，保留空白背面后重新导入。')
        result = []
        for index, page in enumerate(doc):
            progress(f'读取整叠 PDF {index+1}/{len(doc)}')
            size = page.rect
            # Limit malformed/oversize PDF pages before allocating a raster.
            data=pdf_page_bytes(page)
            label = f'整叠扫描第 {index+1} 面'
            item = dict(name=label, pdf_mm=[size.width*25.4/72,size.height*25.4/72])
            if staging is None:
                # Legacy callers own their in-memory images beyond this function.
                item['image'] = base64.b64encode(data).decode()
            else:
                item.update(staging.stage_image(data, label))
            del data
            if index < (2 if duplex else 1) and not page.rotation and page.get_text().strip():
                item.update(native_fields=extract_fields(page),native_size=[size.width,size.height])
            result.append(item)
        return result
