import { invoke } from '@tauri-apps/api/core';
import { usesWebScan } from './hanvon.ts';
import { open as dialogOpen, save as dialogSave } from '@tauri-apps/plugin-dialog';
import type {
  BackendConfig,
  BatchImportClassesResponse,
  BatchImportPreviewResponse,
  AnalyzeModel,
  BatchesState,
  CardPaper,
  CardLayoutPreview,
  DemoPreview,
  ClassLearningSummary,
  CorrectionPaper,
  Classroom,
  DeviceDetection,
  DraftInfo,
  EquipmentConfig,
  LogsSnapshot,
  MarkOptions,
  MarkPreviewGeometry,
  ModelDiscoverResult,
  ModelFields,
  ModelHubConfig,
  ModelProbeResult,
  ModelSettings,
  NormBox,
  PrintState,
  QuestionsState,
  RecentProject,
  ReviewRunDetail,
  ReviewState,
  RosterPreviewResponse,
  RouteSummary,
  SetupState,
  Student,
  SubjectSettings,
  SystemInfo,
  TaskSnapshot,
  WorkspaceState,
} from './types';

const TOKEN_STORAGE_KEY = 'gradedesk_local_token';
let cachedConfig: BackendConfig | null = null;

export type ScanMode = 'flatbed' | 'feeder' | 'feeder_duplex';

const scanQuery = (id?: string) => id ? '?scan_id=' + encodeURIComponent(id) : '';

/** A named NAPS2 profile can keep its own source by omitting scan_mode. */
export function singleScanSources(platform: SystemInfo['platform'], profile?: string) {
  const sources: { label: string; mode?: ScanMode }[] = [];
  const hanvon = platform === 'windows' && (profile === '汉王 HW-3125（直连）' ||
    usesWebScan(platform, { scanner_profile: profile ?? '' }));
  if (platform === 'windows' && profile && !hanvon && !/^(twain|wia|mac-ic):/.test(profile)) {
    sources.push({ label: '按 NAPS2 配置' });
  }
  if (!hanvon) sources.push({ label: '稿台', mode: 'flatbed' });
  sources.push({ label: '输稿器', mode: 'feeder' });
  return sources;
}

export function isTauriRuntime(): boolean {
  return typeof window !== 'undefined' && '__TAURI_INTERNALS__' in window;
}

export function isStandaloneWebRuntime(): boolean {
  return !isTauriRuntime() && !(typeof window !== 'undefined' && Boolean((window as any).pywebview?.api));
}

export async function getBackendConfig(): Promise<BackendConfig> {
  if (cachedConfig) return cachedConfig;
  if (isTauriRuntime()) {
    cachedConfig = await invoke<BackendConfig>('get_backend_config');
    return cachedConfig;
  }
  if (typeof window !== 'undefined') {
    if (window.location.hash.startsWith('#local=')) {
      const token = window.location.hash.slice(7);
      try {
        window.sessionStorage.setItem(TOKEN_STORAGE_KEY, token);
      } catch {
        // ignore restricted storage contexts
      }
      try {
        window.history.replaceState(null, '', window.location.pathname + window.location.search);
      } catch {
        // ignore history restrictions
      }
      cachedConfig = { url: window.location.origin, token };
      return cachedConfig;
    }
    try {
      const saved = window.sessionStorage.getItem(TOKEN_STORAGE_KEY);
      if (saved) {
        cachedConfig = { url: window.location.origin, token: saved };
        return cachedConfig;
      }
    } catch {
      // ignore restricted storage contexts
    }
  }
  const url = import.meta.env.VITE_BACKEND_URL || 'http://127.0.0.1:8765';
  const token = import.meta.env.VITE_BACKEND_TOKEN || '';
  cachedConfig = { url, token };
  return cachedConfig;
}

export class ApiError extends Error {
  status: number;
  code?: string;
  constructor(message: string, status: number, code?: string) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
  }
}

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const { url, token } = await getBackendConfig();
  const headers: Record<string, string> = {
    ...(init?.body ? { 'Content-Type': 'application/json' } : {}),
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
  };
  const resp = await fetch(`${url}${path}`, {
    ...init,
    headers: { ...headers, ...(init?.headers as Record<string, string> | undefined) },
  });
  const text = await resp.text();
  const data = text ? JSON.parse(text) : {};
  if (!resp.ok) {
    throw new ApiError(
      typeof data?.detail === 'string' ? data.detail : `请求失败 (${resp.status})`,
      resp.status,
      typeof data?.code === 'string' ? data.code : undefined,
    );
  }
  return data as T;
}

