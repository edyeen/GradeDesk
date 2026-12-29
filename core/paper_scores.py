"""卷面分是判分结果的展示层。调分值、等级和位置不重判，不改变单题的对错。"""
from bisect import bisect_right
from collections import defaultdict
from math import isfinite

from core.marks import score


# 纸面坐标，不跟着扫描裁边和某张学生卷的透视变换漂移。
SIZE = (.20, .052)
DEFAULT_POSITION = (.865, .072)


def defaults(enabled=False):
    return dict(enabled=enabled, mode='score', metric='accuracy',
                position=list(DEFAULT_POSITION),
                levels=[dict(label=k, threshold=v) for k, v in zip('ABCD', [90, 80, 60, 0])])


def _number(value, maximum, label):
    if (type(value) not in (int, float) or not 0 <= value <= maximum or not isfinite(value)
            or round(value, 2) != value):
        raise ValueError(f'{label}须在 0 至 {maximum} 之间，最多两位小数。')
    return value


def check_points(value):
    return _number(value, 1000, '每题分值')


def points(question):
    # 旧项目没有此字段，保留原来的每题 1 分。兼容第三方导入的非数字字段。
    try:
        return check_points((question or {}).get('paper_points', 1))
    except ValueError:
        return 1


def maximum(questions):
    return round(sum(points(q) for q in questions), 2)


def weighted(questions, values):
    return round(sum(points(q) * v for q, v in zip(questions, values)), 3)


def check_config(config):
    if not isinstance(config, dict) or type(config.get('enabled')) is not bool:
        raise ValueError('请选择是否在卷面打印成绩。')
    mode, metric = config.get('mode'), config.get('metric')
    if mode not in ('score', 'grade') or metric not in ('score', 'accuracy', 'rank'):
        raise ValueError('请选择分数或等级，以及等级划分方式。')
    pos = config.get('position')
    if not isinstance(pos, list) or len(pos) != 2 or any(
        type(x) not in (int, float) or not 0 <= x <= 1 for x in pos
    ):
        raise ValueError('请将成绩放在纸面内。')
    pos = [round(min(1 - d/2 - .025, max(d/2 + .025, x)), 6) for x, d in zip(pos, SIZE)]
    rows = config.get('levels')
    if not isinstance(rows, list) or not 1 <= len(rows) <= 100:
        raise ValueError('请设置 1 至 100 个等级。')
    levels, names = [], set()
    rank = metric == 'rank'
    for row in rows:
        label = row.get('label') if isinstance(row, dict) else None
        if not isinstance(label, str) or not 1 <= len(label.strip()) <= 10 or not label.isprintable():
            raise ValueError('每个等级请填写 1 至 10 个可打印字符。')
        label = label.strip()
        if label in names:
            raise ValueError('等级名称不能重复。')
        names.add(label)
        threshold = _number(row.get('threshold'), 100 if metric != 'score' else 10000000, '等级界线')
        if rank and not threshold:
            raise ValueError('排名百分比必须大于 0。')
        if levels and (threshold <= levels[-1]['threshold'] if rank else threshold >= levels[-1]['threshold']):
            raise ValueError('排名百分比应从小到大排列。' if rank else '等级下限应从高到低排列。')
        levels.append(dict(label=label, threshold=threshold))
    if levels[-1]['threshold'] != (100 if rank else 0):
        raise ValueError('最后一级应覆盖至前 100%。' if rank else '最后一级应从 0 开始。')
    return dict(enabled=config['enabled'], mode=mode, metric=metric, position=pos, levels=levels)


def settings(project):
    if 'paper_score' not in project:
        return defaults()
    return check_config(project['paper_score'])


def grade_label(config, earned, credit, count, higher=0, size=1):
    if config['mode'] == 'score':
        return f'{earned:.3f}'.rstrip('0').rstrip('.')
    for row in config['levels']:
        t = row['threshold']
        if config['metric'] == 'rank':
            # 前 n% 取整向上；只数严格高于自己的份数，同分不会被拆开。
            passed = higher * 10000 < round(t * 100) * size
        elif config['metric'] == 'accuracy':
            passed = credit * 10000 >= round(t * 100) * count
        else:
            passed = earned >= t
        if passed:
            return row['label']
    return ''


