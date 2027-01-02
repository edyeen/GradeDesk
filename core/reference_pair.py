"""One physical paper frame per side: bind source PDF geometry to a blank scan."""
import copy
from core.image_store import image_base64_hash, image_fields

from core.geometry import decode
from core.marks import valid_box
from core.pdf_reference import fit_reference, map_pdf_box

STUDENT_REFERENCE='student_sheet_pdf'


def physical_scan(page,paper):
    if len(paper)!=2 or not all(50<float(x)<=600 for x in paper):
        raise ValueError('纸张尺寸无效')
    size=page.get('pdf_mm')
    if size and (len(size)!=2 or any(abs(a-b)>1.5 for a,b in zip(size,paper))):
        if page.get('scan_px') and len(size)==2:
            raise ValueError(f'扫描图为 {size[0]:g}×{size[1]:g} mm，未能确认 {paper[0]:g}×{paper[1]:g} mm 纸边。请检查纸型和进纸方向，保留四边。')
        raise ValueError(f'实物扫描 PDF 必须是完整 {paper[0]:g}×{paper[1]:g} mm 纸面；不要裁白边或选 A4')
    a=decode(page);h,w=a.shape[:2]
    verified_scan=(page.get('scan_policy') in ('normal','fit') and page.get('scan_px')==[w,h]
                   and size==list(paper))
    if not verified_scan and abs(w/h/(paper[0]/paper[1])-1)>.015:
        raise ValueError('扫描图比例与纸型不符，请用实际纸型重新扫描，保留四条纸边')
    if min(h,w)<450:
        raise ValueError('实物扫描分辨率不足，建议按 300 dpi 扫描')
    out={k:copy.deepcopy(v) for k,v in page.items()
         if k not in ('native_size','native_fields','native_math_grid','local_ocr','clean_reference','paper_reference',
                      'source_pdf_name','source_pdf_registration','native_coordinate_policy',
                      'reference_kind','answer_reference')}
    out.update(pdf_mm=list(paper),paper_reference='physical_blank_v093')
    return out



def mark_blank_reference(page,paper):
    """Validate the paper dimensions without discarding OCR or PDF fields."""
    if page.get('reference_kind')==STUDENT_REFERENCE:
        raise ValueError('此页是按学生原卷定位的电子稿，不是空白原卷。无需重新标为空白。')
    validated=physical_scan(page,paper)
    page.update(paper_reference=validated['paper_reference'],pdf_mm=validated['pdf_mm'])
    page.pop('clean_reference',None)


def build_templates(electronic, scans, paper=(195,270), progress=lambda text:None, *, student_reference=False):
    """Use either a blank scan, or warp the clean PDF to a written sheet."""
    if student_reference and (not electronic or len(electronic)!=len(scans)):
        raise ValueError('请选干净的电子 PDF，并按同样页序扫描每一面学生原卷。只处理其中一面时，请选该面的单页 PDF。')
    if not electronic and not scans:
        raise ValueError('请至少提供一种原稿')
    if electronic and len(scans)>len(electronic):
        raise ValueError('扫描页比电子稿多，请核对正反面和页序')
    if not scans:
        return copy.deepcopy(electronic)
    result=[]
    for i,scan in enumerate(scans,1):
        progress(f'第{i}面：读取实物扫描纸面')
        out=physical_scan(scan,paper)
        h,w=decode(out).shape[:2]
        if electronic:
            progress(f'第{i}面：配准电子原稿到实际纸面')
            source=electronic[i-1]
            if not source.get('native_size'):
                raise ValueError('电子原稿请选择 PDF')
            try:
                M,reg,warped=fit_reference(source,out)
                if student_reference:
                    from core.scan_alignment import check_coverage
                    check_coverage(source,source,reg,[])
            except ValueError as exc:
                tip='请用同一套试题、对应面、保留四边的学生原卷重新扫描。' if student_reference else '也可以只导入空白扫描继续。'
                raise ValueError(f'第{i}面：{exc}。{tip}') from exc
            matrix=reg.get('homography',M)
            fields=[]
            for field in source.get('native_fields',[]):
                f=copy.deepcopy(field)
                def mapped(b):
                    if not b:return None
                    value=map_pdf_box(b,source['native_size'],matrix,reg['source_size'],reg['target_size'])
                    return [value[0]*w,value[1]*h,value[2]*w,value[3]*h] if valid_box(value) else None
                for key in ('number_bbox','prompt_bbox'):
                    if key in f:f[key]=mapped(f[key])
                ls=[(mapped(b),k) for b,k in zip(f['lines'],f.get('slot_kinds') or ['underline']*len(f['lines']))]
                f['lines']=[b for b,_ in ls if b];f['slot_kinds']=[k for b,k in ls if b]
                if f['lines'] or f.get('number_bbox'):fields.append(f)
            out.update(native_fields=fields,native_size=[w,h],source_pdf_name=source.get('name','电子原稿'),
                       source_pdf_registration=reg,native_coordinate_policy=True)
            if student_reference:
                # Only transform the PDF pixels: never copy handwriting to
                # the baseline or use it to generate the key.
                for key in ('image', 'image_ref', 'image_mime'):
                    out.pop(key, None)
                out.update(**image_fields(warped),reference_kind=STUDENT_REFERENCE,
                           answer_reference=copy.deepcopy(source))
        elif scan.get('paper_reference')=='physical_blank_v093':
            # Reusing an already-paired reference without a new electronic
            # PDF must not discard its valid physical-space PDF fields.
            for key in ('native_fields','native_size','native_coordinate_policy','local_ocr','source_pdf_name','source_pdf_registration'):
                if key in scan:out[key]=copy.deepcopy(scan[key])
        out['name']=f'第{i}面 · '+('以学生原卷纸面定位的电子稿' if student_reference else '实物空白基准')
        result.append(out)
    if electronic and len(electronic)>len(scans):
        result.extend(copy.deepcopy(electronic[len(scans):]))
    return result