export async function waitForBackend(timeoutMs = 8000): Promise<void> {
  const { url } = await getBackendConfig();
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const resp = await fetch(`${url}/api/health`);
      if (resp.ok) return;
    } catch {
      // retry until backend binds
    }
    await new Promise((r) => setTimeout(r, 150));
  }
  throw new Error('无法连接到本机 GradeDesk Python 引擎，请检查 .venv 环境。');
}

export function mediaUrl(
  config: BackendConfig,
  kind: 'blank' | 'context' | 'pending_front' | 'pending_back',
  index: number,
  cacheBust?: number | string,
  thumbnail = false,
): string {
  const params = new URLSearchParams();
  if (config.token) params.set('token', config.token);
  if (cacheBust !== undefined) params.set('v', String(cacheBust));
  if (thumbnail) params.set('thumbnail', 'true');
  const qs = params.toString();
  return `${config.url}/api/media/${kind}/${index}${qs ? `?${qs}` : ''}`;
}

export function submissionMediaUrl(
  config: BackendConfig,
  subIndex: number,
  pageIndex: number,
  cacheBust?: number | string,
): string {
  const params = new URLSearchParams();
  if (config.token) params.set('token', config.token);
  if (cacheBust !== undefined) params.set('v', String(cacheBust));
  const qs = params.toString();
  return `${config.url}/api/media/submission/${subIndex}/${pageIndex}${qs ? `?${qs}` : ''}`;
}

export function reviewMediaUrl(
  config: BackendConfig,
  runIndex: number,
  side: number,
  cacheBust?: number | string,
): string {
  const params = new URLSearchParams();
  if (config.token) params.set('token', config.token);
  if (cacheBust !== undefined) params.set('v', String(cacheBust));
  const qs = params.toString();
  return `${config.url}/api/media/review/${runIndex}/${side}${qs ? `?${qs}` : ''}`;
}

export async function subscribeTask<T = Record<string, unknown>>(
  taskId: string,
  onUpdate: (snap: TaskSnapshot<T>) => void,
): Promise<TaskSnapshot<T>> {
  const { url, token } = await getBackendConfig();
  const q = token ? `?token=${encodeURIComponent(token)}` : '';
  return new Promise((resolve, reject) => {
    const es = new EventSource(`${url}/api/tasks/${taskId}/events${q}`);
    let last: TaskSnapshot<T> | null = null;
    es.onmessage = (ev) => {
      try {
        const snap = JSON.parse(ev.data) as TaskSnapshot<T>;
        last = snap;
        onUpdate(snap);
        if (snap.status === 'done' || snap.status === 'error' || snap.status === 'cancelled') {
          es.close();
          resolve(snap);
        }
      } catch (err) {
        es.close();
        reject(err);
      }
    };
    es.onerror = async () => {
      es.close();
      es.onerror = null;
      if (last && (last.status === 'done' || last.status === 'error' || last.status === 'cancelled')) {
        resolve(last);
        return;
      }
      // 进度流断开后只查询原任务，等待终态，不能重复发起批改。
      try {
        let failures = 0;
        for (;;) {
          let snap: TaskSnapshot<T>;
          try {
            snap = await request<TaskSnapshot<T>>(`/api/tasks/${encodeURIComponent(taskId)}`);
            failures = 0;
          } catch (e) {
            if (e instanceof ApiError || ++failures >= 3) throw e;
            await new Promise((r) => setTimeout(r, 1000));
            continue;
          }
          onUpdate(snap);
          if (snap.status !== 'pending' && snap.status !== 'running') {
            resolve(snap);
            return;
          }
          await new Promise((r) => setTimeout(r, 500));
        }
      } catch (e) {
        reject(e);
      }
    };
  });
}

