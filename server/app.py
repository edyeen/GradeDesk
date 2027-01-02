"""FastAPI application exposing GradeDesk core/ over authenticated localhost HTTP."""
from contextlib import asynccontextmanager
from pathlib import Path
import secrets
import threading
import time
from typing import Any, Literal
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StrictBool, StrictInt

from core.app_log import (
    build_diagnostic_report,
    configure_logging,
    format_exception_safe,
    get_logger,
    log_dir,
    read_recent_logs,
)
from core.classrooms import roster_template_bytes
from core.native_dialog import pick_path as native_pick_path
from core.platform_utils import open_path, open_print_settings
from core.version import APP_VERSION
from server.session import ProjectConflictError, WorkspaceSession
from server.tasks import TaskManager
from server import review_print_ops as rp
from server import workflow_ops as wf
from server import learning_ops as learn


class OpenProjectBody(BaseModel):
    path: str
    discard_unsaved: bool = False


class NewProjectBody(BaseModel):
    discard_unsaved: bool = False


class SaveProjectBody(BaseModel):
    path: str | None = None


class WorkingClassBody(BaseModel):
    class_id: str = ''


class ClassNameBody(BaseModel):
    name: str


class ArchiveClassBody(BaseModel):
    archived: bool = True


class UpdateStudentsBody(BaseModel):
    students: list[dict[str, Any]] = Field(default_factory=list)


class ImportRosterBody(BaseModel):
    path: str
    sheet_name: str | None = None
    allow_conflicts: bool = False


class PreviewRosterBody(BaseModel):
    path: str


class ExportRosterTemplateBody(BaseModel):
    path: str


class BatchImportClassesBody(BaseModel):
    preview_id: str | None = None
    path: str
    sheet_names: list[str] | None = None
    allow_conflicts: bool = False


class EquipmentBody(BaseModel):
    items: list[str]
    paper: Any
    devices: dict[str, str] | None = None


class OpenPathBody(BaseModel):
    path: str


class ExportDiagnosticBody(BaseModel):
    path: str
    lines: int = Field(default=200, ge=20, le=1000)


class PickPathBody(BaseModel):
    kind: str = 'file'
    title: str = ''
    extensions: list[str] = Field(default_factory=list)
    default_name: str = ''


class SetupImportBody(BaseModel):
    hanvon_batch_driver: StrictBool = False
    scan: bool=False
    duplex: bool=False
    scan_mode: str | None = None
    kind: str = 'blank'
    paths: list[str]
    teacher_reference: bool = False
    student_answer_source: bool = False
    append: bool = False
    physical: bool = False
    answer_key: bool = False
    teacher_demo: bool = False
    card_paper: Literal['blank', 'student'] | None = None


class StackImportBody(BaseModel):
    hanvon_batch_driver: StrictBool = False
    auto_card_side: StrictBool = False
    source: str = 'scan'
    import_id: str | None = None
    paths: list[str] | None = None
    scan_mode: str | None = None
    duplex: bool = False
    answer_source: str = 'teacher'
    name: str | None = None
    class_id: str | None = None


class SetupOptionsBody(BaseModel):
    card_mode: bool|None=None
    pasted: str|None=None
    teacher_answers: bool | None = None
    student_answer_source: bool | None = None
    instructions: str | None = None
    paper: Any = None


class AnalyzeBody(BaseModel):
    card_retry: str | None = None
    layout_token: str | None = None
    instructions: str | None = None
    teacher_answers: bool | None = None
    student_answer_source: bool | None = None


class BulkConfirmBody(BaseModel):
    override_ids: list[str] | None = None


class PendingImportBody(BaseModel):
    hanvon_batch_driver: StrictBool = False
    name: str | None = None
    class_id: str | None = None
    booklet_pages: str | None = None
    scan: bool=False
    scan_mode: str | None = None
    side: str = 'fronts'
    paths: list[str]
    is_photos: bool = False


class PendingOptionsBody(BaseModel):
    name: str | None = None
    class_id: str | None = None
    reverse: bool | None = None


class PendingEditBody(BaseModel):
    side: str
    row: int
    action: str
    target_row: int | None = None


class CommitBatchBody(BaseModel):
    name: str | None = None
    class_id: str | None = None


class BatchClassBody(BaseModel):
    class_id: str = ''


class RescanBody(BaseModel):
    sheet_id: str
    side: int = 0
    paths: list[str] = Field(default_factory=list)
    scan_mode: str | None = None


class ConfirmRescanBody(BaseModel):
    token: str


class ExcludeSubmissionBody(BaseModel):
    excluded: bool


class BatchPairingBody(BaseModel):
    assignments: dict[str, str] = Field(default_factory=dict)
    absent_student_ids: list[str] = Field(default_factory=list)


class PairingChangesBody(BaseModel):
    assignments: dict[str, str]
    absent_student_ids: list[str] | None = None


class AutoPairBody(BaseModel):
    online: bool = False
    refresh_unlocked: bool = False


class ScanGradeBody(BaseModel):
    mode: str
    math_audit: StrictBool = False
    name: str = ''
    class_id: str = ''
    confirmed: StrictBool = False


class GradeBatchBody(BaseModel):
    math_audit: StrictBool = False
    question_id: str | None = None
    mode: str = 'fast'
    submission_index: int | None = None
    full: bool = False
    preserve_teacher: bool = True