def calculate(project):
    """每份卷只算当前版本最后一次正式判分。未核对的卷可看暂计分，不能印成最终分。"""
    from core.project_stats import score_issue

    config = settings(project)
    questions = project.get('questions') or []
    subs = project.get('submissions') or []
    count = len(questions)
    maximum_score = maximum(questions)
    rank = config['mode'] == 'grade' and config['metric'] == 'rank'
    rooms = {b.get('id'): (b.get('classroom') or {}).get('id') for b in project.get('batches', [])}
    groups, totals = defaultdict(list), {}
    latest = {}
    for run in project.get('runs', []):
        if run.get('revision') == project.get('revision') and not run.get('comparison_only'):
            latest[run.get('submission')] = run
    for i, sub in enumerate(subs):
        if sub.get('excluded'):
            continue
        bid = sub.get('batch_id')
        group = ('room', rooms[bid]) if rooms.get(bid) else ('batch', bid)
        groups[group].append(i)
        run = latest.get(i) or {}
        rows = run.get('results', [])
        by_id = {r['id']: r for r in rows}
        values = [score(by_id.get(q['id'], {})) for q in questions]
        complete = bool(count and len(rows) == len(by_id) == count and
                        all(not score_issue(q, by_id.get(q['id']), run, sub) for q in questions))
        totals[i] = dict(score=weighted(questions, values), max_score=maximum_score,
                         credit=sum(values), complete=complete, rank_pending=False, text='', stamp=None)
    for indices in groups.values():
        ordered = sorted(totals[i]['score'] for i in indices if totals[i]['complete']) if rank else []
        for i in indices:
            row = totals[i]
            row['rank_pending'] = rank and len(ordered) != len(indices)
            if not row['complete'] or row['rank_pending']:
                continue
            higher = len(ordered) - bisect_right(ordered, row['score'])
            text = grade_label(config, row['score'], row['credit'], count, higher, len(indices))
            row['text'] = text
            if config['enabled']:
                row['stamp'] = dict(text=text, position=config['position'], size=list(SIZE))
    return totals


def stamps(project):
    if not settings(project)['enabled']:
        return {}
    return {i: row['stamp'] for i, row in calculate(project).items() if row['stamp']}


def job_fields(plan):
    """保存导出当时印出的成绩，包括等待班内排名而暂未印分的页面。"""
    rows = [[item.get('paper_id', item['submission']), item['paper_stamp']]
            for item in plan if isinstance(item, dict) and 'paper_stamp' in item]
    return {'paper_score_rows':rows} if rows else {}


def outdated_jobs(project, jobs):
    """跨批次排名可能随补扫、换班、背面复核而变。只比较实际输出的首页。"""
    tracked = [j for j in jobs if j.get('paper_score_rows') and not j.get('stale')]
    if not tracked:
        return set()
    scores = stamps(project)
    current = {(s.get('batch_id'),s.get('id') or i):scores.get(i)
               for i,s in enumerate(project.get('submissions', []))
               if not s.get('excluded') and not s.get('teacher_scored')}
    expired = set()
    for job in tracked:
        try:
            if any(current[(job['batch_id'], paper)] != old for paper, old in job['paper_score_rows']):
                expired.add(job['id'])
        except (KeyError, TypeError, ValueError):
            expired.add(job.get('id'))
    return expired


CHANGED = '卷面成绩或班内排名已变更，请重新导出'


def draw(page, stamp, paper, offset, calibration):
    """成绩居中放入同一个可拖动的纸面矩形，使用套印机偏移，电子原卷不使用补偿。"""
    import fitz
    from core.print_calibration import command_point

    mm = 72 / 25.4
    x, y = [p * s + d for p, s, d in zip(stamp['position'], paper, offset)]
    x, y = command_point(x, y, paper, calibration)
    text = stamp['text']
    name = 'hebo' if text.isascii() else 'china-s'
    font = fitz.Font(name)
    w, h = [a * b * mm for a, b in zip(stamp['size'], paper)]
    unit = max(.1, font.text_length(text, fontsize=1))
    size = min(26, .68 * h, .95 * w / unit)
    tw = size * unit
    cx = min(page.rect.width - tw/2 - 2*mm, max(tw/2 + 2*mm, x*mm))
    cy = min(page.rect.height - size*.65 - 2*mm, max(size*.65 + 2*mm, y*mm))
    page.insert_text((cx - tw/2, cy + size*.35), text, fontname=name, fontsize=size, color=(1, 0, 0))
