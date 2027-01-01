import type { ProjectStatsItem } from './types';

// 只看已判定的失分，题号相同也以原卷顺序分别保留。空白已包含在 wrong 中。
export function focusOrder(items: ProjectStatsItem[]) {
  return items.filter(it => it.reviewed > 0 && (it.wrong > 0 || it.partial > 0))
    .sort((a, b) => b.wrong - a.wrong || b.partial - a.partial || a.ordinal - b.ordinal);
}

export function answerDistribution(item: ProjectStatsItem) {
  const totals = item.choice_counts ?? {};
  const references = new Set(item.reference_choices ?? []);
  const options = Object.entries(totals)
    .filter(([key]) => key !== '未答' && key !== '不明')
    .map(([key, count]) => ({ key, count, wrong: item.wrong_choices?.[key] ?? 0, reference: references.has(key) }));
  // 多选题答错时可能已选中部分正确项，参考项不能作为易混项推荐。
  const other = options.filter(it => !it.reference);
  const highest = Math.max(0, ...other.map(it => it.wrong));
  const blank = Math.min(item.wrong, Math.max(0, item.blank ?? totals['未答'] ?? 0));
  return {
    options, blank, answeredWrong: item.wrong - blank, unknown: totals['不明'] ?? 0,
    hasReference: options.some(it => it.reference),
    frequent: highest ? other.filter(it => it.wrong === highest).map(it => it.key) : [],
    highest,
  };
}
