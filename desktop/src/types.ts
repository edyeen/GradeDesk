export type StepStatus = '未开始' | '进行中' | '已完成';

export interface BackendConfig {
  url: string;
  token: string;
}

export type ProviderProtocol = 'openai' | 'gemini' | 'anthropic';
export type ProviderCategory = 'domestic' | 'global' | 'local' | 'custom';
export type StageId = 'analyze' | 'primary' | 'review' | 'judge';
export type RoutingPresetId = 'smart_tier' | 'cross_family' | 'single_direct' | 'custom_stages';
export type ThinkingMode = 'off' | 'low' | 'auto';
export type VisionPref = 'auto' | 'yes' | 'no';

export interface ProviderModelSpec {
  id: string;
  label: string;
  vision: boolean;
  reasoning: boolean;
  stages: StageId[];
  status?: 'active' | 'deprecated' | 'retired';
}

export interface ProviderCatalogItem {
  id: string;
  name: string;
  short_name: string;
  family: string;
  category: ProviderCategory;
  protocol: ProviderProtocol;
  default_url: string;
  requires_key: boolean;
  description: string;
  models: ProviderModelSpec[];
}

export interface RoutingPresetSpec {
  id: RoutingPresetId;
  name: string;
  description: string;
}

export interface StageSpec {
  id: StageId;
  name: string;
  step: string;
  requires_vision: boolean;
  description: string;
}

export interface HubVendorConfig {
  url: string;
  key: string;
  model: string;
  protocol: ProviderProtocol;
  enabled?: boolean;
  vision?: VisionPref;
}

export interface HubStageConfig {
  vendor: string;
  model: string;
  thinking: ThinkingMode;
  vision?: VisionPref;
}

export interface AnalyzeModel {
  vendor: string;
  model: string;
}

export interface ModelHubConfig {
  analyze_override?: AnalyzeModel;
  version: number;
  enabled: boolean;
  preset: RoutingPresetId;
  active_vendor: string;
  secondary_vendor: string;
  vendors: Record<string, HubVendorConfig>;
  stages: Record<StageId, HubStageConfig>;
}

export interface ResolvedStageSnapshot {
  vendor_id: string;
  short_name: string;
  model: string;
  vision: boolean;
  ready: boolean;
  family: string;
}

export interface RouteSummary {
  configured: boolean;
  ready_vendors: string[];
  effective_secondary?: string;
  active_vendor: string;
  active_vendor_name: string;
  preset: string;
  analyze_label: string;
  analyze_default_label?: string;
  analyze_override?: AnalyzeModel | null;
  analyze_choices?: (AnalyzeModel & { label: string })[];
  fast_label: string;
  precise_label: string;
  heterogeneous: boolean;
  local_only: boolean;
  disable_review?: boolean;
  inherited_defaults?: Record<StageId, string>;
  resolved_stages?: Record<StageId, ResolvedStageSnapshot | null>;
  vendor_vision?: Record<string, boolean>;
  warnings?: string[];
}

export interface ModelProbeResult {
  ok: boolean;
  vision_tested: boolean;
  latency_ms: number;
  message: string;
}

export interface ModelDiscoverResult {
  ok: boolean;
  models: string[];
  count: number;
  current_model_available?: boolean | null;
  warning?: string | null;
}

export interface SystemInfo {
  platform: 'macos' | 'windows' | 'linux';
  scan_capabilities: { flatbed: boolean; feeder: boolean; feeder_duplex: boolean; scan_grade?: boolean };
  app_name: string;
  version: string;
  steps: string[];
  papers: Record<string, [number, number]>;
  equipment_options: { key: string; label: string }[];
  providers: Record<string, { url: string; model: string }>;
  provider_catalog: ProviderCatalogItem[];
  routing_presets: RoutingPresetSpec[];
  stage_specs: StageSpec[];
  mode_connections: string[];
  mode_labels: Record<string, string>;
  mode_help: Record<string, string>;
  flash_url: string;
  relay_url: string;
  ocr_models: string[];
  check_styles: string[];
  data_dir: string;
  workspace_folder: string;
}

