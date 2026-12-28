"""Background task runner with progress reporting, cancellation, and SSE streaming."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import json
from threading import Event, Lock
import time
import uuid

from core.app_log import format_exception_safe, get_logger

_LOG = get_logger('server.tasks')


class TaskStop(Event):
    """Coordinate a cancellation request with the start of an atomic save."""
    def __init__(self):
        super().__init__()
        self._gate = Lock()
        self._saving = False

    def begin_save(self):
        with self._gate:
            if self.is_set():
                return False
            self._saving = True
            return True

    def request(self):
        with self._gate:
            if self._saving:
                return False
            self.set()
            return True


@dataclass
class TaskRecord:
    id: str
    kind: str
    status: str = 'pending'
    message: str = '等待开始'
    progress: float | None = None
    result: object = None
    error: str | None = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    cancel_event: TaskStop = field(default_factory=TaskStop)
    changed_event: Event = field(default_factory=Event)

    def snapshot(self):
        return {
            'id': self.id,
            'kind': self.kind,
            'status': self.status,
            'message': self.message,
            'progress': self.progress,
            'result': self.result,
            'error': self.error,
            'updated_at': self.updated_at,
        }


class TaskManager:
    def __init__(self, max_workers=4):
        self._pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix='gradedesk-task')
        self._lock = Lock()
        self._tasks: dict[str, TaskRecord] = {}

    def submit(self, kind: str, fn, *, on_start=None, on_finish=None):
        task_id = uuid.uuid4().hex
        rec = TaskRecord(id=task_id, kind=kind)
        if on_start is not None:
            on_start(task_id)
        with self._lock:
            self._tasks[task_id] = rec
            if len(self._tasks) > 100:
                oldest = sorted(self._tasks.values(), key=lambda t: t.created_at)[:-60]
                for item in oldest:
                    if item.status in ('done', 'error', 'cancelled'):
                        self._tasks.pop(item.id, None)

        def report(message: str, progress: float | None = None):
            with self._lock:
                if rec.kind == 'analyze' and rec.cancel_event.is_set():
                    return
                rec.message = str(message)
                if progress is not None:
                    rec.progress = max(0.0, min(1.0, float(progress)))
                rec.updated_at = time.time()
                rec.changed_event.set()

        def runner():
            started = time.monotonic()
            _LOG.info('后台任务开始 kind=%s id=%s', kind, task_id[:8])
            with self._lock:
                rec.status = 'running'
                rec.message = '正在执行…'
                rec.updated_at = time.time()
                rec.changed_event.set()
            try:
                value = fn(report, rec.cancel_event)
                elapsed = time.monotonic() - started
                with self._lock:
                    if rec.cancel_event.is_set():
                        rec.status = 'cancelled'
                        rec.message = '已取消'
                        _LOG.info('后台任务已取消 kind=%s id=%s elapsed=%.2fs', kind, task_id[:8], elapsed)
                    else:
                        rec.status = 'done'
                        if isinstance(value, dict) and (
                            int(value.get('unprocessed') or 0) > 0
                            or int(value.get('partial') or 0) > 0
                            or value.get('stop_reason') in ('budget_reached', 'budget_too_low')
                        ):
                            total_n = max(1, int(value.get('total') or 1))
                            part_n = max(0, int(value.get('partial') or 0))
                            full_n = max(
                                0,
                                int(value['fully_completed'])
                                if value.get('fully_completed') is not None
                                else (int(value.get('completed') or 0) - part_n),
                            )
                            fail_n = max(0, int(value.get('failed') or 0))
                            ratio = (full_n + 0.5 * part_n + fail_n) / total_n
                            rec.progress = max(0.0, min(0.99, ratio))
                            rec.message = str(
                                value.get('summary_message')
                                or f'已暂停：已完成 {full_n}/{total_n} 份，剩余 {value.get("unprocessed", 0)} 份未批改'
                            )
                        else:
                            rec.progress = 1.0
                            rec.message = (
                                str(value['summary_message'])
                                if isinstance(value, dict) and value.get('summary_message')
                                else '已完成'
                            )
                        rec.result = value
                        _LOG.info('后台任务完成 kind=%s id=%s elapsed=%.2fs', kind, task_id[:8], elapsed)
                    rec.updated_at = time.time()
                    rec.changed_event.set()
            except Exception as exc:
                elapsed = time.monotonic() - started
                cancelled = rec.cancel_event.is_set()
                if cancelled:
                    _LOG.info('后台任务取消退出 kind=%s id=%s elapsed=%.2fs', kind, task_id[:8], elapsed)
                else:
                    _LOG.error(
                        '后台任务失败 kind=%s id=%s elapsed=%.2fs error=%s',
                        kind,
                        task_id[:8],
                        elapsed,
                        format_exception_safe(exc),
                    )
                with self._lock:
                    rec.status = 'cancelled' if cancelled else 'error'
                    rec.error = str(exc)
                    rec.message = str(exc) or '任务执行失败'
                    rec.updated_at = time.time()
                    rec.changed_event.set()
            finally:
                if on_finish is not None:
                    on_finish(task_id)

        self._pool.submit(runner)
        return rec.snapshot()

    def get(self, task_id: str):
        with self._lock:
            rec = self._tasks.get(task_id)
            return rec.snapshot() if rec else None

    def cancel(self, task_id: str):
        with self._lock:
            rec = self._tasks.get(task_id)
            if not rec:
                return None
            if rec.status in ('done','error','cancelled') or not rec.cancel_event.request():
                return rec.snapshot()
            rec.message = '正在取消…'
            rec.updated_at = time.time()
            rec.changed_event.set()
            return rec.snapshot()

    def iter_events(self, task_id: str):
        with self._lock:
            rec = self._tasks.get(task_id)
        if rec is None:
            yield f'event: error\ndata: {json.dumps({"detail": "找不到任务"}, ensure_ascii=False)}\n\n'
            return
        while True:
            # Clear before sampling so cancellation during a yielded event isn't lost.
            with self._lock:
                rec.changed_event.clear()
                snap = rec.snapshot()
            yield f'data: {json.dumps(snap, ensure_ascii=False)}\n\n'
            if snap['status'] in ('done', 'error', 'cancelled'):
                break
            rec.changed_event.wait(timeout=1.0)

    def shutdown(self):
        self._pool.shutdown(wait=False, cancel_futures=True)
