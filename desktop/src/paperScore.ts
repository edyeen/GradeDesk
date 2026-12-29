export type XY = [number, number];
export type Metric = 'score' | 'accuracy' | 'rank';
export type Level = { label: string; threshold: number };
export type Rules = {
  enabled: boolean;
  mode: 'score' | 'grade';
  metric: Metric;
  position: XY;
  levels: Level[];
};
export type ScoreItem = { id: string; label: string; group: string; page: number; points: number };
export type ScoreSheet = {
  version: string; config: Rules; size: XY; default_position: XY; paper: XY; items: ScoreItem[];
};
export type Stamp = { text: string; position: XY; size: XY };

export function questionGroups(items: ScoreItem[]) {
  const groups = new Map<string, number[]>();
  items.forEach((q, i) => {
    const explicit = q.group.trim().replace(/[·•／/\s-]+任务[一二三四五六七八九十\d]+.*$/, '');
    const major = q.id.match(/(?:^|[-:])Q(\d+)[-_.]\d+/i)?.[1];
    const title = explicit || (major ? '第' + major + '大题' : '未分组');
    const indices = groups.get(title) ?? [];
    indices.push(i);
    groups.set(title, indices);
  });
  return [...groups.entries()];
}

export function pointLabels(items: ScoreItem[], ids: number[], title: string) {
  const labels = ids.map(i => {
    const {group, label} = items[i];
    const task = group.trim().slice(title.length).replace(/^[·•／/\s-]+/, '');
    if (!task || label.startsWith(group+'·') || label.startsWith(task+'·')) return label;
    return task+'·'+label;
  });
  const pages = new Set(ids.map(i => items[i].page));
  const repeats = new Set<string>(), seen = new Set<string>();
  labels.forEach(s => { if (seen.has(s)) repeats.add(s); seen.add(s); });
  return labels.map((s,k) => repeats.has(s)
    ? (pages.size>1 ? '第'+items[ids[k]].page+'面' : '序'+(k+1))+'·'+s : s);
}

export function setPoints(items: ScoreItem[], indices: number[], points: number): ScoreItem[] {
  const selected = new Set(indices);
  return items.map((q, i) => selected.has(i) ? {...q, points} : q);
}

export function totalPoints(items: Pick<ScoreItem, 'points'>[]) {
  return Math.round(items.reduce((sum, item) => sum + (Number.isFinite(item.points) ? item.points : 0), 0) * 100) / 100;
}

export function placeScore(x: number, y: number, [w,h]: XY): XY {
  const clip = (v: number, d: number) =>
    Number(Math.max(.025 + d / 2, Math.min(1 - d / 2 - .025, v)).toFixed(6));
  return [clip(x,w), clip(y,h)];
}

export function preset(metric: Metric, maximum: number, plus = false): Level[] {
  const names = plus ? ['A+', 'A', 'B+', 'B', 'C', 'D'] : ['A', 'B', 'C', 'D'];
  const limits = metric === 'rank'
    ? plus ? [10, 25, 40, 60, 85, 100] : [15, 40, 75, 100]
    : plus ? [95, 90, 85, 80, 60, 0] : [90, 80, 60, 0];
  const factor = metric === 'score' ? maximum : 100;
  return names.map((label, i) => ({label, threshold: Math.round(limits[i] * factor) / 100}));
}

export function switchMetric(levels: Level[], from: Metric, to: Metric, maximum: number): Level[] {
  if (from === to) return levels;
  const next = levels.map((row, i) => {
    const value = from === 'rank' ? 100 - row.threshold : row.threshold / (from === 'score' ? maximum : 100) * 100;
    const converted = to === 'rank' ? 100 - value : value * (to === 'score' ? maximum : 100) / 100;
    const threshold = Math.round(converted * 100) / 100;
    return { ...row, threshold: i === levels.length-1 ? to === 'rank' ? 100 : 0 : threshold };
  });
  const bad = next.some(({threshold: t},i) => !Number.isFinite(t) || t < 0 ||
    (to === 'rank' ? t <= 0 || t > 100 || (i > 0 && t <= next[i-1].threshold)
      : (to === 'accuracy' && t > 100) || (i > 0 && t >= next[i-1].threshold)));
  return bad ? next.map((row,i) => ({...row, threshold: Math.round(
    (to === 'rank' ? (i+1) * 100 : (next.length-i-1) * (to === 'score' ? maximum : 100)) * 100 / next.length
  )/100})) : next;
}

export function withExtraLevel(levels: Level[], metric: Metric, maximum: number): Level[] {
  const rank = metric === 'rank';
  const before = levels.at(-2)?.threshold ?? (rank ? 0 : metric === 'score' ? maximum : 100);
  const value = Math.round((before + (rank ? 100 : 0)) * 50) / 100;
  return [...levels.slice(0,-1), {label: '', threshold: value}, levels[levels.length-1]];
}

export function removeLevel(levels: Level[], index: number, metric: Metric) {
  const rows = levels.filter((_, i) => i !== index);
  if (!rows.length) return levels;
  return rows.map((row,i) => i === rows.length-1 ? {...row, threshold:metric === 'rank' ? 100 : 0} : row);
}