export const api = {
  systemInfo: () => request<SystemInfo>('/api/system/info'),
  detectDevices: () => request<DeviceDetection>('/api/system/devices/detect', { method: 'POST' }),
  openPath: (path: string) => request<{ ok: boolean }>('/api/system/open-path', { method: 'POST', body: JSON.stringify({ path }) }),
  openPrintSettings: () => request<{ ok: boolean }>('/api/system/open-print-settings', { method: 'POST' }),
  systemLogs: (lines = 200) => request<LogsSnapshot>(`/api/system/logs?lines=${lines}`),
  diagnosticReport: (lines = 160) => request<{ report: string }>(`/api/system/logs/report?lines=${lines}`),
  openLogDir: () => request<{ ok: boolean; log_dir: string }>('/api/system/logs/open', { method: 'POST' }),
  exportDiagnostics: (path: string, lines = 200) =>
    request<{ ok: boolean; path: string }>('/api/system/logs/export', {
      method: 'POST',
      body: JSON.stringify({ path, lines }),
    }),
  shutdown: () => request<{ ok: boolean }>('/api/system/shutdown', { method: 'POST' }),

  projectState: () => request<WorkspaceState>('/api/projects/state'),
  recentProjects: () => request<{ items: RecentProject[] }>('/api/projects/recent'),
  draftInfo: () => request<DraftInfo>('/api/projects/draft'),
  newProject: (discard_unsaved = false) =>
    request<WorkspaceState>('/api/projects/new', { method: 'POST', body: JSON.stringify({ discard_unsaved }) }),
  openProject: (path: string, discard_unsaved = false) =>
    request<WorkspaceState>('/api/projects/open', { method: 'POST', body: JSON.stringify({ path, discard_unsaved }) }),
  saveProject: (path?: string) => request<WorkspaceState>('/api/projects/save', { method: 'POST', body: JSON.stringify({ path: path ?? null }) }),
  setWorkingClass: (class_id: string) => request<WorkspaceState>('/api/projects/working-class', { method: 'POST', body: JSON.stringify({ class_id }) }),

  listClasses: (includeArchived = false) => request<{ items: Classroom[] }>(`/api/classes?include_archived=${includeArchived ? 'true' : 'false'}`),
  createClass: (name: string) => request<{ id: string; classes: Classroom[] }>('/api/classes', { method: 'POST', body: JSON.stringify({ name }) }),
  renameClass: (classId: string, name: string) => request<{ id: string; classes: Classroom[] }>(`/api/classes/${classId}`, { method: 'PATCH', body: JSON.stringify({ name }) }),
  archiveClass: (classId: string, archived: boolean) => request<{ id: string; classes: Classroom[] }>(`/api/classes/${classId}/archive`, { method: 'POST', body: JSON.stringify({ archived }) }),
  updateStudents: (classId: string, students: Student[]) => request<{ id: string; students: Student[] }>(`/api/classes/${classId}/students`, { method: 'PUT', body: JSON.stringify({ students }) }),
  previewRoster: (classId: string, path: string) =>
    request<RosterPreviewResponse>(`/api/classes/${classId}/preview-roster`, {
      method: 'POST',
      body: JSON.stringify({ path }),
    }),
  importRoster: (classId: string, path: string, sheet_name?: string, allow_conflicts = false) =>
    request<{ id: string; sheet: string; sheets: string[]; count: number; duplicates_removed: number; source_columns: string[]; students: Student[] }>(
      `/api/classes/${classId}/import-roster`,
      { method: 'POST', body: JSON.stringify({ path, sheet_name: sheet_name ?? null, allow_conflicts }) },
    ),
  exportRosterTemplate: (path: string) =>
    request<{ ok: boolean; path: string }>('/api/classes/roster-template', {
      method: 'POST',
      body: JSON.stringify({ path }),
    }),
  previewBatchImportClasses: (path: string) =>
    request<BatchImportPreviewResponse>('/api/classes/batch-import/preview', {
      method: 'POST',
      body: JSON.stringify({ path }),
    }),
  batchImportClasses: (path: string, sheet_names?: string[], allow_conflicts = false, preview_id?: string) =>
    request<BatchImportClassesResponse>('/api/classes/batch-import', {
      method: 'POST',
      body: JSON.stringify({ path, sheet_names: sheet_names ?? null, allow_conflicts, preview_id }),
    }),

  getModelSettings: () => request<ModelSettings>('/api/settings/models'),
  selectAnalyzeModel: (choice: AnalyzeModel | { reset: true }) =>
    request<WorkspaceState>('/api/settings/models/analyze', { method: 'PUT', body: JSON.stringify(choice) }),
  saveModelSettings: (fields: Partial<ModelFields>, hub?: ModelHubConfig) =>
    request<ModelSettings>('/api/settings/models', {
      method: 'PUT',
      body: JSON.stringify(hub ? { fields, hub } : { fields }),
    }),
  previewModelSettings: (fields: Partial<ModelFields>, hub: ModelHubConfig) =>
    request<RouteSummary>('/api/settings/models/preview', {
      method: 'POST',
      body: JSON.stringify({ fields, hub }),
    }),
  probeModel: (body: {
    vendor_id: string;
    url?: string;
    key?: string;
    model?: string;
    protocol?: string;
    vision?: boolean | string;
  }) =>
    request<ModelProbeResult>('/api/settings/models/probe', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  discoverModels: (body: {
    vendor_id: string;
    url?: string;
    key?: string;
    protocol?: string;
    model?: string;
  }) =>
    request<ModelDiscoverResult>('/api/settings/models/discover', {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  getEquipmentSettings: () => request<{ equipment: EquipmentConfig; devices: Record<string, string> }>('/api/settings/equipment'),
  saveEquipmentSettings: (items: string[], paper: [number, number] | string, devices?: Record<string, string>) =>
    request<{ equipment: EquipmentConfig; devices: Record<string, string> }>('/api/settings/equipment', {
      method: 'PUT',
      body: JSON.stringify({ items, paper, devices: devices ?? null }),
    }),

  getMarkSettings: () => request<MarkOptions>('/api/settings/marks'),
  saveMarkSettings: (options: MarkOptions) => request<MarkOptions>('/api/settings/marks', { method: 'PUT', body: JSON.stringify(options) }),
  markPreview: (options: MarkOptions) => request<{ geometry: MarkPreviewGeometry }>('/api/settings/marks/preview', { method: 'POST', body: JSON.stringify(options) }),

  cancelTask: (taskId: string) => request<TaskSnapshot>(`/api/tasks/${taskId}/cancel`, { method: 'POST' }),

  // Mobile upload
  mobileStart: () => request<{ id: string; qr: string; count: number }>('/api/mobile/start', { method: 'POST' }),
  mobileStatus: (key:string) => request<{ active: boolean; count: number }>(`/api/mobile/status?key=${encodeURIComponent(key)}`),
  mobileCollect: (id:string) => request<{ paths: string[] }>('/api/mobile/collect', { method: 'POST', body: JSON.stringify({id}) }),
  mobileStop: (id:string) => request('/api/mobile/stop', { method: 'POST', body: JSON.stringify({id}) }),

  // Subjects
  getSubjects: () => request<SubjectSettings>('/api/subjects'),
  importSubject: (path: string) => request<SubjectSettings>('/api/subjects/import', { method: 'POST', body: JSON.stringify({ path }) }),
  selectSubject: (title: string) => request<SubjectSettings>('/api/subjects/select', { method: 'POST', body: JSON.stringify({ title }) }),

  // Step 1
  getSetupState: () => request<SetupState>('/api/setup/state'),
  stopScan: (id:string) => request<{active:boolean}>('/api/scan/stop' + scanQuery(id), {method:'POST'}),
  scanStatus: (id:string) => request<{active:boolean; message:string}>('/api/scan/status' + scanQuery(id)),
  saveCardTemplate: (path:string) => request('/api/setup/template', {method:'POST',body:JSON.stringify({path})}),
  importSetupFiles: (body: {
    hanvon_batch_driver?: false;
    scan?: boolean; duplex?: boolean; scan_mode?: ScanMode;
    append?: boolean;
    kind: 'blank' | 'context';
    paths: string[];
    teacher_reference?: boolean;
    student_answer_source?: boolean;
    physical?: boolean;
    answer_key?: boolean; teacher_demo?: boolean;
    card_paper?: CardPaper;
  }, scanId?:string) => request<{ setup: SetupState; state: WorkspaceState }>('/api/setup/import' + scanQuery(scanId), { method: 'POST', body: JSON.stringify(body) }),
  pdfImportStatus: (id: string, cancel = false) =>
    request<{ message: string; cancellable: boolean }>(
      '/api/setup/import-stack/' + encodeURIComponent(id) + (cancel ? '/cancel' : ''),
      cancel ? { method: 'POST' } : {},
    ),
  importStack: (body: {
    hanvon_batch_driver?: false;
    auto_card_side?: true;
    import_id?: string;
    source: 'scan' | 'pdf' | 'photos' | 'mobile';
    paths?: string[];
    scan_mode?: 'flatbed' | 'feeder' | 'feeder_duplex';
    duplex?: boolean;
    answer_source?: 'teacher' | 'student' | 'blank' | 'student_card';
    name?: string; class_id?: string;
  }, scanId?:string) => request<{ teacher_pages: number; count: number; feed_warnings: string[]; setup: SetupState; state: WorkspaceState }>(
    '/api/setup/import-stack' + scanQuery(scanId), { method: 'POST', body: JSON.stringify(body) }),
  deleteSetupPage: (kind: 'blank' | 'context', index: number) =>
    request<{ setup: SetupState; state: WorkspaceState }>(`/api/setup/pages/${kind}/${index}`, { method: 'DELETE' }),
  rotateSetupPage: (kind: 'blank' | 'context', index: number) =>
    request<{ setup: SetupState; state: WorkspaceState }>(`/api/setup/pages/${kind}/${index}/rotate`, { method: 'POST' }),
  updateSetupOptions: (body: { card_mode?:boolean; pasted?:string; teacher_answers?: boolean; student_answer_source?: boolean; instructions?: string; paper?: [number, number] | string }) =>
    request<{ setup: SetupState; state: WorkspaceState }>('/api/setup/options', { method: 'PUT', body: JSON.stringify(body) }),
  startAnalyze: (body: { instructions?: string; teacher_answers?: boolean; student_answer_source?: boolean;
    card_retry?: 'solve' | 'locate_solve'; layout_token?: string }) =>
    request<TaskSnapshot>('/api/setup/analyze', { method: 'POST', body: JSON.stringify(body) }),
  previewDemo: () => request<DemoPreview>('/api/setup/demo-reread/preview', { method: 'POST' }),
  rereadDemo: (body: { preview_id: string; consent: true }) =>
    request<TaskSnapshot>('/api/setup/demo-reread', { method: 'POST', body: JSON.stringify(body) }),
  adoptDemo: (body: { proposal_id: string; ids: string[]; replace: boolean }) =>
    request<{ state: WorkspaceState; count: number }>('/api/setup/demo-reread/apply', {
      method: 'POST', body: JSON.stringify(body),
    }),

  // Step 2
  getQuestions: () => request<QuestionsState>('/api/questions'),
  confirmCardNumbers: (body: { layout_token: string }) =>
    request<{ questions: QuestionsState; state: WorkspaceState }>('/api/questions/confirm-card-numbers', {
      method: 'POST', body: JSON.stringify(body),
    }),
  redetectCard: (body: { layout_token: string }) =>
    request<{ questions: QuestionsState; state: WorkspaceState }>('/api/questions/redetect-card', {
      method: 'POST', body: JSON.stringify(body),
    }),
  previewCardLayout: (body: { layout_token: string; redo: boolean }) =>
    request<CardLayoutPreview>('/api/questions/ai-layout/preview', { method: 'POST', body: JSON.stringify(body) }),
  startCardLayout: (body: { layout_token: string; preview_id: string; consent: true }) =>
    request<TaskSnapshot>('/api/questions/ai-layout', { method: 'POST', body: JSON.stringify(body) }),
  applyCardLayout: (body: { layout_token: string; proposal_id: string; ids: string[]; types?: Record<string,string> }) =>
    request<{ questions: QuestionsState; state: WorkspaceState; undo_id: string }>('/api/questions/ai-layout/apply', {
      method: 'POST', body: JSON.stringify(body),
    }),
  editQuestionBatch: (body: { layout_token: string } & (
    | { action: 'adjust'; page: number; ids: string[]; field: 'write_box' | 'number_bbox'; box: NormBox; sync_marks_only: boolean }
    | { action: 'move'; page: number; ids: string[]; dx: number; dy: number; sync_marks_only: boolean }
    | { action: 'delete'; page: number; ids: string[]; confirm_delete: true }
    | { action: 'undo'; undo_id: string }
  )) => request<{ questions: QuestionsState; state: WorkspaceState; undo_id: string | null }>(
    '/api/questions/batch-edit', { method: 'POST', body: JSON.stringify(body) },
  ),
  addQuestion: (body: Record<string, unknown>) =>
    request<{ questions: QuestionsState; state: WorkspaceState }>('/api/questions', { method: 'POST', body: JSON.stringify(body) }),
  updateQuestion: (
    questionId: string,
    body: {
      group?: string;
      page?: number;
      label?: string;
      type?: string;
      prompt?: string;
      answer?: string;
      rubric?: string;
      needs_context?: boolean;
      confirm?: boolean;
      regrade_one?: boolean;
      sync_marks_only?: boolean;
      write_box?: NormBox | null;
      number_bbox?: NormBox | null;
      bbox?: NormBox | null;
    },
  ) =>
    request<{ questions: QuestionsState; state: WorkspaceState }>(`/api/questions/${encodeURIComponent(questionId)}`, {
      method: 'PUT',
      body: JSON.stringify(body),
    }),
  deleteQuestion: (questionId: string) =>
    request<{ questions: QuestionsState; state: WorkspaceState }>(`/api/questions/${encodeURIComponent(questionId)}`, {
      method: 'DELETE',
    }),
  bulkConfirmQuestions: (overrideIds?: string[]) =>
    request<{ confirmed: number; skipped: number; questions: QuestionsState; state: WorkspaceState }>(
      '/api/questions/bulk-confirm',
      { method: 'POST', body: JSON.stringify({ override_ids: overrideIds ?? null }) },
    ),
  approveLayout: () =>
    request<{ questions: QuestionsState; state: WorkspaceState }>('/api/questions/approve-layout', { method: 'POST' }),

  // Step 3
  getBatches: () => request<BatchesState>('/api/batches'),
  importPendingPages: (body: { scan?:boolean; scan_mode?: ScanMode; hanvon_batch_driver?:false; side: 'fronts' | 'backs' | 'duplex'; paths: string[]; is_photos?: boolean; name?: string; class_id?: string; booklet_pages?: string }, scanId?:string) =>
    request<{ batches: BatchesState; state: WorkspaceState; batch_id?: string; count?: number }>('/api/batches/pending/import' + scanQuery(scanId), {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  updatePendingOptions: (body: { name?: string; class_id?: string; reverse?: boolean }) =>
    request<{ batches: BatchesState; state: WorkspaceState }>('/api/batches/pending/options', {
      method: 'PUT',
      body: JSON.stringify(body),
    }),
  editPendingItem: (body: { side: 'fronts' | 'backs'; row: number; action: 'rotate' | 'remove' | 'move'; target_row?: number }) =>
    request<{ batches: BatchesState; state: WorkspaceState }>('/api/batches/pending/edit', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  clearPending: () =>
    request<{ batches: BatchesState; state: WorkspaceState }>('/api/batches/pending', { method: 'DELETE' }),
  commitPendingBatch: (body: { name?: string; class_id?: string }) =>
    request<{ batch_id: string; count: number; ratio_warning: boolean; batches: BatchesState; state: WorkspaceState }>(
      '/api/batches/pending/commit',
      { method: 'POST', body: JSON.stringify(body) },
    ),
  setBatchClass: (batchId: string, class_id: string) =>
    request<{ restored: boolean; batches: BatchesState; state: WorkspaceState }>(`/api/batches/${batchId}/class`, {
      method: 'POST',
      body: JSON.stringify({ class_id }),
    }),
  previewRescan: (batchId: string, index: number, body: {sheet_id: string; side: number; paths: string[]; scan_mode?: ScanMode}, scanId?:string) =>
    request<{token: string; images: string[]}>(`/api/batches/${batchId}/submissions/${index}/rescan` + scanQuery(scanId),
      {method: 'POST', body: JSON.stringify(body)}),
  confirmRescan: (batchId: string, index: number, token: string) =>
    request<{batches: BatchesState; state: WorkspaceState; backup: string}>(`/api/batches/${batchId}/submissions/${index}/rescan/confirm`,
      {method: 'POST', body: JSON.stringify({token})}),
  excludeSubmission: (batchId: string, subIndex: number, excluded: boolean) =>
    request<{ batches: BatchesState; state: WorkspaceState }>(
      `/api/batches/${batchId}/submissions/${subIndex}/exclude`,
      { method: 'POST', body: JSON.stringify({ excluded }) },
    ),
  saveBatchPairing: (batchId: string, assignments: Record<string, string>, absent_student_ids?: string[]) =>
    request<{ batches: BatchesState; state: WorkspaceState }>(`/api/batches/${batchId}/pairing`, {
      method: 'PATCH',
      body: JSON.stringify({ assignments, absent_student_ids }),
    }),
  startAutoPair: (batchId: string, body: { online?: boolean; refresh_unlocked?: boolean }) =>
    request<TaskSnapshot>(`/api/batches/${batchId}/auto-pair`, { method: 'POST', body: JSON.stringify(body) }),
  startScanGrade: (body: { mode: 'fast' | 'precise'; name: string; class_id: string; confirmed: true; math_audit?: boolean }) =>
    request<TaskSnapshot>('/api/batches/scan-grade', { method: 'POST', body: JSON.stringify(body) }),
  startGradeBatch: (
    batchId: string,
    body: { mode: 'fast' | 'precise'; submission_index?: number | null; full?: boolean; preserve_teacher?: boolean; question_id?: string; math_audit?: boolean },
  ) => request<TaskSnapshot>(`/api/batches/${batchId}/grade`, { method: 'POST', body: JSON.stringify(body) }),

  // Step 4
  paperScore: () => request<import('./paperScore').ScoreSheet>('/api/paper-score'),
  savePaperScore: (body: import('./paperScore').ScoreSheet) =>
    request<import('./paperScore').ScoreSheet>('/api/paper-score', { method: 'PUT', body: JSON.stringify(body) }),
  movePaperScore: (version: string, position: [number, number]) =>
    request<import('./paperScore').ScoreSheet>('/api/paper-score/position', { method: 'PUT', body: JSON.stringify({version, position}) }),
  getReviewState: () => request<ReviewState>('/api/review/state'),
  getReviewRun: (runIndex: number) => request<ReviewRunDetail>(`/api/review/runs/${runIndex}`),
  updateReviewItem: (
    runIndex: number,
    questionId: string,
    body: {
      review_token?: string;
      verdict?: 'correct' | 'incorrect' | 'partial' | 'needs_review';
      is_blank?: boolean;
      transcription?: string;
      mark_box?: NormBox;
      drag_from?: NormBox;
      confirm_position?: boolean;
      reviewed?: boolean;
      check_style?: string;
      action?: string;
    },
  ) =>
    request<{ before: Record<string, unknown>; run: ReviewRunDetail; review: ReviewState; state: WorkspaceState }>(
      `/api/review/runs/${runIndex}/items/${encodeURIComponent(questionId)}`,
      { method: 'PUT', body: JSON.stringify(body) },
    ),
  restoreReviewItem: (runIndex: number, questionId: string, snapshot: Record<string, unknown>) =>
    request<{ run: ReviewRunDetail; review: ReviewState; state: WorkspaceState }>(
      `/api/review/runs/${runIndex}/items/${encodeURIComponent(questionId)}/restore`,
      { method: 'POST', body: JSON.stringify(snapshot) },
    ),
  adjustBatchOffset: (batch_id: string, side: number, dx: number, dy: number) =>
    request<{ offset: [number, number]; state: WorkspaceState }>('/api/review/batch-offset', {
      method: 'POST',
      body: JSON.stringify({ batch_id, side, dx, dy }),
    }),

  // Step 5
  digitalExportProgress: (id: string) => request<TaskSnapshot>(`/api/tasks/${encodeURIComponent(id)}`),
  getPrintState: (batchId?: string) =>
    request<PrintState>(`/api/print/state${batchId ? `?batch_id=${encodeURIComponent(batchId)}` : ''}`),
  exportDigitalPdf: (body: { batch_id: string; path: string; annotated: boolean; numbers?: string; open_after?: boolean }) =>
    request<{ path: string }>('/api/print/export-digital', { method: 'POST', body: JSON.stringify(body) }),
  startDigitalExport: (body: { batch_id: string; path: string; annotated: boolean; numbers?: string; open_after?: boolean }) =>
    request<TaskSnapshot>('/api/print/export-digital/start', { method: 'POST', body: JSON.stringify(body) }),
  firstSheetProof: (batch_id: string, side: number, numbers: string, reverse: boolean) =>
    request<{ sheet_no: number; image: string; crop_mm: number[] | null; calibrated: boolean }>('/api/print/proof', {
      method: 'POST', body: JSON.stringify({batch_id, side, numbers, reverse}),
    }),
  facePdfAction: (body: {
    numbers?: string;
    compensate?: boolean;
    batch_id: string;
    side: number;
    action: 'preview' | 'export' | 'print';
    folder?: string | null;
    mode?: 'simplex';
    reverse?: boolean;
  }) =>
    request<{ path: string; print?: PrintState; state?: WorkspaceState }>('/api/print/face-pdf', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  duplexPdfAction: (body: {
    numbers?: string;
    batch_id: string;
    action: 'preview' | 'export' | 'print';
    folder?: string | null;
    mode?: 'duplexlong' | 'duplexshort';
    reverse?: boolean;
  }) =>
    request<{ path: string; print?: PrintState; state?: WorkspaceState }>('/api/print/duplex-pdf', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  confirmPrintJob: (jobId: string) =>
    request<{ print: PrintState; state: WorkspaceState }>(`/api/print/jobs/${jobId}/confirm`, { method: 'POST' }),
  deviceSheet: (
    action:string,
    paper:string,
    printer:string,
    path?:string|null,
    measured=false,
    shifts?:[number,number,number,number]|null,
    scan_mode?:'flatbed'|'feeder',
    scanId?:string,
  ) =>
    request<{length:number;calibrated:boolean;shifts?:number[]|null;source?:string;rotated?:number}>('/api/settings/device-sheet' + scanQuery(scanId), {
      method:'POST',body:JSON.stringify({action,paper,printer,path,measured,shifts,scan_mode}),
    }),
  paperSetup: (action: string, side: number, batch_id: string, path?: string | null, crop_mm?: number[], numbers?: string, fixed_origin = false) =>
    request<{ message: string; print?: PrintState; state?: WorkspaceState }>('/api/print/paper-setup', {
      method: 'POST', body: JSON.stringify({action,side,batch_id,path,crop_mm,numbers,fixed_origin}),
    }),
  calibrationProbe: (direct_print: boolean) =>
    request<{ path: string }>('/api/print/calibration/probe', { method: 'POST', body: JSON.stringify({ direct_print }) }),
  saveCalibration: (side: number, shifts: [number, number, number, number]) =>
    request<{ shifts: number[]; print: PrintState; state: WorkspaceState }>('/api/print/calibration', {
      method: 'PUT',
      body: JSON.stringify({ side, shifts }),
    }),
  statReport: (body: {
    blank_path?: string | null;
    preview_id?: string;
    batch_ids?: string[];
    batch_id?: string | null;
    action: 'preview' | 'export' | 'print';
    path?: string | null;
    answers?: boolean;
    rates?: boolean; choices?:boolean; attendance?:boolean;
    summary?: boolean;
  }) => request<{ path: string; detail: Record<string, unknown> }>('/api/print/report', { method: 'POST', body: JSON.stringify(body) }),
  scorecard: (body: { title: string; batch_id: string; action: 'preview' | 'export' | 'print'; path?: string | null }) =>
    request<{ path: string }>('/api/print/scorecard', { method: 'POST', body: JSON.stringify(body) }),
  exportStatsCsv: (batch_id: string | null, path: string, batch_ids?: string[]) =>
    request<{ path: string }>('/api/print/export-stats-csv', { method: 'POST', body: JSON.stringify({ batch_id, batch_ids, path }) }),

  // Learning
  archiveLearning: (batch_id: string, name?: string, day?: string) =>
    request<{ saved_rows: number; unbound: number; pending: number }>('/api/learning/archive', {
      method: 'POST',
      body: JSON.stringify({ batch_id, name: name ?? null, day: day ?? null }),
    }),
  getClassLearning: (classId: string, studentId?: string) =>
    request<ClassLearningSummary>(
      `/api/learning/classes/${classId}${studentId ? `?student_id=${encodeURIComponent(studentId)}` : ''}`,
    ),
  exportCorrections: async (class_id: string, student_id: string, keys: string[], paper: CorrectionPaper, path: string) => {
    if (!class_id || !student_id || !keys.length || keys.some(key => typeof key !== 'string' || !key.trim())) {
      throw new Error('请先选择一名学生并勾选订正题目。');
    }
    return request<{ path: string; count: number; pages: number }>('/api/learning/corrections', {
      method: 'POST',
      body: JSON.stringify({ class_id, student_id, keys, paper, path }),
    });
  },
  exportLearningCsv: (class_id: string, path: string, student_id?: string, scope?: string) =>
    request<{ path: string }>('/api/learning/export-csv', {
      method: 'POST',
      body: JSON.stringify({ class_id, path, student_id: student_id ?? null, scope: scope ?? '当前选择' }),
    }),
};

export async function pickFolder(title: string): Promise<string | null> {
  if (isTauriRuntime()) {
    const selected = await dialogOpen({ title, directory: true, multiple: false });
    return typeof selected === 'string' ? selected : null;
  }
  if ((window as any).pywebview?.api) {
    return (window as any).pywebview.api.choose('folder', '');
  }
  const res = await request<{ path: string | null }>('/api/system/pick-path', {
    method: 'POST',
    body: JSON.stringify({ kind: 'folder', title }),
  });
  return res.path ?? null;
}

export async function pickOpenFile(title: string, extensions: string[]): Promise<string | null> {
  if (isTauriRuntime()) {
    const selected = await dialogOpen({
      title,
      multiple: false,
      filters: [{ name: title, extensions }],
    });
    return typeof selected === 'string' ? selected : null;
  }
  if ((window as any).pywebview?.api) {
    return (window as any).pywebview.api.choose('file', '');
  }
  const res = await request<{ path: string | null }>('/api/system/pick-path', {
    method: 'POST',
    body: JSON.stringify({ kind: 'file', title, extensions }),
  });
  return res.path ?? null;
}

export async function pickOpenFiles(title: string, extensions: string[]): Promise<string[]> {
  if (isTauriRuntime()) {
    const selected = await dialogOpen({
      title,
      multiple: true,
      filters: [{ name: title, extensions }],
    });
    if (Array.isArray(selected)) return selected;
    return typeof selected === 'string' ? [selected] : [];
  }
  if ((window as any).pywebview?.api) {
    return (window as any).pywebview.api.choose('multiple', '');
  }
  const res = await request<{ paths: string[] }>('/api/system/pick-path', {
    method: 'POST',
    body: JSON.stringify({ kind: 'multiple', title, extensions }),
  });
  return Array.isArray(res.paths) ? res.paths : [];
}

export async function pickSaveFile(title: string, defaultPath: string, extensions: string[]): Promise<string | null> {
  if (isTauriRuntime()) {
    const selected = await dialogSave({
      title,
      defaultPath,
      filters: [{ name: title, extensions }],
    });
    return typeof selected === 'string' ? selected : null;
  }
  if ((window as any).pywebview?.api) {
    return (window as any).pywebview.api.choose('save', defaultPath);
  }
  const res = await request<{ path: string | null }>('/api/system/pick-path', {
    method: 'POST',
    body: JSON.stringify({ kind: 'save', title, default_name: defaultPath, extensions }),
  });
  return res.path ?? null;
}