export interface ProjectCounts {
  blank_pages: number;
  context_pages: number;
  questions: number;
  confirmed_questions: number;
  submissions: number;
  batches: number;
  runs: number;
}

export interface EquipmentConfig {
  items: string[];
  paper: [number, number];
}

export interface MarkOptions {
  wrong: 'circle' | 'cross';
  hide_correct: boolean;
  placement?: string;
  sizing?: string;
  check_pct?: number;
  wrong_pct?: number;
  tick?: string;
}

export type MarkPreviewStroke =
  | ['ellipse', number, number, number, number]
  | ['line', number, number, number, number]
  | ['polyline', [number, number][]];

export interface MarkPreviewItem {
  center: number;
  outline: [number, number, number, number] | null;
  strokes: MarkPreviewStroke[];
  hide: boolean;
}

export interface MarkPreviewGeometry {
  correct: MarkPreviewItem;
  partial: MarkPreviewItem;
  incorrect: MarkPreviewItem;
}

export interface WorkspaceState {
  project: {
    id: string;
    name: string;
    path: string | null;
    dirty: boolean;
    has_content: boolean;
    revision: number;
    paper: [number, number];
    counts: ProjectCounts;
  };
  steps: {
    names: string[];
    states: StepStatus[];
    pending_review: number;
  };
  working_class_id: string;
  model_configured: boolean;
  model_error: string | null;
  route_summary?: RouteSummary;
  equipment: EquipmentConfig;
  devices: Record<string, string>;
  marks: MarkOptions;
  notices?: string[];
}

export interface RecentProject {
  path: string;
  name: string;
  saved_at: string;
}

export interface DraftInfo {
  exists: boolean;
  path: string;
  project_id?: string;
  questions?: number;
  submissions?: number;
}

export interface RosterConflict {
  number: string;
  previous_name: string;
  incoming_name: string;
}

export interface RosterSheetPreview {
  name: string;
  count: number;
  samples: string[];
  source_columns: string[];
  duplicates_removed: number;
  conflicts: RosterConflict[];
  error: string | null;
}

export interface RosterPreviewResponse {
  class_id: string;
  class_name: string;
  sheets: RosterSheetPreview[];
}

export interface BatchImportSampleStudent {
  number: string;
  name: string;
}

export interface BatchImportSheetPreview {
  sheet_name: string;
  class_name: string;
  status: 'ready' | 'skipped' | 'error';
  action: 'create' | 'update' | 'skip' | 'error';
  existing_class_id: string | null;
  existing_class_name: string | null;
  existing_student_count: number;
  count: number;
  samples: BatchImportSampleStudent[];
  source_columns: string[];
  duplicates_removed: number;
  conflicts: RosterConflict[];
  reason: string | null;
}

export interface BatchImportPreviewSummary {
  total_sheets: number;
  ready_count: number;
  create_count: number;
  update_count: number;
  skipped_count: number;
  error_count: number;
  conflict_sheets: number;
  total_students: number;
}

export interface BatchImportPreviewResponse {
  preview_id: string;
  path: string;
  sheets: BatchImportSheetPreview[];
  summary: BatchImportPreviewSummary;
}

export interface BatchImportedClassItem {
  id: string;
  name: string;
  sheet: string;
  action: 'created' | 'updated';
  count: number;
  duplicates_removed: number;
  source_columns: string[];
  conflicts: RosterConflict[];
}

export interface BatchImportClassesResponse {
  imported: BatchImportedClassItem[];
  created_count: number;
  updated_count: number;
  total_students: number;
  duplicates_removed: number;
  classes: Classroom[];
}

export interface Student {
  id: string;
  number: string;
  name: string;
}

export interface Classroom {
  id: string;
  name: string;
  archived: number;
  students: Student[];
}