class BatchOffsetBody(BaseModel):
    batch_id: str = ''
    side: int = 1
    dx: float = 0.0
    dy: float = 0.0


class ExportDigitalBody(BaseModel):
    batch_id: str
    path: str
    annotated: bool = True
    numbers: str = ''
    open_after: bool = False


class FacePdfBody(BaseModel):
    batch_id: str
    numbers: str = ''
    compensate: bool | None = None
    side: int = 1
    action: str = 'preview'
    folder: str | None = None
    mode: str = 'simplex'
    reverse: bool = False


class DuplexPdfBody(BaseModel):
    batch_id: str
    numbers: str = ''
    action: str = 'preview'
    folder: str | None = None
    mode: str = 'duplexlong'
    reverse: bool = False


class CalibrationProbeBody(BaseModel):
    direct_print: bool = False


class SaveCalibrationBody(BaseModel):
    side: int = 1
    shifts: list[float]


class StatReportBody(BaseModel):
    blank_path: str | None = None
    preview_id: str | None = None
    batch_ids: list[str] | None = None
    choices: bool=False
    attendance: bool=False
    batch_id: str | None = None
    action: str = 'preview'
    path: str | None = None
    answers: bool = True
    rates: bool = True
    summary: bool = True


class DeviceSheetBody(BaseModel):
    action: str
    paper: str
    printer: str = ''
    path: str | None = None
    measured: bool = False
    shifts: list[float] | None = None
    scan_mode: str | None = None


class PaperSetupBody(BaseModel):
    action: str
    side: int = 1
    path: str | None = None
    batch_id: str = ''
    crop_mm: list[float] | None = None
    fixed_origin: bool = False
    numbers: str = ''


class ScorecardBody(BaseModel):
    title: str = ''
    batch_id: str
    action: str = 'preview'
    path: str | None = None


class StatsCsvBody(BaseModel):
    batch_ids: list[str] | None = None
    batch_id: str | None = None
    path: str


class ArchiveLearningBody(BaseModel):
    batch_id: str
    name: str | None = None
    day: str | None = None
    source_token: str | None = None


class PrepareSourceBody(BaseModel):
    batch_id: str
    paths: list[str] | None = None
    token: str | None = None


class SuggestSourceBody(BaseModel):
    token: str
    consent: StrictBool
    prompts: list[dict] | None = None


class ConfirmSourceBody(BaseModel):
    token: str
    rows: list[dict]
    confirmed: StrictBool


class PracticeTarget(BaseModel):
    class_id: str
    student_id: str
    key: str


class GeneratePracticeBody(PracticeTarget):
    count: StrictInt
    level: str = ''
    consent: StrictBool
    local: StrictBool = False


class ExportPracticeBody(PracticeTarget):
    token: str
    items: list[dict]
    paper: Literal['A4', '16K']
    kind: Literal['student', 'teacher', 'project']
    path: str
    confirmed: StrictBool


class ExportLearningCsvBody(BaseModel):
    class_id: str
    student_id: str | None = None
    path: str
    scope: str = '当前选择'


class ExportCorrectionsBody(BaseModel):
    class_id: str
    student_id: str
    keys: list[str]
    paper: Literal['A4','16K']
    path: str


