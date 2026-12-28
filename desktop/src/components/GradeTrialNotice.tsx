import { trialText, type GradeTrial } from '../gradeTrial';

interface Props {
  sample: GradeTrial;
  onOpenModels: () => void;
  onDismiss: () => void;
}

export function GradeTrialNotice({ sample, onOpenModels, onDismiss }: Props) {
  const { details, forecast, warning, note } = trialText(sample);
  const caution = warning || sample.pending || !sample.complete_sample || sample.incomplete_usage || sample.cached;
  return (
    <section role="status" aria-label="试批用量与复核预估"
      className={'max-h-[30vh] shrink-0 overflow-y-auto border-b px-5 py-2 text-xs leading-5 ' +
        (caution ? 'border-amber-200 bg-amber-50 text-amber-950' : 'border-teal-200 bg-teal-50 text-teal-950')}>
      <div className="flex flex-wrap items-center justify-between gap-x-3">
        <strong>{details}</strong>
        <div className="flex gap-3">
          <button type="button" className="font-medium underline" onClick={onOpenModels}
            title="在「四槽位工序编排与限额」中查看运行并发与安全预算">模型中心 → 四槽位工序编排与限额</button>
          <button type="button" onClick={onDismiss}>收起</button>
        </div>
      </div>
      <p className="font-medium">{forecast}</p>
      <p className="text-slate-700">{warning && <strong className="text-amber-900">{warning}</strong>}{note}</p>
    </section>
  );
}