PAPER_16K=(195,270)


def reusable_blank_scans(pages):
    """Offer front/back already captured in step 1, including old NAPS2 projects."""
    result=[]
    for page in pages[:2]:
        if page.get('reference_kind')==STUDENT_REFERENCE:break
        known=page.get('template_scan_source')=='device' or page.get('paper_reference')=='physical_blank_v093'
        # Legacy in-app scans were read from the temporary file scan.pdf.
        legacy=(str(page.get('name','')).lower().startswith('scan.pdf / ')
                and not page.get('native_fields'))
        if not (known or legacy):
            break
        try:physical_scan(page,PAPER_16K)
        except ValueError:break
        result.append(page)
    return result


def same_template_images(old,new):
    return bool(old) and len(old)==len(new) and all(image_base64_hash(a)==image_base64_hash(b) for a,b in zip(old,new))


def answer_source_pages(pages):
    return [copy.deepcopy(page['answer_reference'] if page.get('reference_kind')==STUDENT_REFERENCE else page)
            for page in pages]


def map_answer_geometry(questions,pages):
    """Fallback model boxes describe the pre-warp PDF, not the paper frame."""
    from core.print_geometry import physical_box
    out=copy.deepcopy(questions)
    for q in out:
        p=pages[q['page']-1]
        if p.get('reference_kind')!=STUDENT_REFERENCE:continue
        for k in ('bbox','write_box','number_bbox','prompt_bbox'):
            q[k]=physical_box(q.get(k),p['source_pdf_registration'])
        # The row center belongs to the source PDF until the box is projected.
        q.pop('ink_row_y',None)
        q.pop('mark_x',None);q.pop('mark_y',None)
    return out


def student_reference_scans(submission,sides):
    if not submission or submission.get('excluded'):
        raise ValueError('请在第3步选择一份有效的学生原卷。')
    by_side=dict(zip(submission['mapping'],submission['pages']))
    if sides not in (1,2) or set(by_side)!=set(range(1,sides+1)):
        raise ValueError('这份原卷的扫描面与模板不一致，请选已扫齐并已配对的原卷。')
    return [physical_scan(by_side[i],PAPER_16K) for i in range(1,sides+1)]


def build_student_templates(electronic,scans,progress=lambda text:None,selection=''):
    if selection.strip():
        try:
            numbers=[int(n) for n in selection.replace('，',',').split(',')]
        except ValueError as exc:
            raise ValueError('PDF 页码请填数字，例如 2，或者 2,3。') from exc
        if len(numbers)!=len(scans) or len(set(numbers))!=len(numbers) or any(not 1<=n<=len(electronic) for n in numbers):
            raise ValueError('所选 PDF 页码无效，或与扫描面的数量不一致。')
        electronic=[electronic[i-1] for i in numbers]
    elif len(electronic)==2 and len(scans)==1:
        # Many one-sided batches grade only the worksheet's second page.
        # Accept a unique verified match; never pick between similar pages.
        matches=[]
        for i,source in enumerate(electronic,1):
            progress(f'正在检查电子稿第{i}页是否对应已扫原卷')
            try:matches.append(build_templates([source],scans,PAPER_16K,student_reference=True))
            except ValueError:continue
        if len(matches)==1:return matches[0]
        raise ValueError('无法唯一确定学生原卷对应电子稿哪一页。请检查正反面、纸边，或直接填写 PDF 页码。')
    return build_templates(electronic,scans,PAPER_16K,progress,student_reference=True)
