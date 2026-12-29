import { useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity,
  AlertTriangle,
  Check,
  Cpu,
  Eye,
  EyeOff,
  KeyRound,
  Layers,
  Loader2,
  Power,
  RefreshCw,
  RotateCcw,
  ShieldCheck,
  Sparkles,
  WifiOff,
} from 'lucide-react';
import { api } from '../api';
import { connectionKey, initialVendor, isSingleRoute, legacyManualDraft, singleCandidates, singleModelRoute, stageModelIds } from '../modelRouting';
import type {
  HubStageConfig,
  HubVendorConfig,
  ModelFields,
  ModelHubConfig,
  ModelProbeResult,
  ProviderCatalogItem,
  ProviderCategory,
  ProviderProtocol,
  RouteSummary,
  RoutingPresetId,
  StageId,
  SystemInfo,
  ThinkingMode,
  VisionPref,
} from '../types';
import { Modal } from './Modal';

interface ModelsModalProps {
  open: boolean;
  info: SystemInfo;
  onClose: () => void;
  onSaved: () => Promise<void>;
  onNotify: (msg: string) => void;
}

const CATEGORY_GROUPS: { key: ProviderCategory; label: string }[] = [
  { key: 'domestic', label: '国内直连' },
  { key: 'global', label: '国际与聚合' },
  { key: 'local', label: '本机服务（回环地址可免 Key）' },
  { key: 'custom', label: '自定义网关' },
];

const PROTOCOL_LABELS: Record<ProviderProtocol, string> = {
  openai: 'OpenAI 兼容',
  gemini: 'Gemini 原生',
  anthropic: 'Claude 原生',
};

