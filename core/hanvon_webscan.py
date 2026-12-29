"""Optional Hanvon WebScan capture. Local service only; no OCR or upload."""
import base64
from contextlib import contextmanager
import hashlib, os, tempfile, shutil
import io
import json
from pathlib import Path
import time
import socket
from threading import Event, Timer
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
_RECOVER = ('请等滚轮停止，确认没有其他扫描任务后，从系统托盘退出汉王 WebScanner，再重新连接。'
            '若无法退出，请保存工作并重启电脑。也可改用整叠 PDF 导入。')


def webscanner_executable():
    """只从本机安装位置或系统程序目录启动，不从作业、用户配置或 PATH 找程序。"""
    if os.name!='nt':return None
    import winreg
    for view in (winreg.KEY_WOW64_32KEY,winreg.KEY_WOW64_64KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,r'SOFTWARE\Hanvon\WebScanner',
                                0,winreg.KEY_READ|view) as key:
                folder=Path(winreg.QueryValueEx(key,'Path')[0])
            if folder.is_absolute() and len(folder.drive)==2 and folder.name.lower()=='webscanner':
                exe=folder/'WebScanner.exe'
                if exe.is_file():return exe
        except (OSError,ValueError,TypeError):
            continue
    root=Path(os.environ.get('ProgramFiles',''))
    if root.is_absolute() and len(root.drive)==2:
        return root/'Hanvon'/'WebScanner'/'WebScanner.exe'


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
            if _already_running():
                raise ValueError('汉王 WebScanner 已运行但连接端口未响应。'+_RECOVER)
            exe=webscanner_executable()
            if not exe or not exe.is_file():raise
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
    def __init__(self,folder,progress,*,duplex=False,cancel=None):
        self.folder,self.progress=folder,progress
        self.last=self.poll=time.monotonic()
        self.size=(0,0)
        self.started=self.last
        self.event=cancel
        self.duplex=duplex
        self.state=None
        self.first=None
        self.reported=0
        self.stoppable=True
        self.received=0
        self.paths=0
        self.late_data=False
        self.copies=None
        self.live=None

    def preserve(self,index,data):
        # 驱动可能只回传图像。把核验过的原始 PNG 分开保存，绝不加入驱动路径流。
        if self.copies is None:
            self.copies=Path(tempfile.mkdtemp(prefix='received-',dir=self.folder))
        if self.copies.resolve().parent!=self.folder or self.copies.is_symlink():
            raise ValueError('扫描恢复目录异常，已停止接收。')
        path=self.copies/f'Page{index:06d}.png'
        tmp=path.with_suffix('.part')
        with tmp.open('xb') as f:
            f.write(data)
        tmp.rename(path)

    def advance(self):
        now=time.monotonic()
        if self.first is None:
            self.first=now
            self.record('first',1)
        self.last=now
        if self.event is not None:
            self.event.scan_status=None
            self.event.finish_count=None

    def record(self,kind,count=0):
        # Only the generated job key, elapsed time, fixed phase and numeric counters.
        if self.folder.parent.name!='ScanRecovery':return
        try:
            with (self.folder.parent/'scan_timing.log').open('a',encoding='utf8') as f:
                f.write(f'{self.folder.name} {time.monotonic()-self.started:.2f} {kind} {count}\n')
        except OSError:pass

    def tick(self):
        if self.live:self.live.poll()
        now=time.monotonic()
        if now-self.poll<1:return
        self.poll=now
        try:
            sizes=[f.stat().st_size for f in self.folder.glob('GradeDesk*.png')
                   if not f.is_symlink() and f.is_file()]
            size=sum(n>0 for n in sizes),sum(sizes)
        except OSError:size=self.size
        if size>self.size and size[1]>0:
            self.record("disk",size[0])
            self.size=size
            self.advance()
            self.progress(f'汉王正在写入第 {size[0]} 面 · 等待驱动回传')
        elif now-self.last>=15 and int(now-self.last)%5==0:
            report=f'驱动报数 {self.reported}，' if self.reported else ''
            self.progress(f'汉王{report}已收到 {self.received} 面，驱动落盘 {self.size[0]} 面。等待新数据 {int(now-self.last)} 秒，若驱动无响应请点「停止扫描」。')
        event=self.event
        if event is not None:
            idle=int(now-self.last)
            count=max(self.received,self.paths,self.size[0])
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
            self.record('idle_timeout',self.received)
            report=f'驱动报数 {self.reported}，' if self.reported else ''
            raise ValueError(f'汉王连续 6 分钟无新增扫描数据，{report}已收到 {self.received} 面图像。')


