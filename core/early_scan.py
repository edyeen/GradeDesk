"""Construct templates and prefetch answers while the feeder is still active."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from io import BytesIO
import base64
from PIL import Image
from core.scan_size import measurement,scan_problem


def run_feeder(run,folder,paper,notify):
    if not notify:return run()
    pages=[]
    with ThreadPoolExecutor(1) as pool:
        task=pool.submit(run)
        suffixes=('png','jpg','jpeg')
        while not task.done():
            path=next((p for p in (Path(folder)/f'page-{len(pages)+1:04d}.{ext}' for ext in suffixes) if p.exists()),None)
            if path is not None:
                try:
                    raw=path.read_bytes()
                    with Image.open(BytesIO(raw)) as im:
                        meta=measurement(im.size,paper,im.info.get('dpi'))
                        im.verify()
                    if raw.endswith((b'IEND\xaeB`\x82', b'\xff\xd9')):
                        pages.append(dict(meta,image=base64.b64encode(raw).decode(),name=f'扫描第 {len(pages)+1} 面'))
                        notify(pages)
                        continue
                except (OSError,ValueError,SyntaxError):pass
            from concurrent.futures import wait
            wait([task],timeout=.3)
        return task.result()


def auto_pages(templates,source,refs):
    from core.auto_layout import ocr_rows
    from core.answer_sources import masked
    import re
    result=[]
    for i,page in enumerate(templates,1):
        source_page=dict(page,tag=f'空白卷第{i}页')
        if source=='teacher':
            result.append(source_page)
            continue
        if not page.get('student_consensus'):return
        rows=ocr_rows(page)
        if not rows:return
        labels=[r for r in rows if re.search('姓名|学号|班级|座号|学校|姓.?名|name[:：]|class[:：]',r['text'],re.I)]
        if labels:
            bottom=max(r['box'][3] for r in labels)
            if bottom>.22:return
            cut=bottom+.002
            if any(r['box'][1]<cut<r['box'][3] and r not in labels for r in rows):return
        else:
            # Only accept an obvious continuation with printed text near the top.
            first=min(rows,key=lambda r:r['box'][1])
            if first['box'][1]>.12 or len(first['text'])<18 or first['score']<.92:return
            cut=max(0,first['box'][1]-.005)
        result.append(masked(source_page,cut*100))
    return result+[dict(p,tag=f'电子参考答案{i}（仅供匹配）') for i,p in enumerate(refs,1)]


class EarlyScan:
    def __init__(self,source,duplex,refs,progress,generate):
        self.source=source
        self.faces=2 if duplex else 1
        self.refs=refs
        self.progress=progress
        self.generate=generate
        self.cancelled=False
        self.future=None
        self.pool=ThreadPoolExecutor(1)

    def notify(self,pages):
        n=self.faces*(1 if self.source=='teacher' else 8)
        if self.future or len(pages)<n:return
        self.prefix=pages[:n]
        self.future=self.pool.submit(self.build)

    def build(self):
        from core.answer_sources import student_stack
        from core.duplex_order import check_stack_order
        pages=self.prefix
        if self.faces==2:pages=check_stack_order(pages,self.progress)
        if self.source!='teacher':
            pages=student_stack(pages,self.faces==2,self.source,self.progress)
        templates=pages[:self.faces]
        if scan_problem(templates,teacher=True):return None,None
        if self.generate:
            try:
                inputs=auto_pages(templates,self.source,self.refs)
                if inputs and not self.cancelled:
                    self.progress('正在扫描，同时识别题目与答案')
                    return templates,self.generate(inputs,self.faces)
            except Exception:
                self.progress('提前识别未完成，已保留扫描，稍后核对。')
        return templates,None

    def finish(self,pages):
        self.notify(pages)
        if not self.future and len(pages)>=5*self.faces and self.source!='teacher':
            self.prefix=pages[:8*self.faces]
            self.future=self.pool.submit(self.build)
        if not self.future:return None,None
        if any(a['image']!=b['image'] for a,b in zip(self.prefix,pages)) or len(pages)<len(self.prefix):return None,None
        try:return self.future.result()
        except Exception:return None,None
