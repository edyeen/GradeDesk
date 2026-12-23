"""Optional Hanvon WebScan capture. Local service only; no OCR or upload."""
import base64
from contextlib import contextmanager
import hashlib, os, tempfile, shutil
import io
import json
from pathlib import Path
import time
from core.scan_control import check, ScanStopped


def _already_running():
    import subprocess
    result=subprocess.run(['tasklist.exe','/FI','IMAGENAME eq WebScanner.exe','/NH'],
                          capture_output=True,timeout=4,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    return b'webscanner.exe' in result.stdout.lower()


from PIL import Image

from core.hanvon_stack import TWAIN_DEVICE

PROFILE = '汉王 HW-3125（WebScan 试用）'
DRIVER_UI = '汉王 HW-3125（WebScan 驱动调图）'
_ERRORS = {2:'内存不足',3:'找不到设备',5:'操作中断',6:'参数无效',9:'协议错误',
           10:'参数值无效',11:'设备忙',13:'设备不支持参数',16:'本地保存目录不可用',
           20:'扫描仪卡纸',21:'检测到重张',23:'扫描仪离线',24:'设备锁未打开',29:'输稿器无纸'}
_MAX = 48*1024*1024


@contextmanager
def _connection():
    try:
        from websockets.sync.client import connect
        from websockets.exceptions import WebSocketException
    except ImportError as exc:
        raise ValueError('缺少 WebScan 连接组件，请更新纸羽或选用汉王直连。') from exc
    try:
        def open_service():
            return connect('ws://127.0.0.1:18596',proxy=None,open_timeout=3,close_timeout=1,
                           ping_interval=None,max_size=_MAX,max_queue=6,compression=None)
        try:client=open_service()
        except ConnectionRefusedError:
            import subprocess
            exe=Path(r'C:\Program Files\Hanvon\WebScanner\WebScanner.exe')
            if not exe.is_file():raise
            if _already_running():
                raise ValueError('汉王 WebScanner 已运行但连接端口未响应。请在系统托盘退出 WebScanner，再点检测。若仍无响应，请在任务管理器结束 WebScanner.exe 后重试。')
            subprocess.Popen([str(exe)],cwd=exe.parent,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            for attempt in range(20):
                time.sleep(.35)
                try:client=open_service();break
                except ConnectionRefusedError:
                    if attempt==19:raise
        with client as ws:
            yield ws
    except (WebSocketException,OSError) as exc:
        raise ValueError('本机 WebScan 服务未连接或已中断。请启动汉王 WebScanner，或改选汉王直连。') from exc


class FinishFeed(Exception):pass


class FeedActivity:
    def __init__(self,folder,progress):
        self.folder,self.progress=folder,progress
        self.last=self.poll=time.monotonic()
        self.size=(0,0)
        self.started=self.last
        self.event=None
        self.received=0

    def record(self,kind,count):
        try:
            with (self.folder.parent/'scan_timing.log').open('a',encoding='utf8') as f:
                f.write(f'{self.folder.name} {time.monotonic()-self.started:.2f} {kind} {count}\n')
        except OSError:pass

    def tick(self):
        now=time.monotonic()
        if now-self.poll<1:return
        self.poll=now
        try:
            files=list(self.folder.glob('GradeDesk*.png'))
            size=len(files),sum(f.stat().st_size for f in files)
        except OSError:size=self.size
        if size!=self.size:
            self.record("disk",size[0])
            self.size=size
            self.last=now
            self.progress(f'汉王正在写入第 {size[0]} 面 · 等待驱动回传')
        elif now-self.last>=15 and int(now-self.last)%5==0:
            self.progress(f'汉王已落盘 {size[0]} 面 · 等待回传 {int(now-self.last)} 秒 · 可按 Esc 停止')
        event=self.event
        if event is not None:
            idle=int(now-self.last)
            count=max(self.received,self.size[0])
            event.scan_status=(idle,count,self.duplex)
            if getattr(event,'keep_waiting',False):
                event.keep_waiting=False
                self.last=now
                event.scan_status=None
            request=getattr(event,'finish_count',None)
            if request is not None:
                event.finish_count=None
                if idle>=30 and request==count:raise FinishFeed
        if now-self.last>=360:
            raise ValueError(f'汉王连续 6 分钟无新增扫描数据，已落盘 {size[0]} 面。')


def _message(ws, deadline, cancel=None, activity=None):
    remaining=deadline-time.monotonic()
    if remaining<=0:raise ValueError('汉王扫描响应超时，请检查进纸和服务状态。')
    end=deadline
    while True:
        check(cancel)
        try:
            raw=ws.recv(timeout=min(.2 if cancel is not None else 1,remaining) if activity or cancel else remaining)
            check(cancel)
            break
        except TimeoutError:
            check(cancel)
            remaining=end-time.monotonic()
            if activity:activity.tick()
            if remaining<=0:raise ValueError('汉王等待超时，请检查驱动和进纸状态。' if activity else '汉王设备列表未响应，请先修复汉王连接。')
    if isinstance(raw,bytes):
        if raw.startswith(b'\x89PNG'):return 'image',raw
        raw=raw.decode('utf-8')
    if raw.startswith('{') and len(raw)<4096:
        try:echo=json.loads(raw)
        except ValueError:echo=None
        if isinstance(echo,dict) and echo.get('command') in ('GetDeviceList','scan') and not any(
                k in echo for k in ('state','error','code','status')):
            return 'echo',echo
    if raw.startswith('$@$'):
        return 'encoded',raw[3:]
    for tag,key in [('@HWDevice@','devices'),('@HWPathInfo@','path'),('@HWNum@','count'),
                    ('@HWStateInfo@','state'),('@|@','log')]:
        if raw.startswith(tag):
            value=raw[len(tag):].strip()
            if key=='state' and value not in ('0','1','-1'):
                raise ValueError(_ERRORS.get(int(value),'汉王服务错误')+'，状态码 '+value+'。请核对整叠纸张后重新扫描。')
            return key,value
    raise ValueError('汉王服务返回了未识别的消息，已停止导入。')


def _device(ws,cancel=None):
    check(cancel)
    ws.send(json.dumps({'command':'GetDeviceList'}))
    deadline=time.monotonic()+15
    while True:
        key,value=_message(ws,deadline,cancel)
        if key=='log' and '完成上次扫描' in value:
            raise ValueError('汉王 WebScanner 仍在等待上次扫描结束。确认滚轮已停止后使用「修复汉王连接」，或用实体键扫描后导入 PDF。')
        if key=='devices':
            if TWAIN_DEVICE not in [s.strip() for s in value.split('&&')]:
                raise ValueError('WebScan 未列出 HW-3100 系列驱动，请确认设备、驱动及 USB 连接。')
            return TWAIN_DEVICE


def repair_listener():
    """Restart only the installed local instance with no active TCP clients."""
    import subprocess
    code=r"""
    $ErrorActionPreference='Stop'
    $exe='C:\Program Files\Hanvon\WebScanner\WebScanner.exe'
    $me=(Get-Process -Id $PID).SessionId
    $targets=@(Get-Process WebScanner -ErrorAction SilentlyContinue | Where-Object {
        $_.Path -eq $exe -and $_.SessionId -eq $me
    })
    if ($targets.Count -gt 1) { exit 2 }
    if ($targets.Count -eq 1) {
        $p=$targets[0]
        $connections=@(Get-NetTCPConnection | Where-Object { $_.OwningProcess -eq $p.Id })
        if (@($connections | Where-Object { $_.State -notin @('Listen','TimeWait','Closed','Bound') }).Count) { exit 3 }
        Stop-Process -InputObject $p
        if (!$p.WaitForExit(4000)) { exit 4 }
    }
    """
    result=subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-Command',code],
                          timeout=15,capture_output=True,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if result.returncode not in (0,3):
        raise ValueError('没有重启服务。请确认汉王程序已退出，再点检测。')
    return probe()


def probe():
    with _connection() as ws:
        return _device(ws)


def _page(data, paper, index, encoded=None):
    if len(data)>_MAX:raise ValueError('单面扫描文件过大。')
    from core.image_store import encode_jpeg
    with Image.open(io.BytesIO(data)) as im:
        if im.format!='PNG' or im.mode not in ('RGB','RGBA') or im.n_frames!=1:
            raise ValueError('WebScan 未返回单页彩色 PNG，请检查驱动设置。')
        from core.scan_size import measurement
        if im.width*im.height>40_000_000:raise ValueError('单面扫描像素过高，请使用 300 DPI。')
        info=measurement(im.size,paper,im.info.get('dpi'))
        im.verify()
    with Image.open(io.BytesIO(data)) as im:
        jpeg=encode_jpeg(im)
    # The driver only emits PNG; store high-quality JPEG to keep projects small.
    return {'name':f'汉王扫描第 {index} 面','image':base64.b64encode(jpeg).decode(),**info}


def capture_webscan(settings, directory, paper, duplex, progress, cancel):
    """Keep the scanner profile and calibration key stable across quality changes."""
    notify = settings.get('_notify_pages')
    if settings.get('scanner_profile') == PROFILE and settings.get('hanvon_quality') == 'software':
        from core.scan_quality import enhanced_scan
        return enhanced_scan(scan_web, directory, paper, duplex, progress, notify, cancel)
    return scan_web(directory, paper, duplex, progress, notify, driver_ui=True, cancel=cancel)


def _read_scan(ws,directory,paper,duplex,progress,notify=None,driver_ui=False,cancel=None):
    folder=Path(directory).resolve()
    device=_device(ws,cancel)
    command=dict(command='scan',device=device,showui=0,scannerdefaultsettings=0,
                 resolution=300,pixeltype=2,rotation=0,duplex=int(duplex),typefile=1,
                 multidoc=0,storepath=str(folder),headfile='GradeDesk')
    if driver_ui:
        command.update(showui=1,scannerdefaultsettings=1)
        # WebScan ignores pixeltype, duplex and rotation when the TWAIN UI owns them.
        side = '双面' if duplex else '单面正面'
        progress(f'汉王 TWAIN · 请选择{side}、彩色、300 DPI、{paper[0]:g} × {paper[1]:g} mm，保留空白页。'
                 '参考亮度 +15、对比度 +35、Gamma 1.20。')
    check(cancel)
    ws.send(json.dumps(command,ensure_ascii=False))
    try:
        return _collect(ws,command,folder,paper,duplex,progress,notify,cancel)
    except Exception:
        # Stop only this job on its original connection. Never reconnect and re-feed.
        try:
            if cancel is not None:
                ws.send(json.dumps({'command':'stopscan'}))
                end=time.monotonic()+2
                while time.monotonic()<end:
                    if ws.recv(timeout=max(.01,end-time.monotonic())) in ('@HWStateInfo@-1','@HWStateInfo@5'):break
        except Exception:pass
        raise


def _collect(ws,command,folder,paper,duplex,progress,notify,cancel):
    start=time.monotonic()
    pages=[];paths=[];counts=[];seen=set()
    first=None
    digests=[]
    def read_page(data, index, encoded=None):
        page = _page(data, paper, index, encoded)
        if command.get('showui'):
            if page['scan_dpi'] != 300 or page['scan_policy'] == 'rescan':
                raise ValueError(f'汉王驱动第 {index} 面为 {page["scan_px"][0]} × {page["scan_px"][1]} 像素，'
                                 f'请在 TWAIN 中选择 300 DPI、{paper[0]:g} × {paper[1]:g} mm，并保留整张纸边。')
            page['scan_source'] = 'Hanvon WebScan TWAIN'
        return page

    activity=FeedActivity(folder,progress)
    activity.event=cancel
    activity.duplex=duplex
    while True:
        activity.received=max(len(paths),len(pages))
        try:
            key,value=_message(ws,start+3600,cancel,activity)
        except FinishFeed:
            ws.send(json.dumps({'command':'stopscan'}))
            snapshot=sorted(folder.glob('GradeDesk*.png'))
            n=max(len(snapshot),len(pages),len(paths))
            if not n or n>200 or (duplex and n%2) or n!=max(activity.size[0],activity.received):
                raise ValueError('页数变化或双面缺页，请先核对。')
            if snapshot:
                if snapshot!=[folder/f'GradeDesk{i:06d}.png' for i in range(n)] or paths!=snapshot[:len(paths)]:
                    raise ValueError('落盘编号不连续或顺序不符，请核对。')
                paths=snapshot
            if first is None:first=time.monotonic()-start
            if cancel is not None:cancel.manual_finish=True
            break
        if key in ('image','encoded','path'):
            activity.last=time.monotonic()
            if cancel is not None:
                cancel.scan_status=None
                cancel.finish_count=None
        else:activity.tick()
        if key=='echo' and value not in (command,{'command':'GetDeviceList'}):
            raise ValueError('收到其他扫描请求，已停止导入以免混入其他批次。')
        if key=='state' and value=='-1':break
        if key=='count':
            counts.append(int(value))
        elif key=='path':
            raw=Path(value)
            if (not raw.is_absolute() or '..' in raw.parts or raw.suffix.lower()!='.png'
                or not raw.name.startswith('GradeDesk') or ':' in raw.name):
                raise ValueError('扫描文件路径异常或重复，已停止导入以免错配。')
            try:
                resolved_parent=raw.parent.resolve()
                path=resolved_parent/raw.name
                if resolved_parent!=folder or path.is_symlink() or path in seen:
                    raise ValueError('扫描文件路径异常或重复，已停止导入以免错配。')
            except OSError as exc:
                raise ValueError('扫描文件路径异常或重复，已停止导入以免错配。') from exc
            seen.add(path);paths.append(path)
        elif key in ('image','encoded'):
            encoded=value if key=='encoded' else None
            data=base64.b64decode(encoded,validate=True) if encoded is not None else value
            pages.append(read_page(data,len(pages)+1,encoded))
            digests.append(hashlib.sha256(data).digest())
            del data
            activity.record("received",len(pages))
            if notify:notify(pages)
        else:continue
        if max(len(paths),len(pages))>200:raise ValueError('请分批扫描，每批最多 200 面。')
        elapsed=time.monotonic()-start
        if first is None and key in ('image','path','encoded'):first=elapsed
        progress(f'汉王扫描 · 已收到 {max(len(pages),len(paths))} 面 · {elapsed:.1f} 秒')
    # Never concatenate path and image streams or deduplicate identical blank backs.
    manual=getattr(cancel,'manual_finish',False)
    if pages and paths and len(paths)!=len(pages) and not manual:
        raise ValueError('路径与图像面数不一致，请核对正反面。')
    images_received=bool(pages)
    for i,path in enumerate(paths,1):
        check(cancel)
        if not path.is_file() and i<=len(digests):continue
        if path.resolve().parent!=folder or path.is_symlink() or path.stat().st_size>_MAX:
            raise ValueError('扫描文件不在本次临时目录中或文件过大。')
        data=path.read_bytes()
        if i>len(digests):
            pages.append(read_page(data,i))
            if notify:notify(pages)
        elif hashlib.sha256(data).digest()!=digests[i-1]:
            raise ValueError('回传图像与落盘文件顺序或内容不一致，已停止导入。')
    if not pages or (duplex and len(pages)%2):
        raise ValueError('未收到完整扫描页，请保留空白背面后重新扫描。')
    if counts and counts[-1] not in (len(pages),len(pages)//(2 if duplex else 1)):
        raise ValueError('扫描仪报告数量与图像数量不符，请核对是否缺页。')
    progress(f'汉王扫描完成 · {len(pages)} 面 · 首面通知 {first:.1f} 秒 · 共 {time.monotonic()-start:.1f} 秒')
    return pages


def scan_web(directory,paper,duplex,progress,notify=None,driver_ui=False,cancel=None):
    root=Path(os.environ.get('LOCALAPPDATA',tempfile.gettempdir()))/'GradeDesk'/'ScanRecovery'
    root.mkdir(parents=True,exist_ok=True)
    folder=Path(tempfile.mkdtemp(prefix=time.strftime('%Y%m%d-%H%M%S-'),dir=root))
    keep=False
    try:
        with _connection() as ws:
            pages=_read_scan(ws,folder,paper,duplex,progress,notify,driver_ui,cancel)
        check(cancel)
        if getattr(cancel,'manual_finish',False):
            keep=True
            if len(list(folder.glob('GradeDesk*.png')))>len(pages):
                raise ValueError('又收到新页面，已暂停导入，请核对。')
            progress(f'手动结束，保留扫描文件于 {folder}')
        return pages
    except ScanStopped:
        raise
    except Exception as exc:
        count=sum(1 for _ in folder.glob('GradeDesk*.png'))
        if count:
            keep=True
            raise ValueError(f'{exc}\n保留了 {count} 个扫描文件，请核对完整性和页序后导入。\n{folder}') from exc
        raise
    finally:
        if not keep:shutil.rmtree(folder,ignore_errors=True)