def create_app(
    *,
    data_dir: str | Path | None = None,
    token: str | None = None,
    static_dir: str | Path | None = None,
    on_shutdown_request=None,
) -> FastAPI:
    configure_logging('backend', secret_tokens=(token,) if token else ())
    req_log = get_logger('server.http')
    session = WorkspaceSession(data_dir=data_dir)
    tasks = TaskManager()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            yield
        finally:
            session.stop_mobile_receiver()
            tasks.shutdown()

    app = FastAPI(title='GradeDesk Local Core Service', version=APP_VERSION, lifespan=lifespan)
    app.state.session = session
    app.state.tasks = tasks
    app.state.token = token

    app.add_middleware(
        CORSMiddleware,
        allow_origins=['tauri://localhost', 'http://tauri.localhost', 'https://tauri.localhost'],
        allow_origin_regex=r'^(https?://(localhost|127\.0\.0\.1)(:\d+)?)$',
        allow_credentials=False,
        allow_methods=['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS'],
        allow_headers=['Authorization', 'Content-Type'],
    )

    @app.middleware('http')
    async def require_token(request: Request, call_next):
        started = time.monotonic()
        if token and request.url.path.startswith('/api/') and request.method != 'OPTIONS' and request.url.path != '/api/health':
            header = request.headers.get('authorization', '')
            bearer = header[7:].strip() if header.lower().startswith('bearer ') else ''
            query_allowed = (
                request.url.path.startswith('/api/media/')
                or (request.url.path.startswith('/api/tasks/') and request.url.path.endswith('/events'))
            )
            query_token = request.query_params.get('token', '') if query_allowed else ''
            supplied = bearer or query_token
            if not supplied or not secrets.compare_digest(supplied, token):
                path = request.url.path if request.url.path in known_paths else '<unknown>'
                req_log.warning('%s %s -> 401 (unauthorized)', request.method, path)
                return JSONResponse(status_code=401, content={'detail': '未授权的本地请求'})
        try:
            response = await call_next(request)
        except Exception as exc:
            elapsed_ms = (time.monotonic() - started) * 1000.0
            req_log.error(
                '%s %s -> 500 (%.0fms) %s',
                request.method,
                getattr(request.scope.get('route'), 'path', '<unknown>'),
                elapsed_ms,
                format_exception_safe(exc),
            )
            raise
        if response.status_code >= 400 and request.url.path != '/api/health':
            path = getattr(request.scope.get('route'), 'path', '<unknown>')
            elapsed_ms = (time.monotonic() - started) * 1000.0
            log = req_log.error if response.status_code >= 500 else req_log.warning
            log('%s %s -> %d (%.0fms)', request.method, path, response.status_code, elapsed_ms)
        return response

    @app.exception_handler(ProjectConflictError)
    async def handle_project_conflict(_request: Request, exc: ProjectConflictError):
        return JSONResponse(status_code=409, content={'detail': str(exc), 'code': exc.code})

    def _run(fn):
        try:
            return fn()
        except ProjectConflictError:
            raise
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except OSError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    def _scan_run(scan_id,fn):
        return _run(lambda: wf.run_scan_request(scan_id,fn))

    @app.get('/api/health')
    def health():
        return {'ok': True, 'service': 'gradedesk-core'}

    @app.get('/api/system/info')
    def system_info():
        return session.system_info()

    @app.post('/api/system/devices/detect')
    def system_detect_devices():
        return _run(session.detect_devices)

    @app.post('/api/system/open-path')
    def system_open_path(body: OpenPathBody):
        target = Path(body.path).expanduser()
        if not target.exists():
            raise HTTPException(status_code=404, detail=f'找不到文件或目录：{target}')
        _run(lambda: open_path(target))
        return {'ok': True}

    @app.post('/api/system/open-print-settings')
    def system_open_print_settings():
        _run(open_print_settings)
        return {'ok': True}

    @app.get('/api/system/logs')
    def system_logs(lines: int = Query(default=200, ge=10, le=1000)):
        return read_recent_logs(max_lines=lines)

    @app.get('/api/system/logs/report')
    def system_logs_report(lines: int = Query(default=160, ge=20, le=500)):
        info = session.system_info()
        report = build_diagnostic_report({'运行平台': info.get('platform', '')}, max_lines=lines)
        return {'report': report}

    @app.post('/api/system/logs/open')
    def system_logs_open():
        target = log_dir()
        target.mkdir(parents=True, exist_ok=True)
        _run(lambda: open_path(target))
        return {'ok': True, 'log_dir': str(target)}

    @app.post('/api/system/logs/export')
    def system_logs_export(body: ExportDiagnosticBody):
        out_path = Path(body.path).expanduser()
        info = session.system_info()
        report = build_diagnostic_report({'运行平台': info.get('platform', '')}, max_lines=body.lines)

        def _write():
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(report, encoding='utf-8-sig')
            return {'ok': True, 'path': str(out_path)}

        return _run(_write)

    @app.post('/api/system/pick-path')
    def system_pick_path(body: PickPathBody):
        def _pick():
            chosen = native_pick_path(
                body.kind,  # type: ignore[arg-type]
                title=body.title,
                extensions=body.extensions,
                default_name=body.default_name,
            )
            if body.kind == 'multiple':
                paths = list(chosen or [])
                return {'paths': paths, 'cancelled': not paths}
            return {'path': chosen, 'cancelled': chosen is None}

        return _run(_pick)

    @app.post('/api/system/shutdown')
    def system_shutdown():
        def _stop():
            with session._lock:
                session._ensure_no_active_project_task('退出')
                if any(t.status in ('pending', 'running') for t in tasks._tasks.values()):
                    raise ProjectConflictError('仍有后台任务在运行，请等待完成或先取消后再退出。', code='task_busy')
                session._persist_before_switch()
            if callable(on_shutdown_request):
                threading.Timer(0.15, on_shutdown_request).start()
            return {'ok': True}

        return _run(_stop)

    @app.get('/api/projects/state')
    def project_state():
        return session.state_summary()

    @app.get('/api/projects/recent')
    def recent_projects():
        return {'items': session.recent_projects()}

    @app.get('/api/projects/draft')
    def draft_info():
        return session.draft_info()

    @app.post('/api/projects/new')
    def create_project(body: NewProjectBody | None = None):
        discard = bool(body and body.discard_unsaved)
        return _run(lambda: session.new_assignment(discard_unsaved=discard))

    @app.post('/api/projects/open')
    def open_project(body: OpenProjectBody):
        return _run(lambda: session.open_project(body.path, discard_unsaved=body.discard_unsaved))

    @app.post('/api/projects/save')
    def save_project(body: SaveProjectBody):
        return _run(lambda: session.save_project(body.path))

    @app.post('/api/projects/working-class')
    def set_working_class(body: WorkingClassBody):
        return _run(lambda: session.set_working_class(body.class_id))

    @app.get('/api/classes')
    def list_classes(include_archived: bool = Query(default=False)):
        return {'items': session.list_classes(include_archived=include_archived)}

    @app.get('/api/classes/roster-template')
    def download_roster_template():
        content = _run(roster_template_bytes)
        encoded = quote('班级名单导入模板.xlsx')
        return Response(
            content=content,
            media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            headers={
                'Content-Disposition': f"attachment; filename=\"roster-template.xlsx\"; filename*=UTF-8''{encoded}",
            },
        )

    @app.post('/api/classes/roster-template')
    def export_roster_template(body: ExportRosterTemplateBody):
        return _run(lambda: session.export_roster_template(body.path))

    @app.post('/api/classes/batch-import/preview')
    def preview_batch_import_classes(body: PreviewRosterBody):
        return _run(lambda: session.preview_batch_class_import(body.path))

    @app.post('/api/classes/batch-import')
    def batch_import_classes(body: BatchImportClassesBody):
        return _run(lambda: session.batch_import_classes(
            body.path, body.sheet_names, allow_conflicts=body.allow_conflicts, preview_id=body.preview_id,
        ))

    @app.post('/api/classes')
    def create_class(body: ClassNameBody):
        return _run(lambda: session.create_class(body.name))

    @app.patch('/api/classes/{class_id}')
    def rename_class(class_id: str, body: ClassNameBody):
        return _run(lambda: session.rename_class(class_id, body.name))

    @app.post('/api/classes/{class_id}/archive')
    def archive_class(class_id: str, body: ArchiveClassBody):
        return _run(lambda: session.archive_class(class_id, body.archived))

    @app.put('/api/classes/{class_id}/students')
    def update_students(class_id: str, body: UpdateStudentsBody):
        return _run(lambda: session.update_students(class_id, body.students))

    @app.post('/api/classes/{class_id}/preview-roster')
    def preview_roster(class_id: str, body: PreviewRosterBody):
        return _run(lambda: session.preview_class_roster(class_id, body.path))

    @app.post('/api/classes/{class_id}/import-roster')
    def import_roster(class_id: str, body: ImportRosterBody):
        return _run(lambda: session.import_class_roster(
            class_id, body.path, body.sheet_name, allow_conflicts=body.allow_conflicts,
        ))

    @app.get('/api/settings/models')
    def get_model_settings():
        return session.get_model_settings()

    @app.put('/api/settings/models')
    def save_model_settings(payload: dict[str, Any]):
        return _run(lambda: session.save_model_settings(payload))

    @app.delete('/api/settings/models')
    def clear_model_settings():
        return _run(lambda: session.clear_model_settings())

    @app.put('/api/settings/models/analyze')
    def select_analyze_model(payload: dict[str, Any]):
        return _run(lambda: session.select_analyze_model(payload))

    @app.post('/api/settings/models/preview')
    def preview_model_settings(payload: dict[str, Any]):
        return _run(lambda: session.preview_model_settings(payload))

    @app.post('/api/settings/models/probe')
    def probe_model_settings(payload: dict[str, Any]):
        return _run(lambda: session.probe_model(payload))

    @app.post('/api/settings/models/discover')
    def discover_model_settings(payload: dict[str, Any]):
        return _run(lambda: session.discover_models(payload))

    @app.post('/api/settings/device-sheet')
    def device_sheet(body: DeviceSheetBody, scan_id: str | None = None):
        return _scan_run(scan_id,lambda: rp.device_sheet(session,body.action,body.paper,body.printer,body.path,body.measured,body.shifts,body.scan_mode))

    @app.get('/api/subjects')
    def get_subjects():
        return session.get_subject_settings()

    @app.post('/api/subjects/import')
    def import_subject(body: dict[str, str]):
        return _run(lambda: session.import_subject_pack(body.get('path', '')))

    @app.post('/api/subjects/select')
    def select_subject(body: dict[str, str]):
        return _run(lambda: session.select_subject(body.get('title', '')))

    @app.get('/api/settings/equipment')
    def get_equipment_settings():
        return session.get_equipment_settings()

    @app.put('/api/settings/equipment')
    def save_equipment_settings(body: EquipmentBody):
        return _run(lambda: session.save_equipment_settings(body.items, body.paper, body.devices))

    @app.get('/api/settings/marks')
    def get_mark_settings():
        return session.get_mark_settings()

    @app.put('/api/settings/marks')
    def save_mark_settings(payload: dict[str, Any]):
        return _run(lambda: session.save_mark_settings(payload))

    @app.post('/api/settings/marks/preview')
    def mark_preview(payload: dict[str, Any]):
        from core.marks import preview_geometry
        return {'geometry': preview_geometry(payload)}

    @app.get('/api/tasks/{task_id}')
    def get_task(task_id: str):
        snap = tasks.get(task_id)
        if snap is None:
            raise HTTPException(status_code=404, detail='找不到任务')
        return snap

    @app.post('/api/tasks/{task_id}/cancel')
    def cancel_task(task_id: str):
        snap = tasks.cancel(task_id)
        if snap is None:
            raise HTTPException(status_code=404, detail='找不到任务')
        return snap

    @app.get('/api/tasks/{task_id}/events')
    def task_events(task_id: str):
        return StreamingResponse(tasks.iter_events(task_id), media_type='text/event-stream')

    _media_headers = {'Cache-Control': 'no-store, no-cache, must-revalidate', 'Pragma': 'no-cache', 'Expires': '0'}

    @app.get('/api/media/{kind}/{index}')
    def media_page(kind: str, index: int, thumbnail: bool = False):
        if kind in ('pending_front', 'pending_back'):
            raw, media_type = _run(lambda: wf.read_extra_media(session, kind, index))
            if thumbnail:
                raw, media_type = _run(lambda: wf.scan_thumbnail(raw))
        else:
            raw, media_type = _run(lambda: session.page_image(kind, index))
        return Response(content=raw, media_type=media_type, headers=_media_headers)

    @app.get('/api/media/submission/{sub_index}/{page_index}')
    def media_submission_page(sub_index: int, page_index: int, thumbnail: bool = False):
        raw, media_type = _run(lambda: wf.read_extra_media(session, 'submission', sub_index, page_index))
        if thumbnail:
            raw, media_type = _run(lambda: wf.scan_thumbnail(raw))
        return Response(content=raw, media_type=media_type, headers=_media_headers)

    @app.get('/api/media/review/{run_index}/{side}')
    def media_review_page(run_index: int, side: int):
        raw, media_type = _run(lambda: rp.review_page_image(session, run_index, side))
        return Response(content=raw, media_type=media_type, headers=_media_headers)

    # ── Step 1: Setup & Analyze ──

    @app.get('/api/scan/status')
    def scan_status(scan_id: str | None = None):
        with session._lock:
            event=getattr(session,'scan_stop',None)
            active=event is not None and scan_id==getattr(event,'scan_id',None)
            stopping=active and event.is_set()
            message='已请求停止，请等滚轮停止。正在等待驱动响应…' if stopping else getattr(session,'scan_message','')
            return {'active':active,'stopping':stopping,'message':message if active else ''}

    @app.post('/api/scan/stop')
    def stop_scan(scan_id: str | None = None):
        with session._lock:
            event=getattr(session,'scan_stop',None)
            active=event is not None and scan_id==getattr(event,'scan_id',None)
            if active:event.set()
            return {'active':active}

    @app.post('/api/setup/template')
    def template_save(body: dict):
        return _run(lambda:wf.save_template(session,body.get('path')))

    @app.get('/api/setup/state')
    def setup_state():
        return wf.get_setup_state(session)

    @app.post('/api/setup/import')
    def setup_import(body: SetupImportBody, scan_id: str | None = None):
        return _scan_run(scan_id,lambda: wf.import_setup_files(
            session,
            kind=body.kind,
            paths=body.paths,
            teacher_reference=body.teacher_reference, append=body.append,
            student_answer_source=body.student_answer_source,
            physical=body.physical,
            teacher_demo=body.teacher_demo,answer_key=body.answer_key,card_paper=body.card_paper,
            hanvon_batch_driver=body.hanvon_batch_driver,
            scan=body.scan,duplex=body.duplex,scan_mode=body.scan_mode,
        ))

    @app.post('/api/mobile/start')
    def mobile_start():
        return _run(lambda: session.start_mobile_receiver())

    @app.get('/api/mobile/status')
    def mobile_status(key: str):
        return session.mobile_receiver_status(key)

    @app.post('/api/mobile/collect')
    def mobile_collect(body: dict[str,str]):
        return {'paths': session.stop_mobile_receiver(body.get('id',''), collect=True)}

    @app.post('/api/mobile/stop')
    def mobile_stop(body: dict[str,str]):
        session.stop_mobile_receiver(body.get('id',''))
        return {'ok': True}

    @app.post('/api/setup/import-stack')
    def setup_import_stack(body: StackImportBody, scan_id: str | None = None):
        return _scan_run(scan_id,lambda: wf.import_stack(
            session, source=body.source, paths=body.paths, scan_mode=body.scan_mode,
            duplex=body.duplex, answer_source=body.answer_source, name=body.name, class_id=body.class_id,
            import_id=body.import_id, hanvon_batch_driver=body.hanvon_batch_driver,
            auto_card_side=body.auto_card_side,
        ))

    @app.get('/api/setup/import-stack/{import_id}')
    def pdf_import_status(import_id: str):
        return wf.pdf_import_status(session, import_id)

    @app.post('/api/setup/import-stack/{import_id}/cancel')
    def cancel_pdf_import(import_id: str):
        return wf.pdf_import_status(session, import_id, cancel=True)

    @app.delete('/api/setup/pages/{kind}/{index}')
    def setup_delete_page(kind: str, index: int):
        return _run(lambda: wf.delete_setup_page(session, kind, index))

    @app.post('/api/setup/pages/{kind}/{index}/rotate')
    def setup_rotate_page(kind: str, index: int):
        return _run(lambda: wf.rotate_setup_page(session, kind, index))

    @app.put('/api/setup/options')
    def setup_options(body: SetupOptionsBody):
        return _run(lambda: wf.update_setup_options(
            session,
            teacher_answers=body.teacher_answers, student_answer_source=body.student_answer_source,
            instructions=body.instructions,
            paper=body.paper,card_mode=body.card_mode,pasted=body.pasted,
        ))

    @app.post('/api/setup/analyze')
    def setup_analyze(body: AnalyzeBody):
        return _run(lambda: wf.start_analyze_task(
            session, tasks,
            card_retry=body.card_retry, layout_token=body.layout_token,
            instructions=body.instructions,
            teacher_answers=body.teacher_answers, student_answer_source=body.student_answer_source,
        ))

    # ── Step 2: Questions & Layout ──

    @app.get('/api/questions')
    def questions_list():
        return wf.get_questions_state(session)

    @app.post('/api/questions')
    def questions_add(payload: dict[str, Any]):
        return _run(lambda: wf.add_question(session, payload))

    @app.get('/api/paper-score')
    def paper_score_settings():
        from server.paper_scoring import state
        return _run(lambda: state(session))

    @app.put('/api/paper-score')
    def update_paper_score(payload: dict[str, Any]):
        from server.paper_scoring import save
        return _run(lambda: save(session, payload))

    @app.put('/api/paper-score/position')
    def move_paper_score(payload: dict[str, Any]):
        from server.paper_scoring import move
        return _run(lambda: move(session, payload))

    @app.put('/api/questions/{question_id}')
    def questions_update(question_id: str, payload: dict[str, Any]):
        return _run(lambda: wf.update_question(session, question_id, payload))

    @app.delete('/api/questions/{question_id}')
    def questions_delete(question_id: str):
        return _run(lambda: wf.delete_question(session, question_id))

    @app.post('/api/questions/bulk-confirm')
    def questions_bulk_confirm(body: BulkConfirmBody):
        return _run(lambda: wf.bulk_confirm_questions(session, override_ids=body.override_ids))

    @app.post('/api/questions/batch-edit')
    def questions_batch_edit(payload: dict[str, Any]):
        return _run(lambda: wf.edit_question_batch(session, payload))

    @app.post('/api/questions/confirm-card-numbers')
    def questions_confirm_card_numbers(payload: dict[str, Any]):
        return _run(lambda: wf.confirm_card_numbers(session, payload.get('layout_token')))

    @app.post('/api/questions/redetect-card')
    def questions_redetect_card(payload: dict[str, Any]):
        return _run(lambda: wf.redetect_card(session, payload.get('layout_token')))

    @app.post('/api/setup/demo-reread/preview')
    def preview_demo_reread():
        from server import demo_reread
        return _run(lambda: demo_reread.preview(session))

    @app.post('/api/setup/demo-reread')
    def start_demo_reread(payload: dict[str, Any]):
        from server import demo_reread
        return _run(lambda: demo_reread.start(session, tasks, payload))

    @app.post('/api/setup/demo-reread/apply')
    def apply_demo_reread(payload: dict[str, Any]):
        from server import demo_reread
        return _run(lambda: demo_reread.apply_selected(session, payload))

    @app.post('/api/questions/ai-layout/preview')
    def preview_card_layout(payload: dict[str, Any]):
        from server import card_ai
        return _run(lambda: card_ai.preview(session, payload.get('layout_token'), redo=payload.get('redo', False)))

    @app.post('/api/questions/ai-layout')
    def propose_card_layout(payload: dict[str, Any]):
        from server import card_ai
        return _run(lambda: card_ai.start(session, tasks, payload))

    @app.post('/api/questions/ai-layout/apply')
    def apply_card_layout(payload: dict[str, Any]):
        from server import card_ai
        return _run(lambda: card_ai.apply_selected(session, payload))

    @app.post('/api/questions/approve-layout')
    def questions_approve_layout():
        return _run(lambda: wf.approve_question_layout(session))

    # ── Step 3: Batches, Pairing & Grading ──

    @app.get('/api/batches')
    def batches_state():
        return wf.get_batches_state(session)

    @app.post('/api/batches/pending/import')
    def batches_pending_import(body: PendingImportBody, scan_id: str | None = None):
        return _scan_run(scan_id,lambda: wf.import_pending_pages(
            session, side=body.side, paths=body.paths, is_photos=body.is_photos,scan=body.scan,scan_mode=body.scan_mode,
            hanvon_batch_driver=body.hanvon_batch_driver,
            name=body.name, class_id=body.class_id, booklet_pages=body.booklet_pages,
        ))

    @app.put('/api/batches/pending/options')
    def batches_pending_options(body: PendingOptionsBody):
        return _run(lambda: wf.update_pending_options(
            session, name=body.name, class_id=body.class_id, reverse=body.reverse,
        ))

    @app.post('/api/batches/pending/edit')
    def batches_pending_edit(body: PendingEditBody):
        return _run(lambda: wf.edit_pending_item(
            session, side=body.side, row=body.row, action=body.action, target_row=body.target_row,
        ))

    @app.delete('/api/batches/pending')
    def batches_pending_clear():
        return _run(lambda: wf.clear_pending_scan(session))

    @app.post('/api/batches/pending/commit')
    def batches_pending_commit(body: CommitBatchBody):
        return _run(lambda: wf.commit_pending_batch(session, name=body.name, class_id=body.class_id))

    @app.post('/api/batches/{batch_id}/class')
    def batches_set_class(batch_id: str, body: BatchClassBody):
        return _run(lambda: wf.set_batch_classroom(session, batch_id, body.class_id))

    @app.post('/api/batches/{batch_id}/submissions/{sub_index}/rescan')
    def preview_rescan(batch_id: str, sub_index: int, body: RescanBody, scan_id: str | None = None):
        from server import rescan
        return _scan_run(scan_id,lambda: rescan.preview(session, batch_id, sub_index, body.sheet_id,
                                           body.side, body.paths, body.scan_mode))

    @app.post('/api/batches/{batch_id}/submissions/{sub_index}/rescan/confirm')
    def confirm_rescan(batch_id: str, sub_index: int, body: ConfirmRescanBody):
        from server import rescan
        return _run(lambda: rescan.confirm(session, batch_id, sub_index, body.token))

    @app.post('/api/batches/{batch_id}/submissions/{sub_index}/exclude')
    def batches_exclude(batch_id: str, sub_index: int, body: ExcludeSubmissionBody):
        return _run(lambda: wf.toggle_submission_excluded(session, batch_id, sub_index, body.excluded))

    @app.post('/api/batches/{batch_id}/pairing')
    def batches_pairing(batch_id: str, body: BatchPairingBody):
        return _run(lambda: wf.save_batch_pairing(
            session, batch_id,
            assignments=body.assignments,
            absent_student_ids=body.absent_student_ids,
        ))

    @app.patch('/api/batches/{batch_id}/pairing')
    def change_pairing(batch_id: str, body: PairingChangesBody):
        return _run(lambda: wf.save_batch_pairing(
            session, batch_id, partial=True,
            assignments=body.assignments,
            absent_student_ids=body.absent_student_ids,
        ))

    @app.post('/api/batches/{batch_id}/ai-headers/preview')
    def ai_header_preview(batch_id: str, payload: dict[str, Any]):
        from server import roster_ai
        return _run(lambda: roster_ai.preview(session, batch_id, payload))

    @app.post('/api/batches/{batch_id}/ai-headers/start')
    def ai_header_start(batch_id: str, payload: dict[str, Any]):
        from server import roster_ai
        return _run(lambda: roster_ai.start(session, tasks, batch_id, payload))

    @app.post('/api/batches/{batch_id}/ai-headers/compare')
    def ai_header_compare(batch_id: str, payload: dict[str, Any]):
        from server import roster_ai
        return _run(lambda: roster_ai.compare(session, batch_id, payload))

    @app.post('/api/batches/{batch_id}/ai-headers/apply')
    def ai_header_apply(batch_id: str, payload: dict[str, Any]):
        from server import roster_ai
        return _run(lambda: roster_ai.apply(session, batch_id, payload))

    @app.post('/api/batches/{batch_id}/ai-headers/discard')
    def ai_header_discard(batch_id: str, payload: dict[str, Any]):
        from server import roster_ai
        return _run(lambda: roster_ai.discard(session, batch_id, payload))

    @app.post('/api/batches/{batch_id}/auto-pair')
    def batches_auto_pair(batch_id: str, body: AutoPairBody):
        return _run(lambda: wf.start_auto_pair_task(
            session, tasks, batch_id,
            online=body.online,
            refresh_unlocked=body.refresh_unlocked,
        ))

    @app.post('/api/batches/scan-grade')
    def scan_and_grade(body: ScanGradeBody):
        from server.scan_grade import start
        return _run(lambda: start(session,tasks,mode=body.mode,name=body.name,
                                  class_id=body.class_id,confirmed=body.confirmed,math_audit=body.math_audit))

    @app.post('/api/batches/{batch_id}/grade')
    def batches_grade(batch_id: str, body: GradeBatchBody):
        return _run(lambda: wf.start_grade_task(
            session, tasks, batch_id,
            mode=body.mode,
            submission_index=body.submission_index,
            full=body.full,
            preserve_teacher=body.preserve_teacher,
            math_audit=body.math_audit,
            question_id=body.question_id,
        ))

    # ── Step 4: Review & Fast Issue Queue ──

    @app.get('/api/review/ai/models')
    def review_models():
        from server import student_ai_review
        return _run(lambda: student_ai_review.models(session))

    @app.post('/api/review/ai/preview')
    def review_preview(payload: dict[str, Any]):
        from server import student_ai_review
        return _run(lambda: student_ai_review.preview(session, payload))

    @app.post('/api/review/ai')
    def review_start(payload: dict[str, Any]):
        from server import student_ai_review
        return _run(lambda: student_ai_review.start(session, tasks, payload))

    @app.post('/api/review/ai/apply')
    def review_apply(payload: dict[str, Any]):
        from server import student_ai_review
        return _run(lambda: student_ai_review.apply(session, payload))

    @app.get('/api/review/state')
    def review_state():
        return rp.get_review_state(session)

    @app.get('/api/review/runs/{run_index}')
    def review_run_detail(run_index: int):
        return _run(lambda: rp.get_review_run(session, run_index))

    @app.put('/api/review/runs/{run_index}/items/{question_id}')
    def review_update_item(run_index: int, question_id: str, payload: dict[str, Any]):
        return _run(lambda: rp.update_review_item(session, run_index, question_id, payload))

    @app.post('/api/review/runs/{run_index}/items/{question_id}/restore')
    def review_restore_item(run_index: int, question_id: str, payload: dict[str, Any]):
        return _run(lambda: rp.restore_review_item(session, run_index, question_id, payload))

    @app.post('/api/review/batch-offset')
    def review_batch_offset(body: BatchOffsetBody):
        return _run(lambda: rp.adjust_batch_offset(session, body.batch_id, body.side, body.dx, body.dy))

    # ── Step 5: Print, Export, Calibration & Reports ──

    @app.get('/api/print/state')
    def print_state(batch_id: str | None = Query(default=None)):
        return rp.get_print_state(session, batch_id)

    @app.post('/api/print/export-digital')
    def print_export_digital(body: ExportDigitalBody):
        return _run(lambda: rp.run_export_digital(
            session, batch_id=body.batch_id, path=body.path,
            annotated=body.annotated, numbers=body.numbers, open_after=body.open_after,
        ))

    @app.post('/api/print/export-digital/start')
    def start_export_digital(body: ExportDigitalBody):
        return _run(lambda: rp.run_export_digital(
            session, tasks=tasks, batch_id=body.batch_id, path=body.path,
            annotated=body.annotated, numbers=body.numbers, open_after=body.open_after,
        ))

    @app.post('/api/print/proof')
    def first_sheet_proof(body: FacePdfBody):
        return _run(lambda: rp.first_sheet_proof(session, body.batch_id, body.side, body.numbers, body.reverse))

    @app.post('/api/print/face-pdf')
    def print_face_pdf(body: FacePdfBody):
        return _run(lambda: rp.run_face_pdf(
            session, batch_id=body.batch_id, side=body.side, action=body.action, numbers=body.numbers,
            folder=body.folder, mode=body.mode, reverse=body.reverse, compensate=body.compensate,
        ))

    @app.post('/api/print/duplex-pdf')
    def print_duplex_pdf(body: DuplexPdfBody):
        return _run(lambda: rp.run_duplex_pdf(
            session, batch_id=body.batch_id, action=body.action, numbers=body.numbers,
            folder=body.folder, mode=body.mode, reverse=body.reverse,
        ))

    @app.post('/api/print/jobs/{job_id}/confirm')
    def print_confirm_job(job_id: str):
        return _run(lambda: rp.confirm_print_job(session, job_id))

    @app.post('/api/print/paper-setup')
    def paper_setup(body: PaperSetupBody):
        return _run(lambda: rp.paper_setup(session, body.action, body.side, body.path, body.batch_id,
                                            crop_mm=body.crop_mm, numbers=body.numbers, fixed_origin=body.fixed_origin))

    @app.post('/api/print/calibration/probe')
    def print_calibration_probe(body: CalibrationProbeBody):
        return _run(lambda: rp.generate_calibration_probe(session, direct_print=body.direct_print))

    @app.put('/api/print/calibration')
    def print_save_calibration(body: SaveCalibrationBody):
        return _run(lambda: rp.save_calibration(session, side=body.side, shifts=body.shifts))

    @app.post('/api/print/report')
    def print_stat_report(body: StatReportBody):
        return _run(lambda: rp.run_stat_report(
            session, batch_id=body.batch_id, batch_ids=body.batch_ids, action=body.action, path=body.path,
            answers=body.answers, rates=body.rates, summary=body.summary, choices=body.choices, attendance=body.attendance,
            blank_path=body.blank_path, preview_id=body.preview_id,
        ))

    @app.post('/api/print/scorecard')
    def print_scorecard(body: ScorecardBody):
        return _run(lambda: rp.run_scorecard(
            session, title=body.title, batch_id=body.batch_id, action=body.action, path=body.path,
        ))

    @app.post('/api/print/export-stats-csv')
    def print_stats_csv(body: StatsCsvBody):
        return _run(lambda: rp.export_stats_csv(session, batch_id=body.batch_id, batch_ids=body.batch_ids, path=body.path))

    # ── Learning & Archive ──

    @app.post('/api/learning/source/prepare')
    def prepare_learning_source(body: PrepareSourceBody):
        return _run(lambda: learn.prepare_source(session, body.batch_id, body.paths, body.token))

    @app.get('/api/learning/source/page')
    def learning_source_page(token: str, page: int):
        return _run(lambda: learn.source_page(session, token, page))

    @app.post('/api/learning/source/suggest')
    def suggest_learning_source(body: SuggestSourceBody):
        return _run(lambda: learn.suggest_source(session, body.token, body.consent, body.prompts))

    @app.post('/api/learning/source/confirm')
    def confirm_learning_source(body: ConfirmSourceBody):
        return _run(lambda: learn.confirm_source(session, body.token, body.rows, body.confirmed))

    @app.post('/api/learning/archive')
    def learning_archive(body: ArchiveLearningBody):
        return _run(lambda: rp.archive_batch_to_learning(
            session, batch_id=body.batch_id, name=body.name, day=body.day, source_token=body.source_token,
        ))

    @app.get('/api/learning/classes/{class_id}')
    def learning_class_summary(class_id: str, student_id: str | None = Query(default=None)):
        return _run(lambda: rp.get_class_learning(session, class_id, student_id))

    @app.post('/api/learning/practice/generate')
    def create_learning_practice(body: GeneratePracticeBody):
        return _run(lambda: learn.generate_practice(session, **body.model_dump()))

    @app.post('/api/learning/practice/export')
    def export_learning_practice(body: ExportPracticeBody):
        return _run(lambda: learn.export_practice(session, **body.model_dump()))

    @app.post('/api/learning/export-csv')
    def learning_export_csv(body: ExportLearningCsvBody):
        return _run(lambda: rp.export_learning_csv(
            session, class_id=body.class_id, student_id=body.student_id, path=body.path, scope=body.scope,
        ))

    @app.post('/api/learning/corrections')
    def learning_corrections(body: ExportCorrectionsBody):
        return _run(lambda: rp.export_corrections(
            session, class_id=body.class_id, student_id=body.student_id,
            keys=body.keys, paper=body.paper, path=body.path,
        ))

    if static_dir is not None:
        dist_path = Path(static_dir)
        if (dist_path / 'index.html').is_file():
            app.mount('/', StaticFiles(directory=str(dist_path), html=True), name='web-ui')

    # Authentication runs before routing. Only log literal registered paths at that point.
    known_paths = {route.path for route in app.routes}
    return app
