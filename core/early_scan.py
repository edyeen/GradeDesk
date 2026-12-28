"""Construct templates and prefetch answers while the feeder is still active."""
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path
from io import BytesIO
import base64
import os
import stat
import time
from threading import Event
from PIL import Image
from core.scan_size import measurement,scan_problem
from core.scan_control import check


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
                        complete=True
                    else:complete=False
                except (OSError,ValueError,SyntaxError):
                    complete=False
                if complete:
                    notify(pages)
                    continue
            wait([task],timeout=.3)
        return task.result()


def _closed_export(path):
    """Windows 只共享读取，已有写入句柄时稍后再试，即使文件尾已经写出。"""
    if os.name != 'nt':
        return path.open('rb')
    import ctypes
    from ctypes import wintypes
    import msvcrt
    kernel = ctypes.WinDLL('kernel32',use_last_error=True)
    open_file = kernel.CreateFileW
    open_file.argtypes = (wintypes.LPCWSTR,wintypes.DWORD,wintypes.DWORD,wintypes.LPVOID,
                          wintypes.DWORD,wintypes.DWORD,wintypes.HANDLE)
    open_file.restype = wintypes.HANDLE
    # GENERIC_READ, FILE_SHARE_READ, OPEN_EXISTING
    handle = open_file(str(path),0x80000000,1,None,3,0,None)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        fd = msvcrt.open_osfhandle(handle,os.O_RDONLY | os.O_BINARY)
    except OSError:
        kernel.CloseHandle(wintypes.HANDLE(handle))
        raise
    return os.fdopen(fd,'rb')


class NapsPages:
    """只服务于显式确认的单面 NAPS2 任务。已通知的页必须与最终导出逐字节相同。"""
    def __init__(self, folder, paper, notify, cancel):
        self.folder = Path(folder).resolve()
        self.saved = self.folder.parent / 'verified'
        self.saved.mkdir()
        self.paper, self.notify, self.cancel = paper, notify, cancel
        self.pages = []
        self.observed = {}
        self.abort = Event()

    def is_set(self):
        return self.abort.is_set() or self.cancel.is_set()

    def _stamp(self, path):
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or path.is_symlink() or path.resolve().parent != self.folder
                or info.st_nlink != 1 or info.st_size > 48*1024*1024):
            raise ValueError('扫描文件类型、位置或大小异常，请核对导出文件。')
        return info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino

    def _read(self, path, stamp):
        with _closed_export(path) as stream:
            raw = stream.read(stamp[0]+1)
        if len(raw) != stamp[0] or not raw.endswith(b'\xff\xd9'):
            raise OSError('JPEG 尚未完整写入')
        with Image.open(BytesIO(raw)) as im:
            if im.format != 'JPEG' or im.width*im.height > 40_000_000 or getattr(im,'n_frames',1) != 1:
                raise ValueError('扫描仪没有返回单页 JPEG 或像素过高，请核对 300 DPI 设置。')
            meta = measurement(im.size,self.paper,im.info.get('dpi'))
            im.load()  # JPEG 的 verify() 不解码像素，单看结束标记不足以确认整页。
        if self._stamp(path) != stamp:
            raise OSError('读取时扫描文件发生变化')
        return raw, meta

    def _accept(self, path, raw, meta):
        check(self.cancel)
        # 即使控制台后来覆盖、删除导出文件，也能找回已进入批改的原始图。
        out = self.saved / path.name
        tmp = out.with_suffix('.part')
        with tmp.open('xb') as stream:
            stream.write(raw)
        tmp.rename(out)
        self.pages.append(dict(meta, image=base64.b64encode(raw).decode(), name=f'扫描第 {len(self.pages)+1} 面'))

    def poll(self, done):
        check(self.cancel)
        # 后页可先写完，但只发布从 0001 开始连续且两次检查均未变化的页。
        for i in range(len(self.pages)+1,202):
            if done():
                break
            path = self.folder / f'page-{i:04d}.jpg'
            try:
                stamp = self._stamp(path)
            except OSError:
                self.observed.pop(i,None)
                break
            if i>200:
                raise ValueError('请分批扫描，每批最多 200 面。')
            prior = self.observed.get(i)
            if not prior or prior[0]!=stamp:
                self.observed[i]=(stamp,time.monotonic())
                continue
            if i!=len(self.pages)+1 or time.monotonic()-prior[1]<.25:
                continue
            try:
                raw,meta = self._read(path,stamp)
            except (OSError,SyntaxError):
                self.observed.pop(i,None)
                break
            if done():
                break
            for j in range(1,i):
                if self._stamp(self.folder / f'page-{j:04d}.jpg') != self.observed[j][0]:
                    raise ValueError('已收扫描页发生变化，已停止批改。')
            self._accept(path,raw,meta)
            check(self.cancel)
            self.notify(self.pages[:])

    def finish(self, files):
        if not len(self.pages)<=len(files)<=200:
            raise ValueError('最终扫描面数变化或超过 200 面，请核对文件。')
        notified = len(self.pages)
        stamps = []
        for i,path in enumerate(files):
            check(self.cancel)
            try:
                stamp = self._stamp(path)
                raw,meta = self._read(path,stamp)
                stamps.append(stamp)
            except (OSError,SyntaxError) as exc:
                raise ValueError(f'扫描第 {i+1} 面不完整或仍在写入，请核对文件。') from exc
            if i<notified:
                if base64.b64encode(raw).decode()!=self.pages[i]['image']:
                    raise ValueError('最终扫描页与已批页顺序或内容不一致，未写入批次。')
            else:
                self._accept(path,raw,meta)
        check(self.cancel)
        if sorted(self.folder.iterdir())!=files or any(self._stamp(p)!=s for p,s in zip(files,stamps)):
            raise ValueError('核对期间扫描文件发生变化，未写入批次。')
        return self.pages


def run_naps_feeder(run, live):
    """回调失败后停止提交新页，等待控制台结束或按原超时、取消路径退出。"""
    with ThreadPoolExecutor(1) as pool:
        task=pool.submit(run)
        try:
            while not task.done():
                live.poll(task.done)
                wait([task],timeout=.15)
        except Exception:
            live.abort.set()
            raise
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