def _message(ws, deadline, cancel=None, activity=None, trace=None):
    remaining=deadline-time.monotonic()
    trace=activity or trace
    while True:
        check(cancel)
        if remaining<=0:
            if activity:activity.record('total_timeout',activity.received)
            elif trace:trace.record('device_timeout')
            raise ValueError('汉王扫描等待已达一小时上限。' if activity else '汉王设备列表未响应。'+_RECOVER)
        try:
            raw=ws.recv(timeout=min(.2 if cancel is not None else 1,remaining) if activity or cancel else remaining)
            if not activity:check(cancel)
            break
        except TimeoutError:
            check(cancel)
            remaining=deadline-time.monotonic()
            if activity:activity.tick()
    if isinstance(raw,bytes):
        if raw.startswith(b'\x89PNG'):return 'image',raw
        if len(raw)>65536 and not raw.startswith(b'$@$'):raise ValueError('汉王服务控制消息过大。')
        raw=raw.decode('utf-8')
    if raw.startswith('$@$'):
        return 'encoded',raw[3:]
    if len(raw)>65536:raise ValueError('汉王服务控制消息过大。')
    if raw.startswith('{') and len(raw)<4096:
        try:echo=json.loads(raw)
        except ValueError:echo=None
        if isinstance(echo,dict) and echo.get('command') in ('GetDeviceList','scan') and not any(
                k in echo for k in ('state','error','code','status')):
            return 'echo',echo
    for tag,key in [('@HWDevice@','devices'),('@HWPathInfo@','path'),('@HWNum@','count'),
                    ('@HWStateInfo@','state'),('@|@','log')]:
        if raw.startswith(tag):
            value=raw[len(tag):].strip()
            if key=='state':
                if len(value)>6 or not value.removeprefix('-').isdecimal():
                    raise ValueError('汉王驱动状态码异常。')
                if trace and trace.state!=value:
                    trace.state=value
                    trace.record('state',int(value))
                if value not in ('0','1','-1'):
                    if activity:activity.stoppable=False
                    raise ValueError(_ERRORS.get(int(value),'汉王服务错误')+'，状态码 '+value+'。请核对整叠纸张。')
            if key=='log' and ('完成上次扫描' in value or '等待上次扫描结束' in value):
                if trace:
                    trace.stoppable=False
                    trace.record('previous_busy')
                raise ValueError('汉王 WebScanner 仍在等待上次扫描结束。'+_RECOVER)
            return key,value
    raise ValueError('汉王服务返回了未识别的消息，已停止导入。')


def _device(ws,cancel=None,trace=None):
    check(cancel)
    ws.send(json.dumps({'command':'GetDeviceList'}))
    deadline=time.monotonic()+15
    while True:
        key,value=_message(ws,deadline,cancel,trace=trace)
        if key=='devices':
            drivers=[s.strip() for s in value.split('&&') if s.strip().casefold()==TWAIN_DEVICE.casefold()]
            if not drivers:
                raise ValueError('WebScan 未列出 HW-3100 系列驱动，请确认设备、驱动及 USB 连接。')
            if len(drivers)!=1:
                raise ValueError('WebScan 列出了多个同名驱动，请确认扫描设备后再试。')
            return drivers[0]


