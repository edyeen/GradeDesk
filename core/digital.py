"""Export reviewed pages in submission order, independent of printer offsets."""
import copy
import io
from pathlib import Path
import tempfile
import fitz
from core.batching import latest_runs
from core.engine import draw_overlay_pages
from core.image_store import cached_rgb
from core.layout import output_issue


def _compact_jpeg(page, paper=None, projection=None):
    buf=io.BytesIO()
    if projection is not None:
        from PIL import Image
        from core.paper_view import paper_pixels
        image=Image.fromarray(paper_pixels(page,paper,projection))
    else:
        image=cached_rgb(page)
    image.save(buf,format='JPEG',quality=88,optimize=False)
    return buf.getvalue()


def sheets(project,bid,numbers='',current=None):
    from core.paper_setup import select_sheets
    batch=[(i,s) for i,s in enumerate(project['submissions']) if s.get('batch_id')==bid]
    plan=[dict(sheet_no=n,index=i,sub=sub) for n,(i,sub) in enumerate(batch,1)
          if not sub.get('excluded') and (current is None or current['submission']==i)]
    if not plan:raise ValueError('没有可导出的作业，请检查批次和排除状态')
    return select_sheets(plan,numbers)


def export(project,bid,paper,path,*,marks=None,progress=None,annotated=True,numbers='',current=None,paper_stamps=None):
    from core.image_store import pdf_image_bytes
    items=sheets(project,bid,numbers,current)
    runs={}
    if annotated:
        from core.paper_view import PaperViews
        from core.paper_scores import stamps
        if paper_stamps is None:
            paper_stamps = stamps(project)
        views=PaperViews(project,paper)
        if current is not None:
            if current.get('revision')!=project.get('revision'):
                raise ValueError('答案已变更，请先重新批改')
            runs={current['submission']:current}
        else:runs=latest_runs(project,bid)
    path=Path(path)
    total=len(items)
    label='带批注' if annotated else '原卷'
    with fitz.open() as doc:
        for order,item in enumerate(items,1):
            index,sub=item['index'],item['sub']
            name=f"第 {item['sheet_no']:03d} 份"
            if progress:progress(f'正在导出{label} PDF（{order}/{total} 份）')
            run=runs.get(index,{})
            if annotated and run.get('coordinate_space')!='template':
                raise ValueError(name+'尚未完成批改。也可以选择不带批注的原卷。')
            mapping=sub.get('mapping') or []
            if not mapping or (not annotated and len(mapping)!=len(sub.get('pages',[]))):
                raise ValueError(name+'缺少原卷或页序信息，请检查导入与配对')
            for idx,side in enumerate(mapping):
                if not annotated:
                    raw=pdf_image_bytes(sub['pages'][idx])
                    page=doc.new_page(width=paper[0]*72/25.4,height=paper[1]*72/25.4)
                    page.insert_image(page.rect,stream=raw,keep_proportion=True)
                    continue
                page=run.get('review_pages',{}).get(str(side))
                rows=[r for r in run['results'] if r['page']==side]
                if not page:
                    raise ValueError(f"{name}第 {side} 面缺少对齐图，请先重新对齐这份作业，也可先导出不带批注的原卷。")
                if not rows:
                    raise ValueError(f"{name}第 {side} 面没有批改记录，请在第 3 步核对页序和批改进度。")
                issues = [(r.get('label') or r.get('id') or '未编号',output_issue(r)) for r in rows]
                pending = [(label,reason) for label,reason in issues if reason]
                if pending:
                    label, reason = pending[0]
                    raise ValueError(f"{name}第 {side} 面有 {len(pending)} 道题待核对（{label}，{reason}）。"
                                     "请到第 4 步核对，或先导出不带批注的原卷。")
                from core.marks import output_rows
                projection=(run['_paper_planes'].get(str(side)) if '_paper_planes' in run
                            else views.plane(run,side))
                draw_overlay_pages(doc,output_rows(rows,project,marks,paper,run=run),[side],*paper,
                                   backgrounds=[_compact_jpeg(page,paper,projection)],
                                   projection=projection,marks=marks,
                                   paper_stamp=paper_stamps.get(index) if side==1 else None)
        if not len(doc):raise ValueError('没有可导出的作业')
        with tempfile.NamedTemporaryFile(dir=path.parent,delete=False,suffix='.pdf') as f:
            temp=Path(f.name)
        try:
            doc.save(temp)
            temp.replace(path)
        finally:temp.unlink(missing_ok=True)
