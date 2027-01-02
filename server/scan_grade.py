"""Single-sided feeder batch. Stage marks until the driver has verified the final page order."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from copy import deepcopy
import os
from pathlib import Path
import shutil
import sys
import tempfile
from threading import Lock, Event
import time
from uuid import uuid4

from core.hanvon_webscan import DRIVER_UI, PROFILE
from core.card_side import check_single_sides
from core.layout import enforce_run_review_holds, review_issue
from core.scan_size import scan_problem
from core.scan_staging import ScanStaging
from core.spending import request_stopped
from server.question_batch import layout_token


@contextmanager
def _naps_recovery(enabled):
    if not enabled:
        yield None
        return
    root = Path(os.environ.get('LOCALAPPDATA',tempfile.gettempdir()))/'GradeDesk'/'ScanRecovery'
    root.mkdir(parents=True,exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix='naps2-',dir=root)).resolve()
    try:
        yield folder
    except Exception as exc:
        raise ValueError(f'{exc}\n未提交本批成绩。请等进纸停止，再核对恢复目录中的 verified（已核验页）'
                         f'与 driver（驱动文件，可能不完整）。两处可能重复，勿重复导入。\n{folder}') from exc
    else:
        shutil.rmtree(folder,ignore_errors=True)


class _StopRequests:
    """Stop queued retries on driver failure without misreporting it as a user cancellation."""
    def __init__(self,cancel,abort):
        self.cancel,self.abort = cancel,abort

    def is_set(self):
        return self.abort.is_set() or self.cancel.is_set()

    def wait(self,seconds):
        return self.is_set() or self.cancel.wait(seconds) or self.abort.is_set()


def start(session, tasks, *, mode, name='', class_id='', confirmed=False, math_audit=False):
    from server import workflow_ops as wf
    if confirmed is not True:
        raise ValueError('请先确认边扫边批会直接建立新批次，模型请求可能计费。')
    stream = ScanBatch(name,class_id)
    return wf.start_grade_task(session,tasks,stream.batch['id'],mode=mode,scan_batch=stream,math_audit=math_audit)


class ScanBatch:
    def __init__(self,name,class_id):
        self.batch = dict(id=uuid4().hex, name=name.strip() or '批次'+time.strftime('%m%d_%H%M'),
                          reverse_scan=False, duplex=False)
        self.class_id = class_id
        self.runs = {}
        self.blocked = {}
        self.lock = Lock()
        self.seen = []
        self.scanned = self.completed = self.finished = 0
        self.phase = ''
        self.closed = False
        self.abort = Event()

    def preflight(self,session):
        from server.workflow_ops import layout_is_approved
        session._ensure_no_active_project_task('边扫边批')
        devices = session.local_preferences.devices
        profile = devices.get('scanner_profile') or ''
        self.naps = profile.startswith(('twain:', 'wia:')) and bool(profile.partition(':')[2].strip())
        caps = session._scan_capabilities(profile)
        if (sys.platform!='win32' or not (self.naps or profile in (PROFILE,DRIVER_UI))
                or not caps.get('feeder')):
            raise ValueError('边扫边批需要 Windows 汉王 WebScan 或 NAPS2 WIA/TWAIN 单面输稿器。')
        self.executable = devices.get('scanner_exe') or ''
        if self.naps and not caps.get('scan_grade'):
            raise ValueError('请先核对是否支持输稿器，并在设备设置中选择 NAPS2.Console.exe。')
        self.profile = profile
        project = session.project
        if len(project.get('blank',()))!=1 or self._pending(project) or getattr(session,'scan_stop',None):
            raise ValueError('请使用单面模板，并先处理已有扫描草稿。')
        if not layout_is_approved(project,project.get('questions',[])):
            raise ValueError('请先到第 2 步确认全部题框。')
        if self.class_id:
            classroom = next((c for c in session.class_register.list(include_archived=False)
                              if c['id']==self.class_id),None)
            if not classroom:
                raise ValueError('所选班级不存在或已归档。')
            self.batch['classroom'] = dict(id=classroom['id'],name=classroom['name'])

    @staticmethod
    def _pending(project):
        pending = project.get('pending_scan') or {}
        return bool(pending)

    def bind(self,session,rev,paper,start):
        self.project = session.project
        self.layout_version = session.project.get('layout_engine_version')
        self.token = layout_token(session)
        self.rev,self.paper,self.start = rev,list(paper),start
        self.blank = deepcopy(session.project['blank'])

    def _validate(self,session):
        p = session.project
        if (p is not self.project or p['revision']!=self.rev or layout_token(session)!=self.token
                or p.get('layout_engine_version')!=self.layout_version
                or p['blank']!=self.blank or self._pending(p) or len(p['submissions'])!=self.start
                or session.local_preferences.devices.get('scanner_profile')!=self.profile
                or (self.naps and session.local_preferences.devices.get('scanner_exe')!=self.executable)
                or list(p.get('settings',{}).get('paper') or session.equipment['paper'])!=self.paper):
            raise ValueError('作业、模板或扫描设置已变更，未写入本次批次。')

    def progress(self,report,ordinal=0,msg='',*,scanned=0,phase=''):
        # 驱动报数、稳定页、完成批改分别计数。未完成或被拦截的页不计入已批。
        with self.lock:
            self.scanned = max(self.scanned,scanned)
            if phase:
                self.phase = phase
            received = len(self.seen)
            count = max(received,self.scanned)
            waiting = self.phase in ('driver','export') and count>received
            prefix = '驱动报数' if waiting else '已扫'
            parts = [f'{prefix} {count} 面', f'已收 {received} 面', f'已批 {self.completed} 份']
            if self.blocked:
                parts.append(f'待核对纸面 {len(self.blocked)} 份')
            if ordinal:
                parts.append(f'第 {ordinal} 份：{msg}')
            elif self.closed:
                parts.append('已收齐，正在汇总批改结果')
            elif waiting:
                parts.append('正在导出' if self.phase=='export' else '等待完整图像，部分驱动扫完才导出')
            elif self.phase=='bulk':
                parts.append('驱动整叠导出，正在逐页核验并批改')
            elif self.phase=='verify':
                parts.append('正在核对导出页序')
            elif count>received:
                parts.append('正在处理扫描图像')
            elif received:
                parts.append('等待下一面或驱动确认结束')
            ratio = .1+.83*self.finished/max(1,count) if self.closed else None
            report(' · '.join(parts),ratio)

    def save_run(self,run):
        enforce_run_review_holds(run)
        summary = run['auto_review_summary']
        summary['remaining'] = sum(bool(review_issue(q)) for q in run['results'])
        with self.lock:
            self.runs[run['submission']] = run
        return True,summary

    def run(self,session,subs,items,process,grader,workers,records,report,cancel,cache_dirty):
        from server import workflow_ops as wf
        futures = []
        # Keep the teacher's explicit spending limits. Auto budget grows only with pages actually received.
        per_page = grader.get('max_calls') if grader.get('_auto_max_calls',True) else None
        grader['_cancel_event'] = _StopRequests(cancel,self.abort)

        def worker(item):
            idx = item[1][0]
            if self.abort.is_set() or cancel.is_set():
                return idx,None,None
            with session._lock:
                self._validate(session)
            page = subs[idx]['pages'][0]
            if self.project.get('card_mode') and not scan_problem([page]):
                page = check_single_sides([page],lambda _:None,cancel)[0]
            # Do the full-size image check off the driver's callback thread. A minor
            # dimension difference still goes through normal registration.
            issue = scan_problem([page],teacher=self.naps)
            if page.get('card_scan_faint'):
                issue = '疑似空白背面或过浅'
            elif page.get('hanvon_paper_check') and page.get('scan_policy')=='verify':
                issue = '纸边未确认'
            if issue:
                with self.lock:
                    self.blocked[idx] = issue
                return idx,None,None
            if grader['_cancel_event'].is_set():
                return idx,None,None
            if per_page:
                with grader['_request_lock']:
                    meter = grader['_meter']
                    meter['scan_call_limit'] = meter.get('scan_call_limit',0)+per_page
            if trace:=getattr(cancel,'scan_grade_record',None):
                trace('grade_start',item[0])
            self.progress(report,item[0],'开始批改')
            return process(item)

        # 原图、增强图和配准后的复核底图共用一个后台写入队列。图片按对象匹配，
        # 即使批改乱序完成，也不会影响提交顺序。失败时由 ScanStaging 回退到内存原图。
        staged, reviews = [], []

        def tracked_worker(item,stage):
            result = worker(item)
            idx,counts,_ = result
            with self.lock:
                review = self.runs.get(idx,{}).get('review_pages') or {}
                for key,page in review.items():
                    if isinstance(page,dict) and 'image' in page:
                        staged.append(page)
                        reviews.append((review,key))
                stage.push(staged)
                self.finished += 1
                if counts and not counts.get('partial_run'):
                    self.completed += 1
                    if trace:=getattr(cancel,'scan_grade_record',None):
                        trace('graded',self.completed)
            if not grader['_cancel_event'].is_set():
                self.progress(report)
            return result

        def scan():
            report('正在等待 NAPS2 导出完整单面扫描页，部分驱动会在整叠扫完后导出…' if self.naps else '正在连接单面输稿器…',.01)
            with session._lock:
                self._validate(session)
            pool_size = max(1,min(4,workers))
            with ScanStaging() as stage, ThreadPoolExecutor(max_workers=pool_size) as pool:
                def receive(pages):
                    if cancel.is_set() or self.abort.is_set():
                        return
                    if len(pages)<len(self.seen) or any(
                            a is not b and a!=b for a,b in zip(self.seen,pages)):
                        raise ValueError('本次回传页面的内容或顺序已改变，已停止批改。')
                    with self.lock:
                        staged.extend(pages[len(self.seen):])
                        stage.push(staged)
                    for page in pages[len(self.seen):]:
                        idx = len(subs)
                        with self.lock:
                            self.seen.append(page)
                            number = len(self.seen)
                        subs.append(dict(id=uuid4().hex, batch_id=self.batch['id'], pages=[page],
                                         mapping=[1], name=f"{self.batch['name']} / {number:03d}",
                                         paper_confirmed=True))
                        items.append((idx,None,None))
                        futures.append(pool.submit(tracked_worker,(number,items[-1]),stage))
                    self.progress(report)

                try:
                    # 只在已确认的单面任务期间启用落盘监听，不影响普通采集和双面。
                    cancel.scan_grade_progress = lambda count,phase: self.progress(report,scanned=count,phase=phase)
                    cancel.scan_grade_abort = self.abort
                    try:
                        pages = wf.capture(session,self.paper,False,scan_mode='feeder',
                                           on_pages=receive,cancel_event=cancel,naps2_folder=folder)
                    finally:
                        del cancel.scan_grade_progress
                        del cancel.scan_grade_abort
                    with self.lock:
                        self.closed = True
                    receive(pages)
                    if not pages or len(pages)!=len(self.seen) or any(
                            a is not b and a!=b for a,b in zip(self.seen,pages)):
                        raise ValueError('回传页数或顺序与扫描文件不一致，未写入批次。')
                    partial = 0
                    for future in as_completed(futures):
                        _,counts,_ = future.result()
                        if counts and counts.get('partial_run'):
                            partial += 1
                        if cancel.is_set():
                            raise ValueError('已取消边扫边批。')
                        self.progress(report)
                    report(f'已扫 {len(pages)} 面 · 已批 {self.completed} 份 · 正在保存扫描页与批改结果…',.96)
                    saved = stage.finish([*pages,*(review[key] for review,key in reviews)])
                    for (review,key),page in zip(reviews,saved[len(pages):]):
                        review[key] = page
                    saved = saved[:len(pages)]
                    with session._lock:
                        self._validate(session)
                        if cancel.is_set() or (hasattr(cancel,'begin_save') and not cancel.begin_save()):
                            raise ValueError('已取消边扫边批。')
                        for idx,(sub,page) in enumerate(zip(subs[self.start:],saved), self.start):
                            if idx in self.blocked:
                                sub['paper_confirmed'] = False
                                if not scan_problem([page]):
                                    page = dict(page,scan_grade_hold=self.blocked[idx])
                            sub['pages'] = [page]
                        self.batch.update(count=len(saved))
                        project = session.project
                        # 与扫描页、成绩一起提交，取消或保存失败时不能留下迁移标记。
                        wf._install_import(session, submissions=subs,
                            layout_engine_version=project.get('layout_engine_version',wf.LAYOUT_ENGINE_VERSION),
                            batches=[*project.get('batches',[]),self.batch],
                            runs=[*project['runs'],*(self.runs[k] for k in sorted(self.runs))],
                            records=[*project.get('records',[]),*records])
                except Exception:
                    self.abort.set()
                    for f in futures:
                        f.cancel()
                    raise
            count = len(pages)
            done = len(self.runs)
            remaining = sum(r['auto_review_summary']['remaining'] for r in self.runs.values())
            msg = f'已导入 {count} 份，批完 {done-partial} 份，待复核 {remaining} 题。'
            if self.blocked:
                numbers = '、'.join(f'{idx-self.start+1:03d}' for idx in sorted(self.blocked))
                msg += f'第 {numbers} 份需核对纸面并补扫。'
            unfinished = count-done+partial-len(self.blocked)
            if unfinished:
                reason = '已达本次调用上限' if request_stopped(grader) else '请检查连接或额度'
                msg += f'还有 {unfinished} 份未批完，{reason}，可继续批改。'
            return dict(batch_id=self.batch['id'],count=count,total=count,completed=done,
                        fully_completed=done-partial,partial=partial,failed=count-done,
                        remaining=remaining,summary_message=msg)

        try:
            with _naps_recovery(self.naps) as folder:
                return wf.run_scan_request(self.batch['id'],scan)
        except Exception:
            # The model may already have billed these calls even though no batch was installed.
            with session._lock:
                if session.project is self.project and (records or cache_dirty['flag']):
                    self.project.setdefault('records',[]).extend(records)
                    session.dirty = True
                    try:
                        wf._checkpoint(session)
                    except (OSError,ValueError,RuntimeError):
                        session.dirty = True
            raise
        finally:
            if hasattr(cancel,'scan_grade_record'):
                del cancel.scan_grade_record