export interface ModelFields {
  provider: string;
  url: string;
  model: string;
  key: string;
  qwen_stream: boolean;
  rev_provider: string;
  rev_url: string;
  rev_model: string;
  rev_key: string;
  rev_output: string;
  rev_stream: boolean;
  dual_enabled: boolean;
  dual_scope: string;
  ocr_enabled: boolean;
  ocr_model: string;
  ocr_url: string;
  ocr_key: string;
  mode_connection: string;
  mode_flash_key: string;
  mode_relay_key: string;
  mode_relay_url: string;
  legacy_grade: boolean;
  call_limit: string;
  token_limit: string;
  timeout_seconds: string;
  max_output_tokens: string;
  parallel_limit: string;
}

export interface ModelSettings {
  fields: ModelFields;
  providers: Record<string, [string, string, string]>;
  reviewers: Record<string, [string, string, string, string, boolean]>;
  hub: ModelHubConfig;
  route_summary: RouteSummary;
  configured: boolean;
  error: string | null;
}

export interface DetectedDevice {
  name: string;
  note: string;
}

export interface DeviceDetection {
  scanners: DetectedDevice[];
  printers: DetectedDevice[];
}

export interface TaskSnapshot<T = Record<string, unknown>> {
  id: string;
  kind: string;
  status: 'pending' | 'running' | 'done' | 'error' | 'cancelled';
  message: string;
  progress: number | null;
  result: T | null;
  error: string | null;
  updated_at: number;
}

// ── Step 1 ──

export type CardPaper = 'blank' | 'student';

export interface SetupPageMeta {
  index: number;
  name: string;
  pdf_mm: [number, number] | null;
  answer_key: boolean; teacher_demo?: boolean;
  card_paper?: CardPaper | null;
  answer_mode: string | null;
  paper_reference: boolean;
  teacher_layout: string | null;
}

export interface SubjectPack {
  title: string;
  name: string;
  version: string;
  rule: string;
  legacy?: boolean;
}

export interface SubjectSettings {
  packs: SubjectPack[];
  default: string;
  current: string | null;
  current_rule?: string;
}

export interface DemoPreview {
  preview_id: string;
  compare_only: boolean;
  model: string;
  host?: string | null;
  count: number;
  bubbles: number;
  sides: number[];
  images: string[];
}
export interface DemoProposal {
  proposal_id: string;
  compare_only: boolean;
  same: number;
  skipped: number;
  changes: {
    id: string; page: number; label: string; before: string; after: string;
    question_type?: string; confirmed: boolean;
  }[];
}

export interface SetupState { card_mode?:boolean;
  demo_omr?: 'local' | 'mixed' | '';
  student_card_template?: boolean;
  card_scan_warning?: string;
  card_question_count?: number;
  can_redetect_card?: boolean;
  can_repair_card?: boolean;
  retry_answers?: number;
  blank: SetupPageMeta[];
  context: SetupPageMeta[];
  teacher_answers: boolean;
  student_answer_source?: boolean;
  instructions: string;
  notes: string;
  paper: [number, number];
  has_questions: boolean;
  has_submissions: boolean;
  has_batches?: boolean;
}

// ── Step 2 ──

export type NormBox = [number, number, number, number];

export interface QuestionItem {
  paper_points?: number;
  id: string;
  card_number_pending?: boolean;
  card_number_note?: string;
  card_number_source?: string;
  omr_boxes?: NormBox[];
  group?: string;
  page: number;
  label: string;
  type?: string;
  prompt?: string;
  answer?: string;
  rubric?: string;
  confirmed?: boolean;
  needs_context?: boolean;
  context_note?: string;
  review_note?: string;
  bbox?: NormBox;
  write_box?: NormBox;
  number_bbox?: NormBox;
  read_region?: NormBox;
  layout_source?: string;
}

export interface LayoutIssue {
  label: string;
  reasons: string[];
}

export interface QuestionsState {
  layout_token: string;
  regrade_batches?: {id:string; name:string; mode:'precise'|'fast'; question_ids:string[]}[];
  items: QuestionItem[];
  blank_count: number;
  layout_approved: boolean;
  layout_issues: LayoutIssue[];
  notes: string;
  confirmed_count: number;
}

