import type { AnalyzeModel, WorkspaceState } from './types';

function key({ vendor, model }: AnalyzeModel) {
  return JSON.stringify([vendor, model]);
}

export function analyzeMenu(state: WorkspaceState) {
  const summary = state.route_summary;
  const chosen = summary?.analyze_override;
  const current = chosen ? key(chosen) : '';
  const stage = summary?.resolved_stages?.analyze;
  const ready = summary?.analyze_choices && stage ? stage.ready && stage.vision : state.model_configured;
  const options = (summary?.analyze_choices ?? []).filter(c => chosen
    ? key(c) === current || c.label !== summary?.analyze_default_label
    : !ready || c.vendor !== stage?.vendor_id || c.model !== stage.model);
  const label = summary?.analyze_label || '未配置';
  const base = chosen ? ['跟随设置', summary?.analyze_default_label].filter(Boolean).join(' · ')
    : ready ? label : '请配置拆题模型';
  const entries = options.map(c => ({ value: key(c), label: c.label }));
  if (chosen && !entries.some(c => c.value === current)) {
    entries.unshift({ value: current, label: '请检查 · ' + label });
  }
  function change(value: string): AnalyzeModel | { reset: true } | null {
    if (value === current) return null;
    if (!value) return { reset: true };
    const entry = options.find(c => key(c) === value);
    return entry ? { vendor: entry.vendor, model: entry.model } : null;
  }
  return { current, entries, base, ready, change };
}