export function ModelsModal({ open, info, onClose, onSaved, onNotify }: ModelsModalProps) {
  const [fields, setFields] = useState<ModelFields | null>(null);
  const [hub, setHub] = useState<ModelHubConfig | null>(null);
  const [preview, setPreview] = useState<RouteSummary | null>(null);
  const [tab, setTab] = useState<'quick' | 'stages'>('quick');
  const [selectedVendor, setSelectedVendor] = useState<string>('dashscope');
  const [showSecrets, setShowSecrets] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [probing, setProbing] = useState(false);
  const [probeResults, setProbeResults] = useState<Record<string, ModelProbeResult>>({});
  const [discovering, setDiscovering] = useState(false);
  const [discoveredModels, setDiscoveredModels] = useState<Record<string, string[]>>({});
  const [discoverNotes, setDiscoverNotes] = useState<Record<string, { text: string; warn: boolean }>>({});
  const previewSeq = useRef(0);
  const vendorEdits = useRef<Record<string, symbol>>({});
  const [keyReset, setKeyReset] = useState<Record<string, boolean>>({});

  const catalogMap = useMemo(() => {
    const map = new Map<string, ProviderCatalogItem>();
    for (const item of info.provider_catalog || []) {
      map.set(item.id, item);
    }
    return map;
  }, [info.provider_catalog]);

  useEffect(() => {
    if (!open) return;
    let active = true;
    setShowSecrets(false);
    setFields(null);
    setHub(null);
    setPreview(null);
    setError(null);
    setProbeResults({});
    setDiscoveredModels({});
    setDiscoverNotes({});
    vendorEdits.current = {};
    setKeyReset({});
    api
      .getModelSettings()
      .then((res) => {
        if (!active) return;
        setFields(res.fields);
        setHub(res.hub);
        setPreview(res.route_summary);
        setSelectedVendor(initialVendor(res.hub, res.route_summary));
        setTab(res.configured && res.hub.preset === 'custom_stages' ? 'stages' : 'quick');
        if (res.error) setError(res.error);
      })
      .catch((e) => { if (active) setError((e as Error).message); });
    return () => { active = false; previewSeq.current++; };
  }, [open]);

  // Single-source-of-truth route preview computed by Python backend
  useEffect(() => {
    if (!open || !fields || !hub) return;
    const seq = ++previewSeq.current;
    const timer = window.setTimeout(() => {
      api
        .previewModelSettings(fields, hub)
        .then((res) => {
          if (previewSeq.current === seq) {
            setPreview(res);
          }
        })
        .catch(() => {
          // Keep last valid preview if intermediate typing has transient error
        });
    }, 60);
    return () => window.clearTimeout(timer);
  }, [open, fields, hub]);

  const readySet = useMemo(() => new Set(preview?.ready_vendors || []), [preview]);

  function patchField<K extends keyof ModelFields>(key: K, value: ModelFields[K]) {
    setFields((prev) => (prev ? { ...prev, [key]: value } : prev));
  }

  function patchVendor(vendorId: string, patch: Partial<HubVendorConfig>) {
    vendorEdits.current[vendorId] = Symbol();
    const current = hub?.vendors[vendorId];
    if (patch.key !== undefined || (current?.key && !connectionKey(current, patch))) {
      setKeyReset(prev => ({ ...prev, [vendorId]: patch.key === undefined }));
    }
    if ('url' in patch || 'key' in patch || 'protocol' in patch) {
      setDiscoveredModels((prev) => ({ ...prev, [vendorId]: [] }));
    }
    setDiscoverNotes((prev) => {
      if (!(vendorId in prev)) return prev;
      const next = { ...prev };
      delete next[vendorId];
      return next;
    });
    setProbeResults((prev) => {
      if (!(vendorId in prev)) return prev;
      const next = { ...prev };
      delete next[vendorId];
      return next;
    });
    setHub((prev) => {
      if (!prev) return prev;
      const spec = catalogMap.get(vendorId);
      const cur = prev.vendors[vendorId] || {
        url: spec?.default_url || '',
        key: '',
        model: '',
        protocol: spec?.protocol || 'openai',
        enabled: Boolean(spec?.requires_key ?? true),
        vision: 'auto' as VisionPref,
      };
      const isLocalKeyless = Boolean(spec && !spec.requires_key);
      const nextVendorCfg: HubVendorConfig = {
        ...cur,
        ...patch,
        key: connectionKey(cur, patch),
        enabled:
          patch.enabled !== undefined
            ? patch.enabled
            : isLocalKeyless
              ? Boolean(cur.enabled)
              : true,
      };
      const nextVendors = {
        ...prev.vendors,
        [vendorId]: nextVendorCfg,
      };
      let nextActive = prev.active_vendor;
      if (
        prev.active_vendor !== vendorId &&
        !readySet.has(prev.active_vendor) &&
        nextVendorCfg.enabled &&
        nextVendorCfg.vision !== 'no'
      ) {
        nextActive = vendorId;
      }
      return {
        ...prev,
        enabled: true,
        active_vendor: nextActive,
        vendors: nextVendors,
      };
    });
  }

  function handleSelectVendor(vendorId: string) {
    setSelectedVendor(vendorId);
    setError(null);
  }

  function patchStage(stageId: StageId, patch: Partial<HubStageConfig>) {
    setHub((prev) => {
      if (!prev) return prev;
      const cur = prev.stages[stageId] || {
        vendor: 'inherit',
        model: '',
        thinking: 'off' as ThinkingMode,
        vision: 'auto' as VisionPref,
      };
      const nextStage = { ...cur, ...patch };
      const nextVendors = { ...prev.vendors };
      if (patch.vendor && patch.vendor !== cur.vendor) {
        if (patch.vendor in nextVendors) {
          nextVendors[patch.vendor] = { ...nextVendors[patch.vendor], enabled: true };
        }
        if (patch.model === undefined) {
          if (patch.vendor === 'inherit' || patch.vendor === 'disabled') {
            nextStage.model = '';
          } else {
            const spec = catalogMap.get(patch.vendor);
            const vModel = prev.vendors[patch.vendor]?.model || '';
            const reqVision = stageId !== 'judge';
            const candidate = spec?.models.find((m) => !reqVision || m.vision)?.id || '';
            const vSpec = spec?.models.find((m) => m.id === vModel);
            nextStage.model = vModel && (!reqVision || vSpec?.vision !== false) ? vModel : candidate || vModel;
          }
        }
      }
      return {
        ...prev,
        enabled: true,
        preset: 'custom_stages',
        analyze_override: stageId === 'analyze' ? undefined : prev.analyze_override,
        vendors: nextVendors,
        stages: {
          ...prev.stages,
          [stageId]: nextStage,
        },
      };
    });
  }

  async function handleProbeCurrentVendor() {
    if (!hub) return;
    const vcfg = hub.vendors[selectedVendor];
    if (!vcfg) return;
    const revision = (vendorEdits.current[selectedVendor] ??= Symbol());
    setProbing(true);
    setError(null);
    try {
      const res = await api.probeModel({
        vendor_id: selectedVendor,
        url: vcfg.url,
        key: vcfg.key,
        model: vcfg.model,
        protocol: vcfg.protocol,
        vision: vcfg.vision,
      });
      if (revision !== vendorEdits.current[selectedVendor]) return;
      setProbeResults((prev) => ({ ...prev, [selectedVendor]: res }));
    } catch (e) {
      if (revision !== vendorEdits.current[selectedVendor]) return;
      setProbeResults((prev) => ({
        ...prev,
        [selectedVendor]: {
          ok: false,
          vision_tested: false,
          latency_ms: 0,
          message: (e as Error).message,
        },
      }));
    } finally {
      setProbing(false);
    }
  }

  async function handleDiscoverModels() {
    if (!hub) return;
    const vcfg = hub.vendors[selectedVendor];
    if (!vcfg) return;
    const revision = (vendorEdits.current[selectedVendor] ??= Symbol());
    setDiscovering(true);
    setError(null);
    try {
      const res = await api.discoverModels({
        vendor_id: selectedVendor,
        url: vcfg.url,
        key: vcfg.key,
        protocol: vcfg.protocol,
        model: vcfg.model,
      });
      if (revision !== vendorEdits.current[selectedVendor]) return;
      setDiscoveredModels((prev) => ({ ...prev, [selectedVendor]: res.models }));
      if (!vcfg.model.trim() && res.models.length === 1) {
        patchVendor(selectedVendor, { model: res.models[0] });
      }
      if (res.warning) {
        setDiscoverNotes((prev) => ({
          ...prev,
          [selectedVendor]: { text: `已拉取 ${res.count} 个模型 · ${res.warning}`, warn: true },
        }));
      } else {
        setDiscoverNotes((prev) => ({
          ...prev,
          [selectedVendor]: {
            text: res.count > 0
              ? `已拉取 ${res.count} 个可用模型${res.current_model_available ? '，包含当前模型' : res.count > 1 ? '，请从列表选择模型' : ''}`
              : '接口未返回模型列表，请直接手动填写',
            warn: false,
          },
        }));
      }
    } catch (e) {
      if (revision !== vendorEdits.current[selectedVendor]) return;
      setDiscoveredModels((prev) => ({ ...prev, [selectedVendor]: [] }));
      setDiscoverNotes((prev) => ({
        ...prev,
        [selectedVendor]: { text: (e as Error).message, warn: true },
      }));
    } finally {
      setDiscovering(false);
    }
  }

  async function handleSave() {
    if (!fields || !hub) return;
    setSaving(true);
    setError(null);
    try {
      const check = await api.previewModelSettings(fields, hub);
      setPreview(check);
      if (!check.configured && singleCandidates(hub, check).length &&
          !window.confirm('当前分工仍缺模型，保存后不能直接批改。要仅保存设置吗？取消可返回选择“仅用此模型”。')) {
        setTab('quick');
        setSelectedVendor(initialVendor(hub, check));
        setError('请选择“仅用此模型”，或补齐分工后保存。');
        return;
      }
      // Pass hub.enabled faithfully so editing ONLY token/timeout/parallel limits on legacy configs preserves legacy routing (P1-6).
      const saved = await api.saveModelSettings(fields, hub);
      await onSaved();
      onNotify(saved.error ? `已保存新配置。${saved.error}` : saved.configured
        ? '已加密保存模型连接与路由配置' : '已保存设置，模型连接仍需补全。');
      onClose();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSaving(false);
    }
  }

  const securityNote =
    info.platform === 'macos'
      ? '所有厂商密钥均由当前 macOS 登录钥匙串加密存储，磁盘配置文件不落明文。'
      : '所有厂商密钥均由当前 Windows 账户 DPAPI 加密存储，磁盘配置文件不落明文。';

  const currentSpec = catalogMap.get(selectedVendor);
  const currentVendorCfg = hub?.vendors[selectedVendor];
  const currentProbe = probeResults[selectedVendor];
  const currentDiscovered = discoveredModels[selectedVendor] || [];
  const currentDiscoverNote = discoverNotes[selectedVendor];

  const curatedIds = new Set((currentSpec?.models || []).map((m) => m.id));
  const extraDiscovered = currentDiscovered.filter((id) => !curatedIds.has(id));
  const modelInDropdown =
    Boolean(currentVendorCfg?.model) &&
    (curatedIds.has(currentVendorCfg!.model) || extraDiscovered.includes(currentVendorCfg!.model));

  const currentIsTextOnly = currentVendorCfg?.model.trim() && preview?.vendor_vision
    ? !preview.vendor_vision[selectedVendor]
    : currentVendorCfg?.vision === 'no';

  const judgeMountedToSelected =
    hub?.preset === 'custom_stages' && hub.stages.judge?.vendor === selectedVendor;
  const canUseOnly = hub && preview && singleCandidates(hub, preview).includes(selectedVendor);
  const isOnly = hub && isSingleRoute(hub, selectedVendor);
  const showShortcut = currentSpec && tab === 'quick' && canUseOnly && !isOnly;
  const legacyDraft = hub && fields && legacyManualDraft(hub, fields);

  return (
    <Modal
      open={open}
      title="AI 模型中心与工序路由"
      subtitle={securityNote}
      widthClass="max-w-4xl"
      onClose={() => { if (!saving) onClose(); }}
      footer={
        <div className="flex w-full flex-wrap items-center justify-between gap-2">
          <div className="min-w-0 flex-1 basis-44 text-xs text-slate-600">
            {error ? <span role="alert" className="break-words text-red-700">{error}</span>
              : showShortcut ? <span>仅用{currentSpec.short_name}将统一拆题和批改，关闭独立复核。保存后生效。</span>
              : isOnly && preview?.configured ? <span>拆题和批改均使用{currentSpec?.short_name}，保存后生效。</span>
              : <span><ShieldCheck className="mr-1 inline h-4 w-4 text-teal-600" />保存不发起模型请求。</span>}
          </div>
          <div className="ml-auto flex flex-wrap items-center justify-end gap-2">
            {showShortcut && <button type="button" disabled={saving}
              className="rounded-lg border border-teal-600 px-2.5 py-1.5 text-sm font-medium text-teal-800"
              onClick={() => {
                setError(null);
                setHub(prev => prev && singleModelRoute(prev, selectedVendor));
              }}>仅用此模型</button>}
            <button
              type="button"
              disabled={saving}
              onClick={onClose}
              className="rounded-lg border border-slate-300 bg-white px-4 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50"
            >
              取消
            </button>
            <button
              type="button"
              disabled={!fields || !hub || saving}
              onClick={() => void handleSave()}
              className="rounded-lg bg-[#0D9488] px-4 py-1.5 text-sm font-medium text-white hover:bg-[#0F766E] disabled:opacity-50"
            >
              {saving ? '保存中…' : '加密保存配置'}
            </button>
          </div>
        </div>
      }
    >
      {!fields || !hub || !preview ? (
        <div className="py-14 text-center text-sm text-slate-400">正在读取本机模型中心配置…</div>
      ) : (
        <div className="space-y-4">
          {/* Live Route Summary Banner (Single-source-of-truth from backend) */}
          <div className="rounded-xl border border-slate-200 bg-slate-50/80 px-4 py-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-2">
                <span
                  className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-medium ${
                    preview.configured
                      ? 'bg-teal-100/80 text-teal-800'
                      : 'bg-amber-100/80 text-amber-800'
                  }`}
                >
                  <span
                    className={`h-1.5 w-1.5 rounded-full ${
                      preview.configured ? 'bg-teal-600' : 'bg-amber-500'
                    }`}
                  />
                  {preview.configured ? '当前分工已配置' : singleCandidates(hub,preview).length ? '已有连接，请选择实际使用的模型' : '请补全连接并选择读图模型'}
                </span>
                {preview.heterogeneous && (
                  <span className="inline-flex items-center gap-1 rounded-full bg-indigo-50 px-2.5 py-0.5 text-xs font-medium text-indigo-700">
                    <Sparkles className="h-3 w-3" />
                    跨家族异构双盲复核
                  </span>
                )}
                {preview.local_only && (
                  <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2.5 py-0.5 text-xs font-medium text-emerald-700">
                    <WifiOff className="h-3 w-3" />
                    已选本机接口
                  </span>
                )}
                {!hub.enabled && (
                  <span className="rounded-full bg-slate-200/80 px-2.5 py-0.5 text-[11px] font-medium text-slate-700">
                    兼容保留旧版路由
                  </span>
                )}
                <span className="text-xs text-slate-400">
                  已填连接 {preview.ready_vendors.length} 家
                </span>
              </div>

              <button
                type="button"
                onClick={() => setShowSecrets((v) => !v)}
                className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs font-medium text-slate-600 hover:bg-slate-200/60"
              >
                {showSecrets ? <EyeOff className="h-3.5 w-3.5" /> : <Eye className="h-3.5 w-3.5" />}
                {showSecrets ? '隐藏密钥' : '显示密钥'}
              </button>
            </div>

            {hub.analyze_override && <p className="mt-2 text-xs text-teal-800">
              第 1 步已单独指定拆题模型。
              <button type="button" className="underline" onClick={() => setHub({ ...hub, analyze_override: undefined })}>
                恢复跟随设置
              </button>
            </p>}
            <div className="mt-2.5 grid grid-cols-1 gap-1.5 border-t border-slate-200/80 pt-2 text-xs text-slate-600 md:grid-cols-3">
              <div className="truncate" title={preview.analyze_label}>
                <span className="font-medium text-slate-400">拆题：</span>
                <span className="font-medium text-slate-800">{preview.analyze_label || '—'}</span>
              </div>
              <div className="truncate" title={preview.fast_label}>
                <span className="font-medium text-slate-400">快速批改：</span>
                <span className="font-medium text-slate-800">{preview.fast_label || '—'}</span>
              </div>
              <div className="truncate" title={preview.precise_label}>
                <span className="font-medium text-slate-400">精确批改：</span>
                <span className="font-medium text-slate-800">{preview.precise_label || '—'}</span>
              </div>
            </div>

            {preview.warnings && preview.warnings.length > 0 && (
              <details open={preview.warnings.length === 1 || preview.configured}
                className="mt-2 space-y-1 border-t border-amber-200/70 pt-2">
                <summary className="cursor-pointer text-xs text-amber-900">
                  {preview.configured ? '模型提醒' : '查看当前分工缺少的配置'}（{preview.warnings.length}）
                </summary>
                {preview.warnings.map((w) => (
                  <div key={w} className="flex items-start gap-1.5 text-[11px] text-amber-800">
                    <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-600" />
                    <span>{w}</span>
                  </div>
                ))}
              </details>
            )}
          </div>

          {/* Layer Switcher Tabs */}
          <div className="flex flex-wrap items-center justify-between gap-1 border-b border-slate-200">
            <div className="flex flex-wrap gap-1">
              <button
                type="button"
                onClick={() => setTab('quick')}
                className={`inline-flex items-center gap-1.5 border-b-2 px-3.5 py-2 text-sm font-medium transition ${
                  tab === 'quick'
                    ? 'border-[#0D9488] text-[#0F766E]'
                    : 'border-transparent text-slate-500 hover:text-slate-800'
                }`}
              >
                <Cpu className="h-4 w-4" />
                快速接入与路由策略
              </button>
              <button
                type="button"
                onClick={() => setTab('stages')}
                className={`inline-flex items-center gap-1.5 border-b-2 px-3.5 py-2 text-sm font-medium transition ${
                  tab === 'stages'
                    ? 'border-[#0D9488] text-[#0F766E]'
                    : 'border-transparent text-slate-500 hover:text-slate-800'
                }`}
              >
                <Layers className="h-4 w-4" />
                四槽位工序编排与限额
                {hub.preset === 'custom_stages' && (
                  <span className="rounded-full bg-teal-50 px-1.5 py-0.5 text-[10px] font-semibold text-teal-700">
                    已启用
                  </span>
                )}
              </button>
            </div>
          </div>

          {tab === 'quick' ? (
            <div className="space-y-4">
              {/* Two-column Vendor Directory + Editor */}
              <div className="flex flex-wrap items-center gap-2 text-xs">
                <span className="text-slate-600">不用百炼也可以接入</span>
                {['custom','ollama'].filter(id => catalogMap.has(id)).map(id =>
                  <button type="button" key={id} onClick={() => handleSelectVendor(id)}
                    className="rounded-md border border-teal-300 bg-teal-50 px-2 py-1 text-teal-900">
                    {id === 'custom' ? '自定义 OpenAI 兼容' : '本机 Ollama'}
                  </button>)}
                {legacyDraft && <button type="button" className="rounded-md border border-teal-300 bg-teal-50 px-2 py-1 text-teal-900"
                  onClick={() => {
                    handleSelectVendor('custom');
                    patchVendor('custom', legacyDraft);
                  }}>载入旧版手动连接</button>}
              </div>
              <div className="grid grid-cols-12 gap-3">
                {/* Left Vendor List */}
                <div className="col-span-12 max-h-32 space-y-3 overflow-y-auto rounded-xl border border-slate-200 bg-slate-50/60 p-2.5 sm:col-span-4 sm:max-h-[395px]">
                  {CATEGORY_GROUPS.map((group) => {
                    const vendors = (info.provider_catalog || []).filter((v) => v.category === group.key);
                    if (!vendors.length) return null;
                    return (
                      <div key={group.key}>
                        <div className="px-2 pb-1 text-[11px] font-semibold tracking-wide text-slate-400">
                          {group.label}
                        </div>
                        <div className="space-y-0.5">
                          {vendors.map((v) => {
                            const ready = readySet.has(v.id);
                            const isSelected = selectedVendor === v.id;
                            const isPrimary = hub.active_vendor === v.id;
                            const isSecondary =
                              hub.preset === 'cross_family' && preview.effective_secondary === v.id;
                            return (
                              <button
                                key={v.id}
                                type="button"
                                onClick={() => handleSelectVendor(v.id)}
                                className={`flex w-full items-center justify-between rounded-lg px-2.5 py-1.5 text-left text-xs transition ${
                                  isSelected
                                    ? 'bg-[#0E232B] font-medium text-white shadow-2xs'
                                    : 'text-slate-700 hover:bg-slate-200/60'
                                }`}
                              >
                                <span className="flex min-w-0 items-center gap-2 truncate">
                                  <span
                                    className={`h-2 w-2 shrink-0 rounded-full ${
                                      ready
                                        ? 'bg-emerald-400'
                                        : isSelected
                                          ? 'bg-slate-500'
                                          : 'bg-slate-300'
                                    }`}
                                  />
                                  <span className="truncate">{v.short_name}</span>
                                </span>
                                <span className="ml-1 flex shrink-0 items-center gap-1">
                                  {isPrimary && (
                                    <span
                                      className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                                        isSelected
                                          ? 'bg-teal-500/30 text-teal-200'
                                          : 'bg-teal-100 text-teal-800'
                                      }`}
                                    >
                                      主力
                                    </span>
                                  )}
                                  {isSecondary && (
                                    <span
                                      className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                                        isSelected
                                          ? 'bg-indigo-400/30 text-indigo-200'
                                          : 'bg-indigo-100 text-indigo-700'
                                      }`}
                                    >
                                      复核
                                    </span>
                                  )}
                                </span>
                              </button>
                            );
                          })}
                        </div>
                      </div>
                    );
                  })}
                </div>

                {/* Right Vendor Detail Panel */}
                {currentSpec && currentVendorCfg && (
                  <div className="col-span-12 flex min-w-0 flex-col justify-between rounded-xl border border-slate-200 bg-white p-3 sm:col-span-8">
                    <div className="space-y-3.5">
                      <div className="flex flex-wrap items-start justify-between gap-2 border-b border-slate-100 pb-3">
                        <div>
                          <div className="flex flex-wrap items-center gap-2">
                            <h3 className="text-sm font-semibold text-slate-900">{currentSpec.name}</h3>
                            <span className="rounded-md bg-slate-100 px-2 py-0.5 text-[11px] font-medium text-slate-600">
                              {PROTOCOL_LABELS[currentVendorCfg.protocol]}
                            </span>
                          </div>
                          <p className="mt-1 text-xs text-slate-600">
                            {currentSpec.id === 'ollama'
                              ? '先启动本机 Ollama，启用后填写已安装的视觉模型完整 ID（含标签）。只连接回环地址时可免 Key。请确认模型不会转发到云端。'
                              : currentSpec.category === 'custom' && currentVendorCfg.protocol === 'openai'
                                ? '填写服务地址、该服务的 Key 和视觉模型 ID。选择“仅用此模型”并保存，无需百炼。'
                                : currentSpec.description}
                          </p>
                        </div>

                        <div className="flex flex-wrap items-center gap-1.5">
                          {!currentSpec.requires_key && (
                            <button
                              type="button"
                              onClick={() =>
                                patchVendor(currentSpec.id, {
                                  enabled: !currentVendorCfg.enabled,
                                })
                              }
                              className={`inline-flex items-center gap-1 rounded-lg border px-2.5 py-1 text-xs font-medium transition ${
                                currentVendorCfg.enabled
                                  ? 'border-emerald-300 bg-emerald-50 text-emerald-800'
                                  : 'border-slate-300 bg-white text-slate-600 hover:bg-slate-50'
                              }`}
                            >
                              <Power className="h-3 w-3" />
                              {currentVendorCfg.enabled ? '本机服务已启用' : '启用此本机服务'}
                            </button>
                          )}

                          {currentIsTextOnly ? (
                            <button
                              type="button"
                              onClick={() => {
                                setHub((prev) =>
                                  prev
                                    ? {
                                        ...prev,
                                        enabled: true,
                                        preset: 'custom_stages',
                                        vendors: {
                                          ...prev.vendors,
                                          [currentSpec.id]: {
                                            ...prev.vendors[currentSpec.id],
                                            enabled: true,
                                          },
                                        },
                                        stages: {
                                          ...prev.stages,
                                          judge: {
                                            vendor: currentSpec.id,
                                            model: currentVendorCfg.model,
                                            thinking: 'low',
                                            vision: currentVendorCfg.vision || 'auto',
                                          },
                                        },
                                      }
                                    : prev,
                                );
                              }}
                              className={`inline-flex items-center gap-1 rounded-lg px-2.5 py-1 text-xs font-medium transition ${
                                judgeMountedToSelected
                                  ? 'bg-emerald-50 text-emerald-700'
                                  : 'border border-teal-300 bg-teal-50 text-teal-800 hover:bg-teal-100'
                              }`}
                            >
                              {judgeMountedToSelected && <Check className="h-3.5 w-3.5" />}
                              {judgeMountedToSelected ? '已挂载至第 ④ 语义判分槽位' : '挂载至第 ④ 主观题判分'}
                            </button>
                          ) : hub.active_vendor === currentSpec.id ? (
                            <span className="inline-flex items-center gap-1 rounded-lg bg-teal-50 px-2.5 py-1 text-xs font-semibold text-teal-700">
                              <Check className="h-3.5 w-3.5" />
                              当前主力视觉厂商
                            </span>
                          ) : (
                            <>
                              <button
                                type="button"
                                onClick={() =>
                                  setHub((prev) =>
                                    prev
                                      ? {
                                          ...prev,
                                          enabled: true,
                                          active_vendor: currentSpec.id,
                                          vendors: {
                                            ...prev.vendors,
                                            [currentSpec.id]: {
                                              ...prev.vendors[currentSpec.id],
                                              enabled: true,
                                            },
                                          },
                                        }
                                      : prev,
                                  )
                                }
                                className="rounded-lg border border-teal-300 bg-teal-50 px-2.5 py-1 text-xs font-medium text-teal-800 hover:bg-teal-100"
                              >
                                设为主力厂商
                              </button>
                              <button
                                type="button"
                                onClick={() =>
                                  setHub((prev) =>
                                    prev
                                      ? {
                                          ...prev,
                                          enabled: true,
                                          preset: 'cross_family',
                                          secondary_vendor: currentSpec.id,
                                          vendors: {
                                            ...prev.vendors,
                                            [currentSpec.id]: {
                                              ...prev.vendors[currentSpec.id],
                                              enabled: true,
                                            },
                                          },
                                        }
                                      : prev,
                                  )
                                }
                                className="rounded-lg border border-indigo-200 bg-indigo-50 px-2.5 py-1 text-xs font-medium text-indigo-700 hover:bg-indigo-100"
                              >
                                设为异构复核副厂商
                              </button>
                            </>
                          )}
                        </div>
                      </div>

                      <div className="grid grid-cols-2 gap-2.5">
                        {currentSpec.category === 'custom' ? (
                          <div>
                            <label className="mb-1 block text-xs font-medium text-slate-700">接口协议类型</label>
                            <select
                              value={currentVendorCfg.protocol}
                              onChange={(e) =>
                                patchVendor(currentSpec.id, {
                                  protocol: e.target.value as ProviderProtocol,
                                })
                              }
                              className="w-full rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs outline-none focus:border-teal-500"
                            >
                              <option value="openai">OpenAI 兼容（/chat/completions）</option>
                              <option value="gemini">Google Gemini 原生（:generateContent）</option>
                              <option value="anthropic">Anthropic Claude 原生（/messages）</option>
                            </select>
                          </div>
                        ) : (
                          <div>
                            <label className="mb-1 block text-xs font-medium text-slate-700">协议模式</label>
                            <input
                              type="text"
                              disabled
                              value={PROTOCOL_LABELS[currentVendorCfg.protocol]}
                              className="w-full rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1.5 text-xs text-slate-500"
                            />
                          </div>
                        )}
                        <div>
                          <label className="mb-1 block text-xs font-medium text-slate-700">模型模态能力</label>
                          <select
                            value={currentVendorCfg.vision || 'auto'}
                            onChange={(e) =>
                              patchVendor(currentSpec.id, {
                                vision: e.target.value as VisionPref,
                              })
                            }
                            className="w-full rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs outline-none focus:border-teal-500"
                          >
                            <option value="auto">按模型名自动判断</option>
                            <option value="yes">视觉多模态（支持收图）</option>
                            <option value="no">纯文本模型（仅第 ④ 槽位判分）</option>
                          </select>
                        </div>
                      </div>

                      {/* Base URL */}
                      <div>
                        <div className="mb-1 flex items-center justify-between">
                          <label className="text-xs font-medium text-slate-700">接口地址（Base URL）</label>
                          {currentSpec.default_url &&
                            currentSpec.default_url !== 'https://' &&
                            currentVendorCfg.url !== currentSpec.default_url && (
                              <button
                                type="button"
                                onClick={() =>
                                  patchVendor(currentSpec.id, { url: currentSpec.default_url })
                                }
                                className="inline-flex items-center gap-1 text-[11px] text-teal-700 hover:underline"
                              >
                                <RotateCcw className="h-3 w-3" />
                                恢复默认地址
                              </button>
                            )}
                        </div>
                        <input
                          type="text"
                          value={currentVendorCfg.url}
                          onChange={(e) => patchVendor(currentSpec.id, { url: e.target.value })}
                          placeholder={currentSpec.category === 'custom' ? 'https://api.example.com/v1' : currentSpec.default_url}
                          className="w-full rounded-lg border border-slate-200 px-3 py-1.5 font-mono text-xs outline-none focus:border-teal-500"
                        />
                        {keyReset[currentSpec.id] && (
                          <p role="status" className="mt-1 text-xs text-amber-800">
                            服务地址已更换，草稿已清空旧密钥。请填写新服务的密钥，或取消以保留原配置。
                          </p>
                        )}
                        {currentSpec.category === 'custom' && (
                          <p className="mt-1 text-[11px] text-slate-500">
                            {currentVendorCfg.protocol === 'openai'
                              ? '例如 https://api.example.com/v1，使用 /chat/completions。兼容网关需填写 Key，免密本机服务请选择专用入口。'
                              : '有专用路径时请填写完整接口地址。'}
                          </p>
                        )}
                      </div>

                      {/* API Key */}
                      <div>
                        <label className="mb-1 flex items-center gap-1.5 text-xs font-medium text-slate-700">
                          <KeyRound className="h-3.5 w-3.5 text-slate-400" />
                          {currentSpec.requires_key
                            ? 'API Key（支持换行填写多 Key 并发轮换）'
                            : 'API Key（本机 127.0.0.1 免填密钥）'}
                        </label>
                        {showSecrets ? (
                          <textarea
                            rows={2}
                            value={currentVendorCfg.key}
                            onChange={(e) => patchVendor(currentSpec.id, { key: e.target.value })}
                            placeholder={
                              currentSpec.requires_key
                                ? '填写密钥（多个 Key 用换行或逗号分隔）'
                                : '本机回环地址默认免密钥；若网关启用了鉴权可在此填写'
                            }
                            className="w-full rounded-lg border border-slate-200 px-3 py-1.5 font-mono text-xs outline-none focus:border-teal-500"
                          />
                        ) : (
                          <input
                            type="password"
                            value={currentVendorCfg.key}
                            onChange={(e) => patchVendor(currentSpec.id, { key: e.target.value })}
                            placeholder={
                              currentSpec.requires_key
                                ? '••••••••••••••••'
                                : '本机 127.0.0.1 免填密钥'
                            }
                            className="w-full rounded-lg border border-slate-200 px-3 py-1.5 font-mono text-xs outline-none focus:border-teal-500"
                          />
                        )}
                      </div>

                      {/* Model Selector + Free Input + Discover */}
                      <div>
                        <div className="mb-1 flex items-center justify-between">
                          <label className="text-xs font-medium text-slate-700">
                            默认模型 ID
                            {currentSpec.id === 'volcengine' && (
                              <span className="ml-1.5 font-normal text-slate-400">
                                （支持模型名或 ep-... 推理接入点）
                              </span>
                            )}
                          </label>
                          <button
                            type="button"
                            disabled={discovering}
                            onClick={() => void handleDiscoverModels()}
                            className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-slate-50 px-2 py-0.5 text-[11px] font-medium text-slate-700 hover:bg-slate-100 disabled:opacity-50"
                          >
                            <RefreshCw className={`h-3 w-3 ${discovering ? 'animate-spin' : ''}`} />
                            {discovering ? '正在拉取…' : '拉取并核对可用模型'}
                          </button>
                        </div>

                        {(currentSpec.models.length > 0 || extraDiscovered.length > 0) && (
                          <select
                            value={modelInDropdown ? currentVendorCfg.model : '__custom__'}
                            onChange={(e) => {
                              if (e.target.value !== '__custom__') {
                                patchVendor(currentSpec.id, { model: e.target.value });
                              }
                            }}
                            className="mb-1.5 w-full rounded-lg border border-slate-200 bg-slate-50/70 px-3 py-1.5 text-xs text-slate-800 outline-none focus:border-teal-500"
                          >
                            {currentSpec.models.length > 0 && (
                              <optgroup label="官方现役推荐模型">
                                {currentSpec.models.map((m) => (
                                  <option key={m.id} value={m.id}>
                                    {m.vision ? '[视觉] ' : '[纯文本] '}
                                    {m.label} ({m.id})
                                  </option>
                                ))}
                              </optgroup>
                            )}
                            {extraDiscovered.length > 0 && (
                              <optgroup label="从接口实时拉取的模型">
                                {extraDiscovered.map((mid) => (
                                  <option key={mid} value={mid}>
                                    {mid}
                                  </option>
                                ))}
                              </optgroup>
                            )}
                            <option value="__custom__">
                              {!modelInDropdown && currentVendorCfg.model
                                ? `自定义模型 ID：${currentVendorCfg.model}`
                                : '手动输入自定义模型 ID…'}
                            </option>
                          </select>
                        )}

                        <input
                          type="text"
                          value={currentVendorCfg.model}
                          onChange={(e) => patchVendor(currentSpec.id, { model: e.target.value })}
                          placeholder="输入或上方选择模型 ID（如 qwen3.8-flash、gemini-3.5-flash、qwen2.5vl:7b）"
                          className="w-full rounded-lg border border-slate-200 px-3 py-1.5 font-mono text-xs outline-none focus:border-teal-500"
                        />

                        {currentDiscoverNote && (
                          <p
                            className={`mt-1 text-[11px] ${
                              currentDiscoverNote.warn ? 'font-medium text-amber-700' : 'text-slate-500'
                            }`}
                          >
                            {currentDiscoverNote.text}
                          </p>
                        )}
                        {currentIsTextOnly && <p className="mt-2 text-xs text-amber-800">
                          纯文本模型不能读图，无法单独完成拆题和批改。
                        </p>}
                      </div>
                    </div>

                    {/* Self-Test Action Bar */}
                    <div className="mt-3.5 flex flex-wrap items-center justify-between gap-2 border-t border-slate-100 pt-3">
                      <button
                        type="button"
                        disabled={probing}
                        onClick={() => void handleProbeCurrentVendor()}
                        className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                      >
                        {probing ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin text-teal-600" />
                        ) : (
                          <Activity className="h-3.5 w-3.5 text-teal-600" />
                        )}
                        {probing
                          ? '正在测试连接与识图…'
                          : currentIsTextOnly
                            ? '测试连接与 JSON 判分'
                            : '测试连接与 5 位数字读图'}
                      </button>

                      {currentProbe && (
                        <span
                          className={`rounded-lg px-2.5 py-1 text-xs font-medium ${
                            currentProbe.ok
                              ? 'bg-emerald-50 text-emerald-700'
                              : 'bg-red-50 text-red-700'
                          }`}
                        >
                          {currentProbe.ok ? '✓ ' : '✕ '}
                          {currentProbe.message}
                        </span>
                      )}
                    </div>
                  </div>
                )}
              </div>

              {/* Routing Preset Cards */}
              <div>
                <div className="mb-2 flex items-center justify-between">
                  <span className="text-xs font-semibold text-slate-700">工序路由策略</span>
                  <span className="text-[11px] text-slate-400">
                    批改引擎将按「拆题 → 初读 → 交叉复核 → 主观题终审」自动调度
                  </span>
                </div>
                <div className="grid grid-cols-1 gap-2.5 md:grid-cols-2">
                  {(info.routing_presets || []).map((preset) => {
                    const active = hub.preset === preset.id;
                    return (
                      <div
                        key={preset.id}
                        onClick={() => {
                          setHub((prev) =>
                            prev
                              ? { ...prev, enabled: true, preset: preset.id as RoutingPresetId, analyze_override: undefined }
                              : prev,
                          );
                          if (preset.id === 'custom_stages') {
                            setTab('stages');
                          }
                        }}
                        className={`cursor-pointer rounded-xl border p-3 transition ${
                          active
                            ? 'border-[#0D9488] bg-teal-50/50 shadow-2xs'
                            : 'border-slate-200 bg-white hover:border-slate-300'
                        }`}
                      >
                        <div className="flex items-center justify-between">
                          <span className="text-xs font-semibold text-slate-900">{preset.name}</span>
                          <span
                            className={`h-3.5 w-3.5 rounded-full border ${
                              active
                                ? 'border-[#0D9488] bg-[#0D9488]'
                                : 'border-slate-300 bg-white'
                            }`}
                          />
                        </div>
                        <p className="mt-1 text-[11px] leading-relaxed text-slate-500">
                          {preset.description}
                        </p>

                        {preset.id === 'cross_family' && active && (
                          <div
                            className="mt-2.5 border-t border-teal-200/70 pt-2"
                            onClick={(e) => e.stopPropagation()}
                          >
                            <label className="mb-1 block text-[11px] font-medium text-teal-900">
                              异构交叉复核副厂商（与主力厂商交叉验证）：
                            </label>
                            <select
                              value={hub.secondary_vendor}
                              onChange={(e) => {
                                const sec = e.target.value;
                                setHub((prev) => {
                                  if (!prev) return prev;
                                  const nextVendors = { ...prev.vendors };
                                  if (sec && sec in nextVendors) {
                                    nextVendors[sec] = { ...nextVendors[sec], enabled: true };
                                  }
                                  return {
                                    ...prev,
                                    enabled: true,
                                    secondary_vendor: sec,
                                    vendors: nextVendors,
                                  };
                                });
                              }}
                              className="w-full rounded-lg border border-teal-300 bg-white px-2.5 py-1 text-xs text-slate-800 outline-none"
                            >
                              <option value="">自动挑选已启用且不同模型家族的第二家视觉厂商</option>
                              {(info.provider_catalog || [])
                                .filter((v) => v.id !== hub.active_vendor)
                                .map((v) => {
                                  const ready = readySet.has(v.id);
                                  return (
                                    <option key={v.id} value={v.id}>
                                      {ready ? '✓ ' : '（未启用/未填 Key）'}
                                      {v.name} · {hub.vendors[v.id]?.model || '未填模型'}
                                    </option>
                                  );
                                })}
                            </select>
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              </div>
            </div>
          ) : (
            /* Tab 2: 4-Stage Pipeline Orchestration & Runtime Limits */
            <div className="space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-teal-100 bg-teal-50/60 px-3.5 py-2.5 text-xs text-teal-900">
                <span>
                  在此为 4 个批改工序自由混搭不同厂商与模型（例如：百炼高速识图 + Gemini 3.5 异构复核 + DeepSeek V4 Pro 主观题判分）。
                </span>
                {hub.preset !== 'custom_stages' && (
                  <button
                    type="button"
                    onClick={() =>
                      setHub((prev) =>
                        prev ? { ...prev, enabled: true, preset: 'custom_stages' } : prev,
                      )
                    }
                    className="shrink-0 rounded-md bg-[#0D9488] px-2.5 py-1 text-xs font-medium text-white hover:bg-[#0F766E]"
                  >
                    启用四槽位编排
                  </button>
                )}
              </div>

              <div className="space-y-2.5">
                {(info.stage_specs || []).map((stage) => {
                  const scfg = hub.stages[stage.id] || {
                    vendor: 'inherit',
                    model: '',
                    thinking: 'off' as ThinkingMode,
                    vision: 'auto' as VisionPref,
                  };
                  const resolvedVid =
                    scfg.vendor === 'inherit' || scfg.vendor === 'disabled' || !catalogMap.has(scfg.vendor)
                      ? hub.active_vendor
                      : scfg.vendor;
                  const stageVendorSpec = catalogMap.get(resolvedVid);
                  const candidateModels = stageModelIds(
                    stageVendorSpec?.models || [], discoveredModels[resolvedVid] || [], stage.requires_vision,
                  );
                  const inheritedModel =
                    scfg.vendor === 'inherit'
                      ? preview.inherited_defaults?.[stage.id] || ''
                      : hub.vendors[resolvedVid]?.model || '';

                  return (
                    <div
                      key={stage.id}
                      className="rounded-xl border border-slate-200 bg-white p-3.5"
                    >
                      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="text-xs font-semibold text-slate-900">{stage.name}</span>
                          <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-medium text-slate-600">
                            {stage.step}
                          </span>
                          <span
                            className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${
                              stage.requires_vision
                                ? 'bg-sky-50 text-sky-700'
                                : 'bg-amber-50 text-amber-700'
                            }`}
                          >
                            {stage.requires_vision
                              ? '需视觉识图'
                              : '支持纯文本推理（如 DeepSeek V4 Pro）或视觉模型'}
                          </span>
                        </div>
                      </div>
                      <p className="mb-2.5 text-[11px] text-slate-500">{stage.description}</p>

                      <div className="grid grid-cols-12 gap-2">
                        {/* Vendor Picker */}
                        <div className="col-span-4">
                          <select
                            value={scfg.vendor}
                            onChange={(e) => patchStage(stage.id, { vendor: e.target.value })}
                            className="w-full rounded-lg border border-slate-200 bg-slate-50/70 px-2.5 py-1.5 text-xs text-slate-800 outline-none focus:border-teal-500"
                          >
                            <option value="inherit">
                              跟随主力厂商（{catalogMap.get(hub.active_vendor)?.short_name || hub.active_vendor}）
                            </option>
                            {stage.id === 'review' && (
                              <option value="disabled">不启用独立交叉复核（单模型直通）</option>
                            )}
                            {(info.provider_catalog || []).map((v) => {
                              const ready = readySet.has(v.id);
                              return (
                                <option key={v.id} value={v.id}>
                                  {ready ? '✓ ' : '（待启用/填 Key）'}
                                  {v.short_name}
                                </option>
                              );
                            })}
                          </select>
                        </div>

                        {/* Model Input + Quick Presets */}
                        <div className="col-span-4">
                          {scfg.vendor === 'disabled' ? (
                            <input
                              type="text"
                              disabled
                              value="已关闭独立复核"
                              className="w-full rounded-lg border border-slate-200 bg-slate-100 px-2.5 py-1.5 text-xs text-slate-400"
                            />
                          ) : (
                            <div className="flex gap-1.5">
                              {candidateModels.length > 0 && (
                                <select
                                  value={
                                    candidateModels.includes(scfg.model)
                                      ? scfg.model
                                      : ''
                                  }
                                  onChange={(e) => {
                                    if (e.target.value) {
                                      patchStage(stage.id, { model: e.target.value });
                                    }
                                  }}
                                  title="选择推荐模型或从接口拉取的模型"
                                  className="w-24 shrink-0 rounded-lg border border-slate-200 bg-slate-50 px-1.5 py-1.5 text-xs text-slate-700 outline-none focus:border-teal-500"
                                >
                                  <option value="">选模型…</option>
                                  {candidateModels.map((id) => (
                                    <option key={id} value={id}>
                                      {id}
                                    </option>
                                  ))}
                                </select>
                              )}
                              <input
                                type="text"
                                value={scfg.model}
                                onChange={(e) => patchStage(stage.id, { model: e.target.value })}
                                placeholder={
                                  inheritedModel ? `默认：${inheritedModel}` : '填写模型 ID'
                                }
                                className="min-w-0 flex-1 rounded-lg border border-slate-200 px-2.5 py-1.5 font-mono text-xs outline-none focus:border-teal-500"
                              />
                            </div>
                          )}
                        </div>

                        {/* Vision Modality Override */}
                        <div className="col-span-2">
                          <select
                            disabled={scfg.vendor === 'disabled'}
                            value={scfg.vision || 'auto'}
                            title="本槽位模型模态能力覆盖"
                            onChange={(e) =>
                              patchStage(stage.id, { vision: e.target.value as VisionPref })
                            }
                            className="w-full rounded-lg border border-slate-200 bg-white px-2 py-1.5 text-xs text-slate-700 outline-none focus:border-teal-500 disabled:bg-slate-100 disabled:text-slate-400"
                          >
                            <option value="auto">自动模态</option>
                            <option value="yes">视觉识图</option>
                            <option value="no">纯文本</option>
                          </select>
                        </div>

                        {/* Thinking Toggle */}
                        <div className="col-span-2">
                          <select
                            disabled={scfg.vendor === 'disabled'}
                            value={scfg.thinking}
                            onChange={(e) =>
                              patchStage(stage.id, { thinking: e.target.value as ThinkingMode })
                            }
                            className="w-full rounded-lg border border-slate-200 bg-white px-2 py-1.5 text-xs text-slate-700 outline-none focus:border-teal-500 disabled:bg-slate-100 disabled:text-slate-400"
                          >
                            <option value="off">关思考</option>
                            <option value="low">轻推理</option>
                            <option value="auto">自动</option>
                          </select>
                        </div>
                      </div>
                    </div>
                  );
                })}
              </div>

              {/* Runtime Concurrency & Budget Limits */}
              <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-3.5">
                <div className="mb-2 text-xs font-semibold text-slate-700">运行并发与安全预算</div>
                <div className="grid grid-cols-3 gap-3">
                  <div>
                    <label className="mb-1 block text-[11px] font-medium text-slate-600">
                      单请求超时上限（秒）
                    </label>
                    <input
                      type="text"
                      value={fields.timeout_seconds}
                      onChange={(e) => patchField('timeout_seconds', e.target.value)}
                      className="w-full rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs outline-none focus:border-teal-500"
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-[11px] font-medium text-slate-600">
                      并发上限（0 或 自动 = 按 Key 数自动）
                    </label>
                    <input
                      type="text"
                      value={fields.parallel_limit}
                      onChange={(e) => patchField('parallel_limit', e.target.value)}
                      className="w-full rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs outline-none focus:border-teal-500"
                    />
                  </div>
                  <div>
                    <label className="mb-1 block text-[11px] font-medium text-slate-600">
                      单次任务 Token 预算上限
                    </label>
                    <input
                      type="text"
                      value={fields.token_limit}
                      onChange={(e) => patchField('token_limit', e.target.value)}
                      className="w-full rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs outline-none focus:border-teal-500"
                    />
                  </div>
                </div>
              </div>
            </div>
          )}
        </div>
      )}
    </Modal>
  );
}
