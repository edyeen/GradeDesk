"""Build annotation-only PDFs for explicit export or background print."""
from copy import deepcopy
import csv, hashlib, json, os, time, uuid
from collections import OrderedDict
from threading import Lock
from pathlib import Path

import fitz

from core.engine import draw_overlay_pages, overlay_pdf
_DEFAULT_OVERLAY_PDF = overlay_pdf
from core.marks import mark_options
from core.print_geometry import prepare_print_pdf


def default_print_dir():
    home=Path(os.environ.get('LOCALAPPDATA') or Path.home()/'.cache')
    return home/'GradeDesk'/'print'


def print_position_path():
    from core.classrooms import register_path
    return register_path().with_name('print_positions.json')


def _confirmed_positions():
    try:
        data=json.loads(print_position_path().read_text(encoding='utf8'))
        return data if isinstance(data,dict) else {}
    except (OSError,ValueError):
        return {}


def _position_key(printer,paper):
    return json.dumps([printer.strip().casefold(),[round(float(x),4) for x in paper]],
                      separators=(',',':'),ensure_ascii=False)


def print_position_confirmed(printer,paper):
    return bool(_confirmed_positions().get(_position_key(printer,paper)))


def remember_print_position(printer,paper):
    from core.project_store import write_json_atomic
    with _POSITION_LOCK:
        current=_confirmed_positions()
        key=_position_key(printer,paper)
        if key not in current:
            current[key]=True
            write_json_atomic(print_position_path(),current)


_POSITION_LOCK = Lock()
_INDEX_LOCK = Lock()
_RUNTIME = OrderedDict()
_INDEX_LIMIT = 128
_RENDER_VERSION = 2