export interface CardLayoutPreview {
  redo: boolean;
  read_only: boolean;
  images: string[];
  host?: string;
  model?: string;
  preview_id: string;
}

export interface CardLayoutChange {
  question_type?: string;
  id: string;
  page: number;
  kind: 'number' | 'box' | 'add' | 'keep';
  locked?: string;
  old_write_box?: NormBox;
  old_number_bbox?: NormBox;
  old_omr_boxes?: NormBox[];
  before: string;
  after: string;
  write_box: NormBox;
  number_bbox?: NormBox;
  omr_boxes?: NormBox[];
}

export interface CardLayoutProposal {
  proposal_id: string;
  changes: CardLayoutChange[];
  skipped_count: number;
}

// ── Step 3 ──

export interface PendingRow {
  sheet_no: number;
  front: { name: string } | null;
  back: { name: string } | null;
}

export interface PendingScanState {
  active: boolean;
  duplex: boolean;
  name: string;
  class_id: string;
  reverse: boolean;
  rows: PendingRow[];
  front_count: number;
  back_count: number;
}

export interface SubmissionSummary {
  paper_check?: boolean;
  paper_warning?: string;
  sheet_id?: string;
  index: number;
  sheet_no: number;
  name: string;
  page_count: number;
  mapping: number[];
  excluded: boolean;
  student_id: string;
  student_name: string;
  student_match_status: string;
  student_binding_locked: boolean;
  teacher_scored?: boolean;
  graded: boolean;
  run_index: number | null;
  issue_count: number;
  correct_count: number;
  total_count: number;
}

export interface BatchSummary {
  id: string;
  name: string;
  duplex: boolean;
  reverse_scan: boolean;
  classroom: { id: string; name: string } | null;
  absent_student_ids: string[];
  submissions: SubmissionSummary[];
}

export interface BatchesState {
  local_omr?: boolean;
  math_work?: boolean;
  blank_count: number;
  questions_ready: boolean;
  layout_approved: boolean;
  pending: PendingScanState;
  batches: BatchSummary[];
}

// ── Step 4: Review & Fast Queue ──

export interface ReviewRunSummary {
  max_score: number;
  score_text: string;
  score_pending: boolean;
  rank_pending: boolean;
  paper_stamp: import('./paperScore').Stamp | null;
  class_id?: string;
  class_name?: string;
  run_version: string;
  paper_warning?: string;
  run_index: number;
  submission: number;
  sheet_no: number;
  batch_id: string;
  batch_name: string;
  name: string;
  student_name: string;
  mapping: number[];
  total: number;
  correct: number;
  partial: number;
  incorrect: number;
  pending: number;
  score: number;
}

export interface ReviewItem {
  points: number;
  group?: string;
  review_token: string;
  id: string;
  page: number;
  label: string;
  type: string;
  prompt: string;
  expected: string;
  rubric: string;
  verdict: 'correct' | 'incorrect' | 'partial' | 'needs_review';
  is_blank: boolean;
  transcription: string;
  reason: string;
  reviewed: boolean;
  issue: boolean;
  output_issue: boolean;
  position_pending: boolean;
  geometry_review: boolean;
  can_keep_grade?: boolean;
  geometry_note: string;
  symbol?: {box: NormBox; boxes?: NormBox[]; paper: number[]; paths: number[][][]; circle: boolean} | null;
  mark_box: NormBox | null;
  check_style: string;
  reading_summary: string;
  crop_rect: NormBox | null;
  target_box: NormBox | null;
  score: number;
}

export interface ReviewIssueItem extends ReviewItem {
  run_index: number;
  submission: number;
  sheet_no: number;
  paper_name: string;
  student_name: string;
}

export interface JournalCategoryStat {
  category: string;
  total: number;
  pending: number;
  correct: number;
  incorrect: number;
  partial: number;
  blank: number;
}

export interface ReviewState {
  paper_score: import('./paperScore').Rules;
  paper_score_version: string;
  working: boolean;
  runs: ReviewRunSummary[];
  issues: ReviewIssueItem[];
  total_issues: number;
  marks: MarkOptions;
  journal: JournalCategoryStat[];
}

