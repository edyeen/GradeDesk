import { api } from '../api';
import { analyzeMenu } from '../analyzeModel';
import type { WorkspaceState } from '../types';

export function AnalyzeModelPicker({ state, disabled, setBusy, setError, onStateChange, onOpenModels }: {
  state: WorkspaceState;
  disabled: boolean;
  setBusy: (busy: boolean) => void;
  setError: (message: string | null) => void;
  onStateChange: (state: WorkspaceState) => void;
  onOpenModels: () => void;
}) {
  const menu = analyzeMenu(state);
  async function choose(value: string) {
    const choice = menu.change(value);
    if (disabled || !choice) return;
    setBusy(true);
    setError(null);
    try {
      onStateChange(await api.selectAnalyzeModel(choice));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="inline-flex min-w-0 max-w-full items-center gap-1.5 text-xs">
      <span className="shrink-0 text-slate-500">拆题模型</span>
      <select aria-label="拆题模型" value={menu.current} title={state.route_summary?.analyze_label}
        disabled={disabled || !menu.entries.length} onChange={e => void choose(e.target.value)}
        className="min-w-0 max-w-52 truncate rounded-lg border border-slate-300 bg-white px-2 py-2 text-slate-800 disabled:bg-slate-50">
        <option value="" disabled={!menu.current}>{menu.base}</option>
        {menu.entries.map(entry => <option value={entry.value} key={entry.value}>{entry.label}</option>)}
      </select>
      <button type="button" disabled={disabled} onClick={onOpenModels}
        className="shrink-0 px-1 py-2 text-teal-800 hover:underline">模型设置</button>
    </div>
  );
}