def repair_listener():
    """Restart only the installed local instance with no active TCP clients."""
    import subprocess
    exe=webscanner_executable()
    if not exe or not exe.is_file():raise ValueError('找不到本机汉王 WebScanner，请核对安装位置。')
    code=r"""
    $ErrorActionPreference='Stop'
    $exe=$env:GRADEDESK_WEBSCANNER_EXE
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
                          env={**os.environ,'GRADEDESK_WEBSCANNER_EXE':str(exe)},
                          timeout=15,capture_output=True,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if result.returncode not in (0,3):
        raise ValueError('没有重启服务。请确认汉王程序已退出，再点检测。')
    return probe()


def probe():
    with _connection() as ws:
        return _device(ws)


def _page(data, paper, index, encoded=None):
    if len(data)>_MAX:raise ValueError('单面扫描文件过大。')
    with Image.open(io.BytesIO(data)) as im:
        if im.format!='PNG' or im.mode not in ('RGB','RGBA') or im.n_frames!=1:
            raise ValueError('WebScan 未返回单页彩色 PNG，请检查驱动设置。')
        from core.scan_size import measurement
        if im.width*im.height>40_000_000:raise ValueError('单面扫描像素过高，请使用 300 DPI。')
        info=measurement(im.size,paper,im.info.get('dpi'),canvas_mm=(210,297))
        im.verify()
    return {'name':f'汉王扫描第 {index} 面','image':encoded or base64.b64encode(data).decode(),**info}


def capture_webscan(settings, directory, paper, duplex, progress, cancel):
    """两种旧档均只走免窗口采集。保留原档名作校准键，忽略旧调图开关。"""
    from core.scan_quality import enhanced_scan
    notify = settings.get('_notify_pages')
    if getattr(cancel, 'defer_webscan_cleanup', False):
        # 桌面服务在整个导入事务成功后清理。
        return enhanced_scan(scan_web, directory, paper, duplex, progress, notify, cancel)
    # 其他入口同样在处理完最后一面后才清理，防止增强异常丢失已收原图。
    event = cancel if cancel is not None else Event()
    event.defer_webscan_cleanup = True
    event.webscan_folder = None
    try:
        pages = enhanced_scan(scan_web, directory, paper, duplex, progress, notify, event)
        check(event)
    except Exception as exc:
        if folder := getattr(event,'webscan_folder',None):
            raise recovery_error(folder,exc) from exc
        raise
    else:
        if folder := getattr(event,'webscan_folder',None):
            shutil.rmtree(folder,ignore_errors=True)
        return pages
    finally:
        event.defer_webscan_cleanup = False
        event.webscan_folder = None


def _stop_scan(ws,activity):
    """只向本次连接发一次停止指令。排空迟到的大帧时不再解码或发布图像。"""
    activity.record('stopscan',activity.received)
    end=time.monotonic()+2
    # recv 有超时，但同步 send 可能因本地服务不再读取而阻塞。
    sock=getattr(ws,'socket',None)
    def interrupt():
        if isinstance(sock,socket.socket):
            try:sock.shutdown(socket.SHUT_RDWR)
            except OSError:pass
    guard=Timer(2,interrupt)
    guard.daemon=True
    guard.start()
    try:
        ws.send(json.dumps({'command':'stopscan'}))
        while (remaining:=end-time.monotonic())>0:
            try:raw=ws.recv(timeout=remaining)
            except TimeoutError:break
            prefix=raw[:16]
            if isinstance(prefix,bytes):prefix=prefix.decode('latin1')
            if prefix.startswith(('$@$','\x89PNG','@HWPathInfo@','@HWNum@')):
                activity.late_data=True
                activity.record('late_data')
            if len(raw)>64:continue
            if isinstance(raw,bytes):raw=raw.decode('ascii',errors='replace')
            if raw.strip() in ('@HWStateInfo@-1','@HWStateInfo@5'):
                activity.record('stop_ack',int(raw.strip().split('@')[-1]))
                return True
        activity.record('stop_timeout',activity.received)
    except Exception:
        activity.record('stop_timeout' if time.monotonic()>=end else 'stop_error',activity.received)
    finally:
        guard.cancel()
    return False


def _read_scan(ws,directory,paper,duplex,progress,notify=None,driver_ui=False,cancel=None,trace=None):
    # 保留 driver_ui 参数只为兼容旧调用。发送端始终由纸羽控制参数。
    folder=Path(directory).resolve()
    activity=trace or FeedActivity(folder,progress,duplex=duplex,cancel=cancel)
    device=_device(ws,cancel,activity)
    # 厂商 WebScan §6.1.2 仅在这两个开关均为 0 时保证采纳单双面、色彩和方向。
    # 整套沿用上次设置可能跳过空白背面。未公开的曝光、纠偏、纸型参数不下发。
    command=dict(command='scan',device=device,showui=0,scannerdefaultsettings=0,
                 resolution=300,pixeltype=2,rotation=0,duplex=int(duplex),typefile=1,
                 multidoc=0,storepath=str(folder),headfile='GradeDesk')
    check(cancel)
    ws.send(json.dumps(command,ensure_ascii=False))
    activity.last=activity.poll=time.monotonic()
    activity.record('start_feed',int(duplex))
    activity.record('request_dpi',command['resolution'])
    try:
        pages=_collect(ws,command,folder,paper,duplex,progress,notify,cancel,activity)
        activity.record('complete',len(pages))
        return pages
    except Exception:
        # Stop only this job on its original connection. Never reconnect and re-feed.
        if abort:=getattr(cancel,'scan_grade_abort',None):
            abort.set()
        activity.record('user_stop' if cancel is not None and cancel.is_set() else 'failed',activity.received)
        if cancel is not None and activity.stoppable:
            cancel.webscan_stop_ack=_stop_scan(ws,activity)
        raise
    finally:
        # 计时回调可能保留 activity 到批改结束，先释放暂存页列表和增强队列。
        activity.live=None


def _collect(ws,command,folder,paper,duplex,progress,notify,cancel,activity):
    start=activity.last
    pages=[];paths=[];last_count=None;seen=set()
    digests=[]
    live=None
    if notify and not duplex and getattr(cancel,'scan_grade_progress',None):
        from core.early_scan import WebScanPrefix
        live=activity.live=WebScanPrefix(activity,paper,notify)
        notify=live.confirm
    while True:
        try:
            key,value=_message(ws,start+3600,cancel,activity)
        except FinishFeed:
            activity.stoppable=False
            if not _stop_scan(ws,activity):
                cancel.webscan_stop_ack=False
                raise ValueError('手动结束未获驱动确认，已暂停导入。')
            snapshot=sorted(folder.glob('GradeDesk*.png'))
            n=max(len(snapshot),len(pages),len(paths))
            if activity.late_data or not n or n>200 or (duplex and n%2) or n!=max(activity.size[0],activity.received,activity.paths):
                raise ValueError('页数变化或双面缺页，请先核对。')
            if snapshot:
                if snapshot!=[folder/f'GradeDesk{i:06d}.png' for i in range(n)] or paths!=snapshot[:len(paths)]:
                    raise ValueError('落盘编号不连续或顺序不符，请核对。')
                paths=snapshot
            if cancel is not None:cancel.manual_finish=True
            break
        if key=='echo' and value not in (command,{'command':'GetDeviceList'}):
            activity.stoppable=False
            raise ValueError('收到其他扫描请求，已停止导入以免混入其他批次。')
        if key=='state' and value=='-1':
            activity.stoppable=False
            break
        if live:live.poll()
        if key=='count':
            if len(value)>6 or not value.isdecimal():raise ValueError('汉王驱动报数异常。')
            count=last_count=int(value)
            if activity.reported<count<=200:
                activity.advance()
                activity.reported=count
                activity.record('reported',count)
                progress(f'汉王正在扫描 · 驱动报数 {count}，已收到 {activity.received} 面')
            else:activity.tick()
            continue
        elif key=='path':
            activity.stoppable=False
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
            activity.stoppable=True
            seen.add(path);paths.append(path)
            activity.paths=len(paths)
            activity.record('path',len(paths))
        elif key in ('image','encoded'):
            encoded=value if key=='encoded' else None
            data=base64.b64decode(encoded,validate=True) if encoded is not None else value
            if len(pages)>=200:raise ValueError('请分批扫描，每批最多 200 面。')
            digest=hashlib.sha256(data).digest()
            page=live.match(len(pages),digest) if live else None
            if page is None:
                page=_page(data,paper,len(pages)+1,encoded)
                try:activity.preserve(len(pages)+1,data)
                except OSError as exc:raise ValueError('无法暂存回传图像，请检查恢复目录权限和磁盘空间。') from exc
            pages.append(page)
            digests.append(digest)
            del data
            activity.record("received",len(pages))
            activity.received=len(pages)
            check(cancel)
            if notify:notify(pages)
        else:
            activity.tick()
            continue
        if max(len(paths),len(pages))>200:raise ValueError('请分批扫描，每批最多 200 面。')
        activity.advance()
        elapsed=time.monotonic()-activity.first
        source=f'收到 {len(paths)} 个文件路径，' if len(paths)>len(pages) else ''
        progress(f'汉王扫描 · {source}已收到 {len(pages)} 面图像 · {elapsed:.1f} 秒')
    # Never concatenate path and image streams or deduplicate identical blank backs.
    manual=getattr(cancel,'manual_finish',False)
    if pages and paths and len(paths)!=len(pages) and not manual:
        raise ValueError('路径与图像面数不一致，请核对正反面。')
    for i,path in enumerate(paths,1):
        check(cancel)
        if live and i-1 in live.early:
            live.verify_file(i-1,path)
            if i>len(digests):
                pages.append(live.pages[i-1])
                activity.received=len(pages)
                activity.record('received',len(pages))
            continue
        if not path.is_file() and i<=len(digests):continue
        if path.resolve().parent!=folder or path.is_symlink() or path.stat().st_size>_MAX:
            raise ValueError('扫描文件不在本次临时目录中或文件过大。')
        data=path.read_bytes()
        if i>len(digests):
            pages.append(_page(data,paper,i))
            activity.received=len(pages)
            activity.record('received',len(pages))
            check(cancel)
            if notify:notify(pages)
        elif hashlib.sha256(data).digest()!=digests[i-1]:
            raise ValueError('回传图像与落盘文件顺序或内容不一致，已停止导入。')
    if pages:
        activity.record('first_width_px',pages[0]['scan_px'][0])
        activity.record('first_height_px',pages[0]['scan_px'][1])
        activity.record('effective_dpi',pages[0]['scan_dpi'])
    if not pages or (duplex and len(pages)%2):
        raise ValueError('未收到完整扫描页，请核对面数，双面扫描需要保留空白背面。')
    if last_count is not None and last_count not in (len(pages),len(pages)//(2 if duplex else 1)):
        raise ValueError('扫描仪报告数量与图像数量不符，请核对是否缺页。')
    check(cancel)
    if live:live.finish(pages,paths)
    progress(f'汉王扫描完成 · {len(pages)} 面 · 扫描用时 {time.monotonic()-activity.first:.1f} 秒')
    return pages


class RecoveryError(ValueError):pass


def recovery_error(folder,exc,ack=None,*,completed=False):
    stopped=isinstance(exc,ScanStopped)
    reason='本次扫描已取消，未导入这次的页面。' if stopped else f'{exc} 本次未导入。'
    def nonempty(f):
        try:return not f.is_symlink() and f.is_file() and f.stat().st_size>0
        except OSError:return False
    files=sum(1 for f in folder.glob('GradeDesk*.png') if nonempty(f))
    copies=sum(1 for d in folder.glob('received-*') if not d.is_symlink() and d.resolve().parent==folder
               for f in d.glob('Page*.png') if nonempty(f))
    if files or copies:
        saved=(f'驱动保留了 {files} 个扫描文件，纸羽保留了 {copies} 面回传图像（received 子目录）。'
               '两处可能重复，请只选一组，核对完整性和正背顺序后手动导入。')
    else:
        saved='当前没有可恢复的扫描文件，请勿按驱动报数认定已保存。'
    if ack is False:reason+='未收到驱动停止回执，纸羽已停止接收，驱动可能仍在运行。请勿立即重扫。'
    if not completed and _RECOVER not in reason:reason+='\n若 TWAIN 窗口仍在或驱动无响应，'+_RECOVER
    text=f'{reason}\n{saved}\n{folder}'
    return ScanStopped(text) if stopped else RecoveryError(text)


def scan_web(directory,paper,duplex,progress,notify=None,driver_ui=False,cancel=None):
    root=Path(os.environ.get('LOCALAPPDATA',tempfile.gettempdir()))/'GradeDesk'/'ScanRecovery'
    root.mkdir(parents=True,exist_ok=True)
    folder=Path(tempfile.mkdtemp(prefix=time.strftime('%Y%m%d-%H%M%S-'),dir=root)).resolve()
    trace=FeedActivity(folder,progress,duplex=duplex,cancel=cancel)
    trace.record('start',0)
    keep=True
    try:
        with _connection() as ws:
            pages=_read_scan(ws,folder,paper,duplex,progress,notify,False,cancel,trace)
        check(cancel)
        if getattr(cancel,'manual_finish',False):
            if len(list(folder.glob('GradeDesk*.png')))>len(pages):
                raise ValueError('又收到新页面，已暂停导入，请核对。')
            progress(f'手动结束，保留扫描文件于 {folder}')
        elif getattr(cancel,'defer_webscan_cleanup',False):
            cancel.webscan_folder=folder
        else:
            keep=False
        return pages
    except Exception as exc:
        if cancel is not None and cancel.is_set():exc=ScanStopped()
        trace.record('cancelled' if isinstance(exc,ScanStopped) else 'aborted')
        raise recovery_error(folder,exc,getattr(cancel,'webscan_stop_ack',None)) from exc
    finally:
        if not keep:shutil.rmtree(folder,ignore_errors=True)
