"""Stateful local workspace session delegating all persistence and logic to core/."""
import base64
import copy
from contextlib import contextmanager
from pathlib import Path
import sys
import tempfile
from threading import RLock
import uuid
import unicodedata

from core.app_state import (
    STEPS,
    compute_step_states,
    history as recent_history,
    new_assignment_path,
    project_name,
    remember_project,
    working_class_index,
)
from core.classrooms import (
    ClassRegister,
    plan_batch_class_import,
    read_roster,
    roster_rows_with_summary,
    ordered_roster_students,
    summarize_roster_rows,
    reconcile_students,
    register_path,
    roster_number_conflicts,
    roster_rows,
    write_roster_template,
)
from core.cloud_ocr import OCR_MODELS, OCR_URL
from core.discovery import detect as detect_local_devices
from core.dual_review import SCOPES
from core.engine import PROVIDERS
from core.equipment import OPTIONS as EQUIPMENT_OPTIONS, PAPERS, paper_mm, preferences as equipment_preferences
from core.grading_modes import (
    FLASH_URL,
    MODE_HELP,
    MODE_LABELS,
    OFFICIAL,
    RELAY,
    RELAY_URL,
    connections as mode_connections,
)
from core.image_store import image_bytes
from core.local_preferences import LocalPreferences, MODEL_FIELDS
from core.marks import STYLES as CHECK_STYLES, mark_options
from core.model_registry import (
    CATALOG_BY_ID,
    PROVIDER_CATALOG,
    ROUTING_PRESETS,
    STAGE_SPECS,
    analyze_choices,
    build_hub_answer_config,
    default_hub_config,
    discover_vendor_models,
    is_loopback_url,
    normalize_hub_config,
    probe_vendor_connection,
    summarize_hub_routes,
    validate_vendor_url_syntax,
)
from core.platform_utils import is_macos, is_windows
from core.project_store import (
    clear_draft,
    clear_merged_review_edits,
    clear_review_edits_if_matches,
    has_content,
    load_project,
    new_project,
    project_id,
    review_file_signature,
    review_sidecar_signature,
    write_project,
)
from core.version import APP_DISPLAY_NAME, APP_VERSION


class ProjectConflictError(RuntimeError):
    """Raised when disk state or an active background task conflicts with a mutation."""

    def __init__(self, message: str, *, code: str = 'project_conflict'):
        super().__init__(message)
        self.code = code


def _conflict_code_for_message(msg: str) -> str:
    if '.review.json' in msg or '待合并的批注' in msg:
        return 'review_sidecar_conflict'
    return 'project_file_conflict'


def default_model_fields():
    default_provider = next(iter(PROVIDERS))
    default_url, default_model = PROVIDERS[default_provider]
    review_preset = 'Doubao Seed 2.0 mini'
    rev_url, rev_model = PROVIDERS[review_preset]
    return {
        'provider': default_provider,
        'url': default_url,
        'model': default_model,
        'key': '',
        'qwen_stream': True,
        'rev_provider': review_preset,
        'rev_url': rev_url,
        'rev_model': rev_model,
        'rev_key': '',
        'rev_output': '自动',
        'rev_stream': True,
        'dual_enabled': False,
        'dual_scope': SCOPES['issues'],
        'ocr_enabled': False,
        'ocr_model': OCR_MODELS[0],
        'ocr_url': OCR_URL,
        'ocr_key': '',
        'mode_connection': OFFICIAL,
        'mode_flash_key': '',
        'mode_relay_key': '',
        'mode_relay_url': RELAY_URL,
        'legacy_grade': False,
        'call_limit': '自动',
        'token_limit': '5000000',
        'timeout_seconds': '600',
        'max_output_tokens': '自动',
        'parallel_limit': '自动',
    }