export interface ReviewRunDetail {
  run_index: number;
  submission: number;
  batch_id: string;
  name: string;
  student_name: string;
  sides: number[];
  offsets: Record<string, [number, number]>;
  revision_mismatch: boolean;
  items: ReviewItem[];
}

// ── Step 5: Print, Reports & Learning ──

export interface PrintFaceStatus {
  student_scan?: boolean;
  master_note?: string;
  side: number;
  label: string;
  ready: boolean;
  reason: string;
  count: number;
  offset: [number, number];
  calibration_source: number | null;
  calibration: number[] | null;
}

export interface ProjectStatsItem {
  ordinal: number;
  id: string;
  label: string;
  type: string;
  group?: string;
  page?: number | null;
  choice_counts?: Record<string, number> | null;
  reference_choices?: string[];
  wrong_choices?: Record<string, number>;
  blank?: number;
  correct: number;
  partial: number;
  wrong: number;
  reviewed: number;
  pending: number;
  rate: number | null;
}

export interface ProjectStatsSummary {
  name: string;
  papers: number;
  complete: number;
  pending: number;
  average: number | null;
  mean_rate: number | null;
  max_score: number;
  bands: [number, number][];
  items: ProjectStatsItem[];
}

export interface PrintJobRecord {
  numbers?: string;
  compensated?: boolean;
  id: string;
  batch_id: string;
  side: number;
  mode?: string;
  path: string;
  order: { 输出序号: number; 纸张编号: string; 面: string }[];
  status: string;
  revision: number;
  stale?: boolean;
  stale_reason?: string;
}

export interface PrintState {
  score_mode?: 'score' | 'grade' | '';
  pending_stamps?: number;
  needs_report_background?: boolean;
  printable: number[];
  omitted: number[];
  swapped: number[];
  driver_reversed: boolean;
  batch_id: string;
  batches: { id: string; name: string; duplex: boolean; classroom: { id: string; name: string } | null }[];
  paper: [number, number];
  inset_mm: number;
  printer_name: string;
  printer_ready: boolean;
  position_confirmed: boolean;
  faces: PrintFaceStatus[];
  stats: ProjectStatsSummary | null;
  jobs: PrintJobRecord[];
}

export type CorrectionPaper = 'A4' | '16K';

export interface LearningWrongItem {
  correction_key?: string;
  ordinal?: number;
  is_blank?: boolean;
  date: string;
  assignment_name: string;
  student_name: string;
  question_type: string;
  prompt: string;
  expected: string;
  transcription: string;
  verdict: string;
  error_tag: string;
}

export interface ClassLearningSummary {
  profile?: PersonalProfile | null;
  outdated_batches?: number;
  total_records: number;
  wrong_count: number;
  partial_count: number;
  tag_counts: Record<string, number>;
  trends: {
    date: string;
    assignment: string;
    tag: string;
    wrong: number;
    total: number;
    rate: number;
    change: number | null;
  }[];
  wrong_items: LearningWrongItem[];
}

export interface LearningExample {
  assignment_id: string;
  batch_id: string;
  question_id: string;
  assignment_name: string;
  ordinal: number;
  date: string;
  verdict: string;
  is_blank: boolean;
  prompt: string;
  correction_key?: string;
}

export interface LearningTarget {
  key: string;
  subject: string;
  domain: string;
  skill: string;
  local: boolean;
  status: string;
  latest: string;
  tried: number;
  correct: number;
  partial: number;
  wrong: number;
  blank: number;
  rate: number | null;
  assignments: number;
  examples: LearningExample[];
}

export interface PersonalProfile {
  total: number;
  covered: number;
  unmapped: number;
  blank: number;
  targets: LearningTarget[];
}

export interface LogFileEntry {
  name: string;
  size_bytes: number;
  updated_at: string;
}

export interface LogsSnapshot {
  log_dir: string;
  log_dir_display: string;
  files: LogFileEntry[];
  entries: {
    backend: string[];
    launcher: string[];
  };
}