def build_print_signature(plan, side, paper, offset, calibration):
    """Fingerprint the actual order, marks and printer transform."""
    fields = ('id', 'page', 'verdict', '_display_box', 'mark_box', 'check_style', 'check_mm', 'score',
              'score_text', 'score_annotation', 'score_annotations',
              'answer_bbox', 'number_bbox', 'is_blank', 'reviewed', 'position_pending', 'geometry_review')
    sheets = [
        {
            'batch_id': item.get('batch_id'),
            'paper_id': item.get('paper_id', item.get('submission')),
            'sheet_no': item.get('sheet_no'),
            'submission': item.get('submission'),
            'label': item.get('student'),
            'projection': item.get('projection'),
            'paper_stamp': item.get('paper_stamp'),
            'marks': mark_options(item.get('marks')),
            'rows': [{field: row.get(field) for field in fields} for row in item['rows']],
        }
        for item in plan
    ]
    packed = json.dumps([_RENDER_VERSION, side, paper, offset, calibration, sheets],
                        sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    return hashlib.sha256(packed.encode()).hexdigest()


def _load_index(path):
    try:
        entries = json.loads(path.read_text(encoding='utf-8-sig'))
        return entries if isinstance(entries, dict) else {}
    except (OSError, ValueError):
        return {}


def remember_print_pdf(side, signature, output):
    path, _, sha = output
    directory = default_print_dir()
    key = f'{side}:{signature}'
    entry = {'path': str(path.resolve()), 'sha256': sha}
    with _INDEX_LOCK:
        _RUNTIME[(directory, key)] = entry
        _RUNTIME.move_to_end((directory, key))
        if len(_RUNTIME) > _INDEX_LIMIT:
            _RUNTIME.popitem(last=False)
        index = directory / 'pdf-index.json'
        tmp = index.with_name(f'{index.name}.{uuid.uuid4().hex}.tmp')
        try:
            directory.mkdir(parents=True, exist_ok=True)
            entries = _load_index(index)
            entries.pop(key, None)
            entries[key] = entry
            tmp.write_text(json.dumps(dict(list(entries.items())[-_INDEX_LIMIT:]), ensure_ascii=False),
                           encoding='utf-8')
            os.replace(tmp, index)
        except OSError:
            pass
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass


def _face_manifest(plan, side):
    return [{'输出序号': order, '纸张编号': item['student'], '面': '正面' if side == 1 else '背面' if side == 2 else f'第{side}页'}
            for order, item in enumerate(plan, 1)]


def print_artifact(plan, side, paper, offset, folder, calibration=None):
    signature = build_print_signature(plan, side, paper, offset, calibration)
    directory = default_print_dir()
    key = f'{side}:{signature}'
    with _INDEX_LOCK:
        entry = _RUNTIME.get((directory, key)) or _load_index(directory / 'pdf-index.json').get(key)
    if isinstance(entry, dict):
        try:
            path = Path(entry['path'])
            data = path.read_bytes()
            if data.startswith(b'%PDF-') and hashlib.sha256(data).hexdigest() == entry['sha256']:
                return (path, _face_manifest(plan, side), entry['sha256']), True
        except (OSError, KeyError, TypeError, ValueError):
            pass
    output = write_face_pdf(plan, side, paper, offset, folder, calibration)
    remember_print_pdf(side, signature, output)
    return output, False


def proof_png(item, side, paper, offset, calibration, crop_mm):
    """预览实纸上的预期落点。保留教师微调，机械反向补偿只用于检查打印边界。"""
    from core.image_store import pdf_image_bytes
    left, top, right, bottom = crop_mm
    mm = 72 / 25.4

    def draw(doc, correction):
        draw_overlay_pages(doc, deepcopy(item['rows']), [side], *paper, *offset,
                           calibration=correction, projection=item.get('projection'), marks=item.get('marks'),
                           paper_stamp=item.get('paper_stamp'))

    # 补偿后的打印指令仍可能越界。沿用输出端的检查，但不把指令坐标叠到扫描图。
    if calibration is not None and any(calibration):
        with fitz.open() as commands:
            draw(commands, calibration)
    with fitz.open() as doc:
        draw(doc, None)
        page = doc[0]
        area = fitz.Rect(left*mm, top*mm, (paper[0]-right)*mm, (paper[1]-bottom)*mm)
        if item.get('aligned') and item.get('projection') is not None:
            from core.paper_view import paper_pixels
            from core.geometry import encode
            background = encode(paper_pixels(item['aligned'],paper,item['projection']))
        else:
            background = item['scan']
        page.insert_image(area, stream=pdf_image_bytes(background), keep_proportion=False, overlay=False)
        scale = min(3, 2800 / max(page.rect.width, page.rect.height))
        return page.get_pixmap(matrix=fitz.Matrix(scale, scale)).tobytes('png')


def write_face_pdf(plan,side,paper,offset,folder,calibration=None,*,progress=None):
    manifest=_face_manifest(plan,side)
    direct=overlay_pdf is _DEFAULT_OVERLAY_PDF
    total=len(plan)
    with fitz.open() as doc:
        for idx,item in enumerate(plan,1):
            if progress:progress(f'正在生成{"正面" if side==1 else "背面" if side==2 else "第%03d页"%side}批注 PDF（{idx}/{total}）')
            try:
                if direct:
                    draw_overlay_pages(doc,deepcopy(item['rows']),[side],*paper,*offset,calibration=calibration,
                                       projection=item.get('projection'),marks=item.get('marks'),paper_stamp=item.get('paper_stamp'))
                else:
                    with fitz.open(stream=overlay_pdf(deepcopy(item['rows']),[side],*paper,*offset,calibration=calibration,
                                                      projection=item.get('projection'),marks=item.get('marks'),
                                                      **({'paper_stamp':item['paper_stamp']} if item.get('paper_stamp') else {})),filetype='pdf') as part:
                        doc.insert_pdf(part)
            except ValueError as exc:
                raise ValueError(f"{item['student']}：{exc}") from exc
        doc.set_page_labels([{'startpage':i,'prefix':f'Sheet-{item.get("sheet_no",item["submission"]+1):03d}'} for i,item in enumerate(plan)])
        prepare_print_pdf(doc,paper)
        data=doc.tobytes()
    folder=Path(folder).resolve()
    folder.mkdir(parents=True,exist_ok=True)
    stamp=time.strftime('%Y%m%d_%H%M%S')+'_'+uuid.uuid4().hex[:6]
    path=folder/f'{stamp}_{"正面" if side==1 else "背面" if side==2 else "第%03d页"%side}_仅批注_{paper[0]:g}x{paper[1]:g}mm.pdf'
    path.write_bytes(data)
    with path.with_suffix('.csv').open('w',encoding='utf-8-sig',newline='') as fp:
        writer=csv.DictWriter(fp,fieldnames=list(manifest[0]))
        writer.writeheader();writer.writerows(manifest)
    return path,manifest,hashlib.sha256(data).hexdigest()


def write_print_probe(paper,folder):
    """Two plain sheets separate feed order from output-tray stack order."""
    from core.print_calibration import inset
    mm=72/25.4
    w,h=paper
    folder.mkdir(parents=True,exist_ok=True)
    path=folder/f'Print_test_{uuid.uuid4().hex[:8]}.pdf'
    with fitz.open() as doc:
        for label in ('A','B'):
            pg=doc.new_page(width=w*mm,height=h*mm)
            for y in (inset(h),h-inset(h)):
                x=w/2
                pg.draw_line(fitz.Point((x-5)*mm,y*mm),fitz.Point((x+5)*mm,y*mm),width=.4*mm)
                pg.draw_line(fitz.Point(x*mm,(y-5)*mm),fitz.Point(x*mm,(y+5)*mm),width=.4*mm)
                pg.insert_text(fitz.Point((x+9)*mm,(y+1)*mm),f'{label}  x={x:g} mm, y={y:g} mm',fontsize=min(11,w/16))
            pg.insert_text(fitz.Point(w*.10*mm,inset(h)*.5*mm),f'GradeDesk print test: {label}',fontsize=min(17,w/6))
        prepare_print_pdf(doc,paper)
        doc.save(path)
    return path


def driver_order_path():
    return default_print_dir().parent/'driver_order.json'


def driver_order(printer):
    data=_load_index(driver_order_path())
    return data.get(printer.strip().casefold()) is True


def remember_driver_order(printer,enabled):
    from core.project_store import write_json_atomic
    path=driver_order_path()
    data=_load_index(path)
    key=printer.strip().casefold()
    if data.get(key,False)==enabled:return
    data[key]=bool(enabled)
    write_json_atomic(path,data)


def spool_plan(physical,mode,compensate):
    """Invert the selected subset exactly once for last-page-first simplex drivers."""
    return physical[::-1] if mode=='simplex' and compensate else list(physical)