class WorkspaceSession:
    def __init__(self, data_dir: str | Path | None = None):
        self._lock = RLock()
        base = Path(data_dir).resolve() if data_dir else register_path().parent
        base.mkdir(parents=True, exist_ok=True)
        self.data_dir = base
        # Isolated workspaces must not discover assignments from the live teacher profile.
        self._include_deliveries = data_dir is None or base == register_path().parent.resolve()
        self.class_register = ClassRegister(base / 'classrooms.sqlite3')
        self.local_preferences = LocalPreferences(base / 'local_preferences.json')
        self.recent_path = base / 'recent_projects.json'
        self.autosave_path = base / 'autosave.gradedesk.json'
        self.workspace_folder = base / '作业'
        self.project = self._new_with_subject()
        self.path: Path | None = None
        self.dirty = False
        self.project_generation = 0
        self._learning_source = None
        self._practice_draft = None
        self._review_file_baseline = None
        self._review_sidecar_baseline = None
        self._active_project_tasks: set[str] = set()
        self._model_error: str | None = None
        self.model_profile = self._load_model_profile()
        self.equipment = equipment_preferences(self.local_preferences)
        self.project.setdefault('settings', {})['paper'] = self.equipment['paper'][:]
        self.mark_options = self.local_preferences.marks()

    def _load_model_profile(self):
        defaults = default_model_fields()
        profile = {'fields': defaults, 'providers': {}, 'reviewers': {}, 'hub': default_hub_config()}
        try:
            loaded = self.local_preferences.load_models()
            self._model_error = None
        except (ValueError, OSError) as exc:
            self._model_error = str(exc)
            return profile
        if not isinstance(loaded, dict):
            return profile
        fields = loaded.get('fields')
        if isinstance(fields, dict):
            for key in MODEL_FIELDS:
                if key not in fields:
                    continue
                val = fields[key]
                if key == 'call_limit' and val == '500' and 'parallel_limit' not in fields:
                    val = '自动'
                if key == 'mode_connection' and val == '百炼官方 · 单 Key':
                    val = OFFICIAL
                if type(val) is type(defaults[key]):
                    if key in ('provider', 'rev_provider') and val not in PROVIDERS:
                        continue
                    profile['fields'][key] = val
        for section, expected_len in (('providers', 3), ('reviewers', 5)):
            raw = loaded.get(section)
            if isinstance(raw, dict):
                profile[section] = {
                    name: list(values)
                    for name, values in raw.items()
                    if name in PROVIDERS and isinstance(values, (list, tuple)) and len(values) == expected_len
                }
        raw_hub = loaded.get('hub')
        hub = normalize_hub_config(raw_hub if isinstance(raw_hub, dict) else None, profile['fields'])
        if not isinstance(raw_hub, dict):
            has_legacy_flash = bool(str(profile['fields'].get('mode_flash_key', '')).strip())
            is_simple_official = (
                not profile['fields'].get('legacy_grade')
                and profile['fields'].get('mode_connection') == OFFICIAL
                and has_legacy_flash
            )
            hub['enabled'] = is_simple_official
        profile['hub'] = hub
        return profile

    def _legacy_route_summary(self, fields: dict, hub: dict) -> dict:
        base_summary = summarize_hub_routes(hub)
        configured = self._legacy_model_is_configured(fields)
        if fields.get('legacy_grade'):
            m = str(fields.get('model') or '').strip()
            p_url = str(fields.get('url') or '').strip()
            rev_m = str(fields.get('rev_model') or '').strip() if fields.get('dual_enabled') else ''
            rev_url = str(fields.get('rev_url') or '').strip() if fields.get('dual_enabled') else ''
            fast_lbl = f'{m} → {rev_m}' if rev_m else m
            urls = [u for u in (p_url, rev_url) if u]
            return {
                **base_summary,
                'configured': configured,
                'ready_vendors': ['custom'] if configured else [],
                'active_vendor': hub.get('active_vendor', 'custom'),
                'active_vendor_name': str(fields.get('provider') or '自定义'),
                'preset': 'custom_stages' if rev_m else 'single_direct',
                'analyze_label': m,
                'fast_label': fast_lbl,
                'precise_label': fast_lbl,
                'heterogeneous': bool(rev_m and rev_m != m),
                'local_only': bool(urls) and all(is_loopback_url(u) for u in urls),
                'warnings': [],
            }
        official = fields.get('mode_connection') == OFFICIAL
        has_flash = bool(str(fields.get('mode_flash_key', '')).strip())
        has_relay = bool(str(fields.get('mode_relay_key', '')).strip())
        # 旧版只保存中转站时也允许教师选用，仍须主动切换到模型中心才改变实际分工。
        ready = [vid for vid in base_summary['ready_vendors']
                 if (vid == 'dashscope' and has_flash) or (vid == 'custom' and has_relay)]
        return {
            **base_summary,
            'configured': configured,
            'ready_vendors': ready,
            'active_vendor': 'dashscope',
            'active_vendor_name': '百炼 Qwen',
            'preset': 'smart_tier' if official else 'custom_stages',
            'analyze_label': '百炼 Qwen · qwen3.7-plus',
            'fast_label': '百炼 Qwen · qwen3.8-flash → qwen3.7-plus' if official else '百炼 Qwen · qwen3.8-flash → 自定义中转 · gpt-6-luna',
            'precise_label': '百炼 Qwen · qwen3.8-flash → qwen3.7-plus → qwen3.8-max' if official else '百炼 Qwen · qwen3.8-flash → 自定义中转 · gpt-6-luna → gpt-6.1-terra',
            'heterogeneous': not official,
            'local_only': False,
            'warnings': [],
        }

    @staticmethod
    def _settings_summary(hub):
        summary = summarize_hub_routes(hub)
        # 目录的默认视觉型号不一定安装在本机，不能把它当成用户填写的纯文本型号。
        active = hub['active_vendor']
        if hub['preset'] != 'custom_stages' and not summary['vendor_vision'][active]:
            summary['configured'] = False
            summary['warnings'].insert(0, '主力模型缺失或不支持读图，请选择能读图的模型。纯文本模型可单独用于语义判分。')
        return summary

    def route_summary(self):
        try:
            hub = self.model_profile.get('hub') or default_hub_config()
            if hub.get('enabled'):
                return {
                    **self._settings_summary(hub),
                    'analyze_choices': analyze_choices(hub),
                    'analyze_override': copy.deepcopy(hub.get('analyze_override')),
                }
            return self._legacy_route_summary(self.model_profile['fields'], hub)
        except Exception as exc:
            return {
                'configured': False,
                'ready_vendors': [],
                'effective_secondary': '',
                'active_vendor': 'dashscope',
                'active_vendor_name': '模型待修复',
                'preset': 'smart_tier',
                'analyze_label': '',
                'fast_label': '',
                'precise_label': '',
                'heterogeneous': False,
                'local_only': False,
                'disable_review': False,
                'inherited_defaults': {'analyze': '', 'primary': '', 'review': '', 'judge': ''},
                'resolved_stages': {'analyze': None, 'primary': None, 'review': None, 'judge': None},
                'warnings': [f'模型配置读取异常，请在模型中心重新保存：{exc}'],
            }

    def _legacy_model_is_configured(self, fields_override: dict | None = None):
        fields = fields_override if isinstance(fields_override, dict) else self.model_profile['fields']
        try:
            timeout = max(30, int(fields.get('timeout_seconds') or 600))
        except (TypeError, ValueError):
            timeout = 600
        if fields.get('legacy_grade'):
            try:
                validate_vendor_url_syntax(fields.get('url', ''), '主批改模型')
                if fields.get('dual_enabled'):
                    validate_vendor_url_syntax(fields.get('rev_url', ''), '复核模型')
            except ValueError:
                return False
            if not (str(fields.get('url', '')).strip() and str(fields.get('model', '')).strip() and str(fields.get('key', '')).strip()):
                return False
            if fields.get('dual_enabled'):
                return bool(str(fields.get('rev_url', '')).strip() and str(fields.get('rev_model', '')).strip() and str(fields.get('rev_key', '')).strip())
            return True
        base = {'timeout_seconds': timeout, 'parallel_limit': 0}
        official = fields.get('mode_connection') == OFFICIAL
        try:
            mode_connections(
                base,
                str(fields.get('mode_flash_key', '')),
                str(fields.get('mode_relay_url', RELAY_URL)),
                str(fields.get('mode_relay_key', '')),
                'fast',
                official=official,
            )
            return True
        except (ValueError, TypeError):
            return False

    def model_is_configured(self):
        try:
            hub = self.model_profile.get('hub') or {}
            if hub.get('enabled'):
                return bool(self._settings_summary(hub)['configured'])
            return self._legacy_model_is_configured()
        except Exception:
            return False

    def _scan_capabilities(self, profile):
        from core.hanvon_stack import HANVON_PROFILE
        from core.hanvon_webscan import DRIVER_UI, PROFILE
        if sys.platform == 'win32' and profile in (HANVON_PROFILE, PROFILE, DRIVER_UI):
            return {'flatbed': False, 'feeder': True, 'feeder_duplex': True}
        if sys.platform == 'win32' and profile.startswith(('wia:', 'twain:')):
            # 检测到只有平板时不提供自动送批。普通扫描仍可按驱动实际能力选择。
            flat_only = any(item['name']==profile and item.get('note','').startswith('平板')
                            for item in getattr(self,'_detected_scanners',()))
            exe = Path(self.local_preferences.devices.get('scanner_exe') or '')
            ready = (not flat_only and exe.is_absolute() and exe.name.lower()=='naps2.console.exe'
                     and exe.is_file())
            return {'flatbed': True, 'feeder': True, 'feeder_duplex': True, 'scan_grade': ready}
        # Discovery notes describe a preferred source, not a complete list of capabilities.
        return {'flatbed': True, 'feeder': True, 'feeder_duplex': True}

    def system_info(self):
        profile = str(self.local_preferences.devices.get('scanner_profile', '') or '')
        return {
            'platform': 'macos' if is_macos() else 'windows' if is_windows() else 'linux',
            'scan_capabilities': self._scan_capabilities(profile),
            'app_name': APP_DISPLAY_NAME,
            'version': APP_VERSION,
            'steps': list(STEPS),
            'papers': PAPERS,
            'equipment_options': [{'key': k, 'label': label} for k, label in EQUIPMENT_OPTIONS],
            'providers': {name: {'url': vals[0], 'model': vals[1]} for name, vals in PROVIDERS.items()},
            'provider_catalog': copy.deepcopy(list(PROVIDER_CATALOG)),
            'routing_presets': copy.deepcopy(list(ROUTING_PRESETS)),
            'stage_specs': copy.deepcopy(list(STAGE_SPECS)),
            'mode_connections': [OFFICIAL, RELAY],
            'mode_labels': MODE_LABELS,
            'mode_help': MODE_HELP,
            'flash_url': FLASH_URL,
            'relay_url': RELAY_URL,
            'ocr_models': list(OCR_MODELS),
            'check_styles': list(CHECK_STYLES),
            'data_dir': str(self.data_dir),
            'workspace_folder': str(self.workspace_folder),
        }

    def state_summary(self):
        with self._lock:
            step_info = compute_step_states(self.project)
            classes = self.class_register.list(include_archived=False)
            preferred = self.local_preferences.working_class_id()
            working_idx = working_class_index(classes, preferred)
            working_class_id = classes[working_idx - 1]['id'] if working_idx > 0 else ''
            questions = self.project.get('questions', [])
            submissions = [s for s in self.project.get('submissions', []) if not s.get('excluded')]
            settings = self.project.setdefault('settings', {})
            paper = settings.get('paper') or self.equipment['paper']
            return {
                'project': {
                    'id': project_id(self.project),
                    'name': project_name(self.path) if self.path else '未命名项目',
                    'path': str(self.path) if self.path else None,
                    'dirty': self.dirty,
                    'has_content': has_content(self.project),
                    'revision': self.project.get('revision', 0),
                    'paper': paper,
                    'counts': {
                        'blank_pages': len(self.project.get('blank', [])),
                        'context_pages': len(self.project.get('context', [])),
                        'questions': len(questions),
                        'confirmed_questions': sum(1 for q in questions if q.get('confirmed')),
                        'submissions': len(submissions),
                        'batches': len(self.project.get('batches', [])),
                        'runs': len(self.project.get('runs', [])),
                    },
                },
                'steps': {
                    'names': list(STEPS),
                    'states': list(step_info['states']),
                    'pending_review': step_info['pending_review'],
                },
                'working_class_id': working_class_id,
                'model_configured': self.model_is_configured(),
                'model_error': self._model_error,
                'route_summary': self.route_summary(),
                'equipment': self.equipment,
                'devices': self.local_preferences.devices,
                'marks': self.mark_options,
            }

    def register_project_task(self, task_id: str):
        with self._lock:
            self._active_project_tasks.add(task_id)

    def unregister_project_task(self, task_id: str):
        with self._lock:
            self._active_project_tasks.discard(task_id)

    def _ensure_no_active_project_task(self, action: str, *, exclude: str | None = None):
        if any(t != exclude for t in self._active_project_tasks):
            raise ProjectConflictError(
                f'当前有后台任务正在执行，请先停止或等待完成后再{action}。',
                code='task_busy',
            )

    def same_project_target(self, target_project, target_gen: int, target_pid: str | None) -> bool:
        return (
            self.project is target_project
            and self.project_generation == target_gen
            and self.project.get('project_id') == target_pid
        )

    @contextmanager
    def project_operation(self, *, allocate_id=True):
        """Guard a multi-step operation so project switches cannot race with writes."""
        token = f'op-{uuid.uuid4().hex[:12]}'
        with self._lock:
            # 纯预览或尚未保存的题框重建只比对现有标识，保存成功时再分配 ID。
            pid = project_id(self.project) if allocate_id else self.project.get('project_id')
            target = (self.project, self.project_generation, pid, token)
            self._active_project_tasks.add(token)
        try:
            yield target
        finally:
            with self._lock:
                self._active_project_tasks.discard(token)

    def _allocate_workspace_path(self) -> Path:
        self.workspace_folder.mkdir(parents=True, exist_ok=True)
        project_id(self.project)
        candidate = new_assignment_path(self.workspace_folder, self.project)
        if candidate.exists():
            stem = candidate.name[:-len('.gradedesk.json')] if candidate.name.endswith('.gradedesk.json') else candidate.stem
            candidate = candidate.with_name(f'{stem}_{uuid.uuid4().hex[:6]}.gradedesk.json')
        return candidate

    def checkpoint(self):
        """Persist current project safely with baseline conflict checks and unique path allocation."""
        with self._lock:
            if not has_content(self.project) and self.path is None:
                self.dirty = True
                return None
            if self.path is None:
                target = self._allocate_workspace_path()
                same_path = False
            else:
                target = self.path
                same_path = True
            target.parent.mkdir(parents=True, exist_ok=True)
            expected = self._review_file_baseline if same_path else None
            expected_sidecar = self._review_sidecar_baseline if same_path else None
            project_id(self.project)
            try:
                saved_base = write_project(target, self.project, expected_base=expected, expected_sidecar=expected_sidecar)
            except OSError as exc:
                msg = str(exc)
                if any(k in msg for k in ('正在更新', '已变化', '基线不同', '其他程序')):
                    self.dirty = True
                    raise ProjectConflictError(msg, code=_conflict_code_for_message(msg)) from exc
                raise
            resolved = target.resolve()
            clear_review_edits_if_matches(resolved, expected_sidecar)
            self.path = resolved
            self._review_file_baseline = saved_base
            self._review_sidecar_baseline = None
            self.dirty = False
            clear_draft(self.autosave_path, self.project)
            try:
                remember_project(self.recent_path, self.path)
            except (OSError, ValueError, OverflowError):
                pass
            return self.path

    def _persist_before_switch(self):
        if has_content(self.project) and (self.path is None or self.dirty):
            self.checkpoint()

    def recent_projects(self):
        with self._lock:
            return recent_history(self.recent_path, include_deliveries=self._include_deliveries)

    def draft_info(self):
        with self._lock:
            if not self.autosave_path.exists():
                return {'exists': False, 'path': str(self.autosave_path)}
            try:
                data = load_project(self.autosave_path)
                return {
                    'exists': has_content(data),
                    'path': str(self.autosave_path),
                    'project_id': data.get('project_id', ''),
                    'questions': len(data.get('questions', [])),
                    'submissions': len(data.get('submissions', [])),
                }
            except (OSError, ValueError):
                return {'exists': False, 'path': str(self.autosave_path)}

    def new_assignment(self, *, discard_unsaved: bool = False):
        with self._lock:
            self._ensure_no_active_project_task('新建作业')
            if not discard_unsaved:
                self._persist_before_switch()
            self.project = self._new_with_subject()
            self.project['settings'] = {
                'paper': self.equipment['paper'][:],
                'printer_offset': [0, 0],
                'batch_offsets': {},
            }
            self.path = None
            self._review_file_baseline = None
            self._review_sidecar_baseline = None
            self.dirty = False
            self.project_generation += 1
            self._learning_source = None
            self._practice_draft = None
            return self.state_summary()

    def _load_project_consistent(self, target: Path):
        """Load project + sidecar and verify neither changed during the read."""
        last_msg = '打开项目期间磁盘上的项目文件正在更新，请重试打开以读取最新版本。'
        last_code = 'project_file_conflict'
        for _attempt in range(3):
            stage = 'main'
            try:
                notices: list[str] = []
                base_before = review_file_signature(target)
                stage = 'sidecar'
                sidecar_before = review_sidecar_signature(target)
                stage = 'load'
                data = load_project(target, review_notice=notices.append)
                stage = 'main'
                base_after = review_file_signature(target, data)
                stage = 'sidecar'
                sidecar_after = review_sidecar_signature(target)
            except OSError as exc:
                msg = str(exc)
                if any(k in msg for k in ('正在更新', '已变化', '基线不同', '其他程序', '.review.json', '待合并的批注')):
                    last_msg = msg
                    last_code = (
                        'review_sidecar_conflict'
                        if stage == 'sidecar'
                        else _conflict_code_for_message(msg)
                    )
                    continue
                raise
            same_main = (
                base_before.get('size') == base_after.get('size')
                and base_before.get('sha256') == base_after.get('sha256')
            )
            same_sidecar = (
                (sidecar_before is None and sidecar_after is None)
                or (
                    sidecar_before is not None
                    and sidecar_after is not None
                    and sidecar_before.get('size') == sidecar_after.get('size')
                    and sidecar_before.get('sha256') == sidecar_after.get('sha256')
                )
            )
            if same_main and same_sidecar:
                return data, base_after, sidecar_after, notices
            if same_main and not same_sidecar:
                last_code = 'review_sidecar_conflict'
                last_msg = '打开项目期间检测到待合并的批注记录（.review.json）正在持续更新，请稍后重试。'
            else:
                last_code = 'project_file_conflict'
                last_msg = '打开项目期间磁盘上的项目文件正在持续更新，请重试打开以读取最新版本。'
        raise ProjectConflictError(last_msg, code=last_code)

    def open_project(self, file_path: str, *, discard_unsaved: bool = False):
        target = Path(file_path).expanduser().resolve()
        if not target.is_file():
            raise FileNotFoundError(f'找不到项目文件：{target}')
        data, base_sig, sidecar_sig, notices = self._load_project_consistent(target)
        with self._lock:
            self._ensure_no_active_project_task('打开其他项目')
            reopening_same = bool(self.path and self.path.resolve() == target)
            if not discard_unsaved:
                if not reopening_same:
                    self._persist_before_switch()
                if reopening_same and self.dirty:
                    # Reload freshly after preserving unsaved changes only if saved; otherwise let caller resolve conflict.
                    self.checkpoint()
                    data, base_sig, sidecar_sig, notices = self._load_project_consistent(target)
            is_autosave = target == self.autosave_path.resolve()
            merged_sidecar = (not is_autosave) and (sidecar_sig is not None) and (not notices)
            has_sidecar = (not is_autosave) and (sidecar_sig is not None)
            self.project = data
            if self.project.pop('card_template',False):
                is_autosave=True
                self.project.pop('project_id',None)
            self.path = None if is_autosave else target
            self._review_file_baseline = None if is_autosave else base_sig
            self._review_sidecar_baseline = sidecar_sig if merged_sidecar else None
            self.dirty = bool(has_sidecar)
            self.project_generation += 1
            self._learning_source = None
            self._practice_draft = None
            if self.path is not None:
                try:
                    remember_project(self.recent_path, self.path)
                except (OSError, ValueError, OverflowError):
                    pass
            summary = self.state_summary()
            summary['notices'] = notices
            return summary

    def save_project(self, file_path: str | None = None):
        with self._lock:
            old_path = self.path
            old_base = self._review_file_baseline
            old_sidecar = self._review_sidecar_baseline
            if file_path:
                target = Path(file_path).expanduser()
                if not target.name.lower().endswith('.json'):
                    target = target.with_name(target.name + '.gradedesk.json')
            elif self.path is not None:
                target = self.path
            else:
                target = self._allocate_workspace_path()
            resolved = target.resolve()
            if resolved == self.autosave_path.resolve():
                raise ValueError('请选择其他文件名，此位置专用于恢复旧版草稿。')
            same_path = bool(old_path and old_path.resolve() == resolved)
            expected_sidecar = old_sidecar if same_path else None
            target.parent.mkdir(parents=True, exist_ok=True)
            project_id(self.project)
            try:
                saved_base = write_project(
                    resolved, self.project,
                    expected_base=old_base if same_path else None,
                    expected_sidecar=expected_sidecar,
                )
            except OSError as exc:
                msg = str(exc)
                if any(k in msg for k in ('正在更新', '已变化', '基线不同', '其他程序')):
                    self.dirty = True
                    raise ProjectConflictError(msg, code=_conflict_code_for_message(msg)) from exc
                raise
            clear_review_edits_if_matches(resolved, expected_sidecar)
            if old_path and not same_path:
                clear_merged_review_edits(old_path, self.project, old_base)
            self.path = resolved
            self._review_file_baseline = saved_base
            self._review_sidecar_baseline = None
            self.dirty = False
            clear_draft(self.autosave_path, self.project)
            try:
                remember_project(self.recent_path, self.path)
            except (OSError, ValueError, OverflowError):
                pass
            return self.state_summary()

    def set_working_class(self, class_id: str):
        with self._lock:
            self.local_preferences.set_working_class_id(class_id or '')
            return self.state_summary()

    def list_classes(self, include_archived: bool = False):
        with self._lock:
            rows = self.class_register.list(include_archived=include_archived)
            for row in rows:
                row['students'] = ordered_roster_students(row.get('students', []))
            return rows

    def create_class(self, name: str):
        with self._lock:
            cid = self.class_register.save_name(name)
            return {'id': cid, 'classes': self.list_classes(include_archived=True)}

    def rename_class(self, class_id: str, name: str):
        with self._lock:
            self.class_register.save_name(name, class_id=class_id)
            return {'id': class_id, 'classes': self.list_classes(include_archived=True)}

    def archive_class(self, class_id: str, archived: bool):
        with self._lock:
            self.class_register.archive(class_id, archived)
            if archived and self.local_preferences.working_class_id() == class_id:
                self.local_preferences.set_working_class_id('')
            return {'id': class_id, 'classes': self.list_classes(include_archived=True)}

    def update_students(self, class_id: str, students: list[dict]):
        with self._lock:
            rows = self.class_register.list(include_archived=False)
            classroom = next((c for c in rows if c['id'] == class_id), None)
            if classroom is None:
                raise ValueError('找不到可编辑的班级（或该班级已归档）。')
            normalized = []
            for item in students:
                name = str(item.get('name', '')).strip()
                number = str(item.get('number', '')).strip()
                if not name:
                    continue
                sid = str(item.get('id') or '').strip() or uuid.uuid4().hex
                normalized.append({'id': sid, 'number': number, 'name': name})
            normalized, _ = summarize_roster_rows(normalized)
            seen_numbers = set()
            for item in normalized:
                number = item['number']
                if number:
                    key = unicodedata.normalize('NFKC', number).casefold()
                    if key in seen_numbers:
                        raise ValueError(f'学号重复：{number}')
                    seen_numbers.add(key)
            self.class_register.replace_students(classroom, normalized)
            return {'id': class_id, 'students': ordered_roster_students(normalized)}

    def preview_class_roster(self, class_id: str, file_path: str):
        target = Path(file_path).expanduser()
        if not target.is_file():
            raise FileNotFoundError(f'找不到名单文件：{target}')
        sheets = read_roster(target)
        if not sheets:
            raise ValueError('文件中没有可读取的工作表。')
        with self._lock:
            rows = self.class_register.list(include_archived=False)
            classroom = next((c for c in rows if c['id'] == class_id), None)
            if classroom is None:
                raise ValueError('找不到可导入名单的班级（或该班级已归档）。')
            previous = classroom.get('students', [])
            summaries = []
            for name, raw_rows in sheets.items():
                try:
                    parsed_details = roster_rows_with_summary(raw_rows)
                    parsed = parsed_details['students']
                    conflicts = roster_number_conflicts(previous, parsed)
                    summaries.append({
                        'name': name,
                        'count': len(parsed),
                        'samples': [s['name'] for s in parsed[:3]],
                        'source_columns': parsed_details['source_columns'],
                        'duplicates_removed': parsed_details['duplicates_removed'],
                        'conflicts': conflicts,
                        'error': None,
                    })
                except ValueError as exc:
                    summaries.append({
                        'name': name,
                        'count': 0,
                        'samples': [],
                        'source_columns': [],
                        'duplicates_removed': 0,
                        'conflicts': [],
                        'error': str(exc),
                    })
            return {'class_id': class_id, 'class_name': classroom['name'], 'sheets': summaries}

    def import_class_roster(self, class_id: str, file_path: str, sheet_name: str | None = None, *, allow_conflicts: bool = False):
        target = Path(file_path).expanduser()
        if not target.is_file():
            raise FileNotFoundError(f'找不到名单文件：{target}')
        sheets = read_roster(target)
        if not sheets:
            raise ValueError('文件中没有可读取的工作表。')
        sheet_names = list(sheets)
        if sheet_name:
            if sheet_name not in sheets:
                raise ValueError(f'找不到工作表「{sheet_name}」，可选工作表：{", ".join(sheet_names)}。')
            chosen_sheet = sheet_name
        elif len(sheet_names) == 1:
            chosen_sheet = sheet_names[0]
        else:
            raise ValueError(f'该文件包含多个工作表（{", ".join(sheet_names)}），请先选择与本班对应的工作表后再导入。')
        details = roster_rows_with_summary(sheets[chosen_sheet])
        incoming = details['students']
        with self._lock:
            rows = self.class_register.list(include_archived=False)
            classroom = next((c for c in rows if c['id'] == class_id), None)
            if classroom is None:
                raise ValueError('找不到可导入名单的班级（或该班级已归档）。')
            previous = classroom.get('students', [])
            conflicts = roster_number_conflicts(previous, incoming)
            if conflicts and not allow_conflicts:
                sample = '、'.join(
                    f"{c['number']}号（原：{c['previous_name']} → 新：{c['incoming_name']}）"
                    for c in conflicts[:4]
                )
                extra = f' 等共 {len(conflicts)} 处' if len(conflicts) > 4 else ''
                raise ValueError(
                    f'工作表「{chosen_sheet}」与「{classroom["name"]}」现有学号存在冲突：{sample}{extra}。'
                    '已阻止导入以防止成绩归档错配，请核对工作表与班级是否对应。'
                )
            merged = reconcile_students(previous, incoming)
            self.class_register.replace_students(classroom, merged)
            return {
                'id': class_id,
                'sheet': chosen_sheet,
                'sheets': sheet_names,
                'count': len(merged),
                'duplicates_removed': details['duplicates_removed'],
                'source_columns': details['source_columns'],
                'conflicts': conflicts,
                'students': ordered_roster_students(merged),
            }

    def export_roster_template(self, file_path: str):
        if not str(file_path or '').strip():
            raise ValueError('请选择保存路径。')
        saved = write_roster_template(file_path)
        return {'ok': True, 'path': str(saved)}

    def _read_batch_excel(self, file_path: str):
        target = Path(file_path).expanduser()
        if not target.is_file():
            raise FileNotFoundError(f'找不到名单文件：{target}')
        suffix = target.suffix.lower()
        if suffix == '.xls':
            raise ValueError('暂不支持旧版 .xls 格式，请先在 Excel 或 WPS 中另存为 .xlsx 后重新导入。')
        if suffix != '.xlsx':
            raise ValueError(
                '批量导入班级仅支持 Excel 工作簿（.xlsx），每个工作表对应一个班级。'
                '单班 CSV 请选中班级后使用「导入 Excel / CSV」。'
            )
        sheets = read_roster(target)
        if not sheets:
            raise ValueError('Excel 文件中没有可读取的可见工作表。')
        return target, sheets

    @staticmethod
    def _roster_snapshot(plan, existing):
        import hashlib,json
        # Bind the preview to the actual parsed rows and destination rosters.
        ids={s.get('existing_class_id') for s in plan}
        prior=[c for c in existing if c.get('id') in ids]
        # Keep the existing preview ID format. The private transaction guard
        # duplicates information already bound by prior and must stay on the plan.
        public_plan = [{k: v for k, v in item.items() if k != '_roster_digest'} for item in plan]
        raw=json.dumps([public_plan,prior],sort_keys=True,ensure_ascii=False)
        return hashlib.sha256(raw.encode()).hexdigest()

    def preview_batch_class_import(self, file_path: str):
        target, sheets = self._read_batch_excel(file_path)
        with self._lock:
            existing = self.class_register.list(include_archived=True)
            plan = plan_batch_class_import(sheets, existing)
            items = [
                {
                    'sheet_name': item['sheet_name'],
                    'class_name': item['class_name'],
                    'status': item['status'],
                    'action': item['action'],
                    'existing_class_id': item['existing_class_id'],
                    'existing_class_name': item['existing_class_name'],
                    'existing_student_count': item['existing_student_count'],
                    'count': item['count'],
                    'samples': item['samples'],
                    'source_columns': item['source_columns'],
                    'duplicates_removed': item['duplicates_removed'],
                    'conflicts': item['conflicts'],
                    'reason': item['reason'],
                }
                for item in plan
            ]
            return {
                'path': str(target),
                'sheets': items,
                'preview_id': self._roster_snapshot(plan,existing),
                'summary': {
                    'total_sheets': len(items),
                    'ready_count': sum(1 for item in items if item['status'] == 'ready'),
                    'create_count': sum(1 for item in items if item['action'] == 'create'),
                    'update_count': sum(1 for item in items if item['action'] == 'update'),
                    'skipped_count': sum(1 for item in items if item['status'] == 'skipped'),
                    'error_count': sum(1 for item in items if item['status'] == 'error'),
                    'conflict_sheets': sum(1 for item in items if item['status'] == 'ready' and item['conflicts']),
                    'total_students': sum(item['count'] for item in items if item['status'] == 'ready'),
                },
            }

    def batch_import_classes(
        self,
        file_path: str,
        sheet_names: list[str] | None = None,
        *,
        allow_conflicts: bool = False,
        preview_id: str | None = None,
    ):
        _target, sheets = self._read_batch_excel(file_path)
        with self._lock:
            existing = self.class_register.list(include_archived=True)
            plan = plan_batch_class_import(sheets, existing)
            if preview_id is not None and preview_id!=self._roster_snapshot(plan,existing):
                raise ValueError('名单文件或目标班级在预览后发生变化，请重新预览。整批未导入。')
            plan_by_name = {item['sheet_name']: item for item in plan}
            if sheet_names is not None:
                requested = list(dict.fromkeys(sheet_names))
                if not requested:
                    raise ValueError('请至少选择一个要导入的班级工作表。')
                selected = []
                for name in requested:
                    item = plan_by_name.get(name)
                    if item is None:
                        raise ValueError(f'找不到工作表「{name}」，可选工作表：{", ".join(plan_by_name)}。')
                    if item['status'] != 'ready':
                        raise ValueError(f'工作表「{name}」无法导入：{item["reason"]}')
                    selected.append(item)
            else:
                errors = [item for item in plan if item['status'] == 'error']
                if errors:
                    detail = '；'.join(f'「{item["sheet_name"]}」：{item["reason"]}' for item in errors[:3])
                    extra = f' 等共 {len(errors)} 个工作表' if len(errors) > 3 else ''
                    raise ValueError(f'存在无法导入的工作表：{detail}{extra}。请修正后重试，或在预览中取消勾选异常工作表。')
                selected = [item for item in plan if item['status'] == 'ready']
            if not selected:
                raise ValueError('文件中没有可导入的班级工作表。请确认工作表包含「姓名」列及学生名单。')
            if preview_id is None and any(item['action'] == 'update' for item in selected):
                raise ValueError('更新现有班级前，请重新预览并确认名单。整批未导入。')
            imported = self.class_register.batch_import_classes(selected, allow_conflicts=allow_conflicts)
            return {
                'imported': imported,
                'created_count': sum(1 for item in imported if item['action'] == 'created'),
                'updated_count': sum(1 for item in imported if item['action'] == 'updated'),
                'total_students': sum(item['count'] for item in imported),
                'duplicates_removed': sum(item['duplicates_removed'] for item in imported),
                'classes': self.list_classes(include_archived=True),
            }

    def get_model_settings(self):
        with self._lock:
            summary = self.route_summary()
            cleanup_warn = self.local_preferences.pending_cleanup_warning()
            if cleanup_warn:
                warnings = list(summary.get('warnings') or [])
                if cleanup_warn not in warnings:
                    warnings.append(cleanup_warn)
                summary = {**summary, 'warnings': warnings}
            return {
                'fields': dict(self.model_profile['fields']),
                'providers': dict(self.model_profile['providers']),
                'reviewers': dict(self.model_profile['reviewers']),
                'hub': copy.deepcopy(self.model_profile.get('hub') or default_hub_config()),
                'route_summary': summary,
                'configured': self.model_is_configured(),
                'error': self._model_error or cleanup_warn,
            }

    def select_analyze_model(self, payload: dict):
        with self._lock:
            self._ensure_no_active_project_task('切换拆题模型')
            hub = self.model_profile['hub']
            if not hub.get('enabled'):
                raise ValueError('请先在模型设置中启用模型中心。')
            if set(payload) == {'reset'} and payload['reset'] is True:
                choice = None
            elif set(payload) == {'vendor', 'model'} and any(
                (c['vendor'], c['model']) == (payload['vendor'], payload['model']) for c in analyze_choices(hub)
            ):
                choice = dict(payload)
            else:
                raise ValueError('该拆题模型不可用，请刷新后重选或检查模型设置。')
            if choice == hub.get('analyze_override'):
                return self.state_summary()
            profile = copy.deepcopy(self.model_profile)
            if choice:
                profile['hub']['analyze_override'] = choice
                build_hub_answer_config(profile['hub'], {})
            else:
                profile['hub'].pop('analyze_override', None)
            self.local_preferences.save_models(profile)
            self.model_profile = profile
            return self.state_summary()

    def clear_model_settings(self):
        with self._lock:
            res = self.local_preferences.clear_models()
            self.model_profile = {
                'fields': default_model_fields(),
                'providers': {},
                'reviewers': {},
                'hub': default_hub_config(),
            }
            self._model_error = res.get('warning')
            out = self.get_model_settings()
            out['clear_status'] = res
            return out

    def _settings_hub(self, payload, incoming):
        if payload.get('hub') is not None:
            return payload['hub']
        # 只改用量、超时等限制的请求不能让现有模型中心退回旧版百炼连接。
        # 旧客户端明确修改传统连接时仍按原约定处理。
        current = self.model_profile['fields']
        limits = {'token_limit', 'call_limit', 'timeout_seconds', 'max_output_tokens', 'parallel_limit'}
        if isinstance(incoming, dict) and all(
                k in limits or k not in current or v == current[k] for k, v in incoming.items()):
            return self.model_profile.get('hub')
        return None

    def preview_model_settings(self, payload: dict):
        with self._lock:
            defaults = default_model_fields()
            fields = dict(self.model_profile['fields'])
            incoming = payload.get('fields') if isinstance(payload.get('fields'), dict) else payload
            if isinstance(incoming, dict):
                for key in MODEL_FIELDS:
                    if key in incoming and type(incoming[key]) is type(defaults[key]):
                        fields[key] = incoming[key]
            raw_hub = self._settings_hub(payload, incoming)
            if isinstance(raw_hub, dict):
                enable_hub = bool(raw_hub.get('enabled', True))
                hub = normalize_hub_config({**raw_hub, 'enabled': enable_hub}, fields)
                if enable_hub:
                    return self._settings_summary(hub)
                return self._legacy_route_summary(fields, hub)
            hub = normalize_hub_config(self.model_profile.get('hub'), fields)
            return self._legacy_route_summary(fields, hub)

    def save_model_settings(self, payload: dict):
        with self._lock:
            defaults = default_model_fields()
            fields = dict(self.model_profile['fields'])
            incoming = payload.get('fields') if isinstance(payload.get('fields'), dict) else payload
            for key in MODEL_FIELDS:
                if key in incoming and type(incoming[key]) is type(defaults[key]):
                    fields[key] = incoming[key]

            # Validate budget/timeout syntax before persisting
            tok_raw = str(fields.get('token_limit') or '').strip()
            if tok_raw:
                try:
                    if int(tok_raw) < 1:
                        raise ValueError
                except ValueError:
                    raise ValueError('Token 预算上限必须为正整数。') from None

            providers = dict(self.model_profile['providers'])
            if isinstance(payload.get('providers'), dict):
                providers.update(payload['providers'])
            providers[fields['provider']] = [fields['url'], fields['model'], fields['key']]
            reviewers = dict(self.model_profile['reviewers'])
            if isinstance(payload.get('reviewers'), dict):
                reviewers.update(payload['reviewers'])
            reviewers[fields['rev_provider']] = [
                fields['rev_url'],
                fields['rev_model'],
                fields['rev_key'],
                fields['rev_output'],
                fields['rev_stream'],
            ]
            raw_hub = self._settings_hub(payload, incoming)
            if isinstance(raw_hub, dict):
                enable_hub = bool(raw_hub.get('enabled', True))
                if enable_hub:
                    # Validate all non-empty vendor URLs BEFORE persisting to Keychain (P1-8)
                    raw_vendors = raw_hub.get('vendors') if isinstance(raw_hub.get('vendors'), dict) else {}
                    for vid, vcfg in raw_vendors.items():
                        if vid in CATALOG_BY_ID and isinstance(vcfg, dict):
                            validate_vendor_url_syntax(vcfg.get('url'), CATALOG_BY_ID[vid]['name'])
                    hub = normalize_hub_config({**raw_hub, 'enabled': True}, fields)
                    for vid, vcfg in hub['vendors'].items():
                        validate_vendor_url_syntax(vcfg.get('url'), CATALOG_BY_ID[vid]['name'])
                    summary = self._settings_summary(hub)
                    if hub['preset'] != 'custom_stages' and not summary['vendor_vision'][hub['active_vendor']]:
                        raise ValueError(summary['warnings'][0])
                    ds_key = str(hub['vendors'].get('dashscope', {}).get('key') or '')
                    fields['mode_flash_key'] = ds_key
                    fields['legacy_grade'] = False
                else:
                    # Preserve legacy RELAY / legacy_grade routing intact when only runtime limits were edited (P1-6)
                    hub = normalize_hub_config(None, fields)
                    hub['enabled'] = False
            else:
                if fields.get('legacy_grade'):
                    validate_vendor_url_syntax(fields.get('url'), '主批改模型')
                    if fields.get('dual_enabled'):
                        validate_vendor_url_syntax(fields.get('rev_url'), '复核模型')
                hub = normalize_hub_config(None, fields)
                hub['enabled'] = False
            profile = {'fields': fields, 'providers': providers, 'reviewers': reviewers, 'hub': hub}
            self.local_preferences.save_models(profile)
            self.model_profile = profile
            self._model_error = None
            return self.get_model_settings()

    @staticmethod
    def _probe_key(payload, saved, url):
        if payload.get('key') is not None:
            return str(payload['key'])
        # 省略密钥时只允许复用配置内的原地址。编辑中的新连接须显式提供密钥。
        if url.rstrip('/') != str(saved.get('url') or '').strip().rstrip('/'):
            return ''
        return str(saved.get('key') or '')

    def probe_model(self, payload: dict):
        vid = str(payload.get('vendor_id') or 'custom').strip()
        with self._lock:
            saved_vcfg = ((self.model_profile.get('hub') or {}).get('vendors') or {}).get(vid, {})
        spec = CATALOG_BY_ID.get(vid, {})
        url = str(payload.get('url') or saved_vcfg.get('url') or spec.get('default_url') or '').strip()
        key = self._probe_key(payload, saved_vcfg, url)
        model = str(payload.get('model') or saved_vcfg.get('model') or '').strip()
        protocol = str(payload.get('protocol') or saved_vcfg.get('protocol') or spec.get('protocol') or 'openai')
        vision = payload.get('vision') if isinstance(payload.get('vision'), (bool, str)) else saved_vcfg.get('vision')
        return probe_vendor_connection(
            vendor_id=vid, url=url, key=key, model=model, protocol=protocol, vision=vision,
        )

    def discover_models(self, payload: dict):
        vid = str(payload.get('vendor_id') or 'custom').strip()
        with self._lock:
            saved_vcfg = ((self.model_profile.get('hub') or {}).get('vendors') or {}).get(vid, {})
        spec = CATALOG_BY_ID.get(vid, {})
        url = str(payload.get('url') or saved_vcfg.get('url') or spec.get('default_url') or '').strip()
        key = self._probe_key(payload, saved_vcfg, url)
        protocol = str(payload.get('protocol') or saved_vcfg.get('protocol') or spec.get('protocol') or 'openai')
        current_model = str(payload.get('model') or saved_vcfg.get('model') or '').strip()
        return discover_vendor_models(
            vendor_id=vid, url=url, key=key, protocol=protocol, current_model=current_model,
        )

    def start_mobile_receiver(self):
        from core.mobile import Receiver
        from core.platform_utils import lan_ipv4
        import threading, io, cv2
        from PIL import Image
        with self._lock:
            if getattr(self, '_mobile_receiver', None):
                raise ValueError('已有手机上传窗口，请先关闭。')
            folder = tempfile.TemporaryDirectory(prefix='gradedesk_upload_')
            receiver = None
            try:
                receiver = Receiver(lan_ipv4(), folder.name)
                matrix = cv2.QRCodeEncoder_create().encode(receiver.url)
                buf = io.BytesIO()
                Image.fromarray(matrix).resize((256, 256), Image.Resampling.NEAREST).save(buf, format='PNG')
                receiver.session_id = uuid.uuid4().hex
                receiver.temp_folder = folder
                receiver.listening = True
                threading.Thread(target=receiver.serve_forever, args=(.1,), daemon=True).start()
                self._mobile_receiver = receiver
            except Exception:
                if receiver:receiver.server_close()
                folder.cleanup()
                raise
            qr = 'data:image/png;base64,' + base64.b64encode(buf.getvalue()).decode()
            return {'id': receiver.session_id, 'qr': qr, 'count': 0}

    def mobile_receiver_status(self, key):
        with self._lock:
            receiver = getattr(self, '_mobile_receiver', None)
            if not receiver or key != receiver.session_id:
                return {'active': False, 'count': 0}
            return {'active': receiver.listening, 'count': len(receiver.files)}

    def stop_mobile_receiver(self, key=None, *, collect=False):
        with self._lock:
            receiver = getattr(self, '_mobile_receiver', None)
            if not receiver or (key is not None and key != receiver.session_id):
                return []
            if receiver.listening:
                receiver.shutdown()
                receiver.server_close()
                receiver.listening = False
            if collect:
                return [str(p) for p in receiver.files]
            self._mobile_receiver = None
            receiver.temp_folder.cleanup()
            return []

    def _subjects(self):
        from core.subjects import available_packs
        from core.local_preferences import _read_dict
        prefs = _read_dict(self.local_preferences.path)
        return prefs, available_packs(prefs)

    def _new_with_subject(self):
        prefs, packs = self._subjects()
        project = new_project()
        key = prefs.get('default_subject')
        project['subject_pack'] = dict(packs.get(key, next(iter(packs.values()))) if isinstance(key,str) else next(iter(packs.values())))
        return project

    def get_subject_settings(self):
        from core.subjects import LEGACY_PRESETS, title
        with self._lock:
            prefs, packs = self._subjects()
            default = prefs.get('default_subject')
            current = self.project.get('subject_pack')
            return {
                'packs': [dict(title=key, name=p['name'], version=p['version'], rule=p['rule'],
                               legacy=p in LEGACY_PRESETS) for key,p in packs.items()],
                'default': default if isinstance(default,str) and default in packs else next(iter(packs)),
                'current': title(current) if isinstance(current,dict) and current.get('version') and current.get('name') else None,
                'current_rule': current.get('rule','') if isinstance(current,dict) and isinstance(current.get('rule'),str) else '',
            }

    def import_subject_pack(self, path: str):
        from core.subjects import load, title
        with self._lock:
            pack = load(path)
            return self._set_subject(title(pack), pack)

    def select_subject(self, title_value: str):
        with self._lock:
            return self._set_subject(title_value)

    def _set_subject(self, key, imported=None):
        from core.project_store import write_json_atomic
        self._ensure_no_active_project_task('修改本次学科')
        if any(self.project.get(k) for k in ('questions','records','runs')):
            raise ValueError('已有题目或批改结果，不能再修改本次学科。')
        prefs, packs = self._subjects()
        if imported:
            if key in packs and packs[key] != imported:
                raise ValueError('同名同版本的规则内容不同，请先升级版本。')
            if key not in packs:
                custom = prefs.get('subject_packs')
                prefs['subject_packs'] = (custom if isinstance(custom,list) else []) + [imported]
                packs[key] = imported
        if key not in packs:
            raise ValueError('找不到该学科规则包。')
        previous = self.project.get('subject_pack')
        self.project['subject_pack'] = dict(packs[key])
        try:
            self.checkpoint()
        except Exception:
            if previous is None:self.project.pop('subject_pack', None)
            else:self.project['subject_pack'] = previous
            raise
        prefs['default_subject'] = key
        write_json_atomic(self.local_preferences.path, prefs)
        return self.get_subject_settings()

    def get_equipment_settings(self):
        with self._lock:
            return {
                'equipment': self.equipment,
                'devices': dict(self.local_preferences.devices),
            }

    def save_equipment_settings(self, items: list[str], paper, devices: dict | None = None):
        valid_keys = {k for k, _ in EQUIPMENT_OPTIONS}
        cleaned_items = [k for k in items if k in valid_keys]
        if isinstance(paper, (list, tuple)) and len(paper) == 2:
            size = paper_mm(f'{paper[0]}x{paper[1]}')
        else:
            size = paper_mm(str(paper))
        with self._lock:
            if sys.platform == 'win32' and isinstance(devices,dict) and devices.get('scanner_profile'):
                from core.hanvon_webscan import PROFILE, DRIVER_UI
                from core.hanvon_stack import DEFAULT_CONSOLE
                if devices['scanner_profile'] not in (PROFILE, DRIVER_UI):
                    console = devices.get('scanner_exe') or self.local_preferences.devices.get('scanner_exe') or DEFAULT_CONSOLE
                    if not Path(console).is_file():
                        raise ValueError('所选扫描仪需要 NAPS2，请选择 NAPS2.Console.exe，或改用文件导入。')
                    devices = {**devices, 'scanner_exe': console}
            self.local_preferences.save_equipment(cleaned_items, size)
            if isinstance(devices, dict) and devices:
                profile = str(devices.get('scanner_profile', ''))
                if sys.platform == 'darwin' and profile.startswith('mac-ic:') and not devices.get('scanner_exe'):
                    from core.mac_scanner import default_helper_path
                    helper = default_helper_path()
                    if helper:
                        devices = {**devices, 'scanner_exe': helper}
                if devices.get('printer_name') and not devices.get('print_exe'):
                    prefs=self.local_preferences
                    bridge=prefs.printer_bridge()
                    if bridge:
                        devices={**devices,'print_exe':bridge}
                    else:
                        prefs._update(pdf_printer=devices['printer_name'])
                        prefs.devices['printer_name']=devices['printer_name']
                self.local_preferences.save_devices(devices)
            self.equipment = {'items': cleaned_items, 'paper': size[:]}
            if not self.path and not self.project.get('blank') and not self.project.get('submissions'):
                self.project.setdefault('settings', {})['paper'] = size[:]
            return self.get_equipment_settings()

    def detect_devices(self):
        with self._lock:
            exe = self.local_preferences.devices.get('scanner_exe', '')
        if not exe and sys.platform == 'win32':
            from core.hanvon_stack import DEFAULT_CONSOLE
            exe = DEFAULT_CONSOLE
        scanners, printers = detect_local_devices(exe)
        detected = {
            'scanners': [{'name': n, 'note': note} for n, note in scanners],
            'printers': [{'name': n, 'note': note} for n, note in printers],
        }
        with self._lock:
            self._detected_scanners = detected['scanners']
        return detected

    def get_mark_settings(self):
        with self._lock:
            return dict(self.mark_options)

    def save_mark_settings(self, options: dict):
        with self._lock:
            cleaned = mark_options(options)
            self.local_preferences.save_marks(cleaned)
            self.mark_options = cleaned
            return dict(self.mark_options)

    def page_image(self, kind: str, index: int):
        with self._lock:
            if kind in ('blank', 'context'):
                pages = self.project.get(kind, [])
                if not (0 <= index < len(pages)):
                    raise FileNotFoundError('找不到对应页码的试题图片。')
                entry = pages[index]
            else:
                raise ValueError('不支持的图片类型。')
            raw = image_bytes(entry)
            if raw is None and isinstance(entry.get('image'), str):
                raw = base64.b64decode(entry['image'])
            if not raw:
                raise FileNotFoundError('图片数据为空。')
            media_type = 'image/png' if raw.startswith(b'\x89PNG') else 'image/jpeg'
            return raw, media_type
