"""已核对作业的统计。分数使用各题权重，正确率仍按题数计算。"""
import csv
import re
from collections import Counter
from pathlib import Path

from core.layout import answer_needs_review, row_incomplete_review_reason
from core.marks import DECIDED, score
from core.paper_scores import maximum, points
from core.roster_matcher import pairing_locked


def confirmed_student_id(sub):
    """Old bindings can lack a lock. An automatic suggestion is not a binding."""
    if pairing_locked(sub) and sub.get('student_match_status') in (None, '', 'confirmed', 'matched'):
        return sub.get('student_id')


def check_batch_class(batch, room):
    linked = (batch.get('classroom') or {}).get('id')
    if linked and linked != room.get('id'):
        raise ValueError('批次关联班级已改变，请重新核对当前班级和名单。')


def score_issue(q, r, run, sub):
    """Return the reason a result cannot count, without changing the review or print state."""
    if not r:
        return '缺少判分，请单题重批'
    version = q.get('region_version', 0)
    # Single-answer edits also advance region_version. Mark placement has its own version.
    stale = (r.get('region_version', 0) != version
             or r.get('verdict_region_version', version) != version
             or r.get('transcription_region_version', version) != version)
    if r.get('answer_stale') or r.get('region_stale') or stale:
        reason = '参考答案已改' if r.get('answer_stale') else '题框或判分版本已变更'
        if r.get('teacher_verdict'):
            return reason + '，已保留教师改判，请单题重批并确认是否沿用原判'
        return reason + '，请到第 2 步单题重批'
    # Regrading can carry a teacher verdict forward and auto-approve the new row.
    # An explicit teacher verdict clears auto_approved.
    if version and r.get('teacher_verdict') and r.get('auto_approved'):
        return '重批保留了教师改判，请核对原卷并确认是否沿用原判'
    page = q.get('page')
    if r.get('page') != page or ('mapping' in sub and page not in (sub['mapping'] or ())):
        return '题目与原卷页码不符，请核对页面后单题重批'
    if r.get('incomplete_review_hold'):
        return '独立复判未完成或存在分歧，请核对判分'
    reason = row_incomplete_review_reason(run, r)
    if reason:
        return reason
    if r.get('verdict') not in DECIDED or answer_needs_review(r):
        return '答案待判断，请先核对判分'
    # Teacher decisions can have reviewed=False solely because no mark can be placed.
    # A geometry warning alone can also mean that the answer region is uncertain.
    teacher_position_only = r.get('teacher_verdict') and (r.get('position_pending') or r.get('geometry_review'))
    if r.get('geometry_review') and not (r.get('position_pending') or teacher_position_only):
        return '作答位置待确认，请先核对判分'
    legacy = 'page' not in q and 'reviewed' not in r
    if not legacy and not r.get('reviewed') and not teacher_position_only:
        return '判分尚未复核，请先完成核对'
    return None


def band(correct, count):
    return 100 if correct == count else int(correct * 10 // count) * 10


def band_name(n):
    return '100%' if n == 100 else f'{n}-{n + 9}%'


def percentage(value):
    return '—' if value is None else f'{value:.1%}'


ALL_BATCHES='全部批次'


def report_batches(project):
    labels={}
    for sub in project['submissions']:
        key=sub.get('batch_id') or ''
        if not sub.get('excluded'):labels.setdefault(key,sub.get('batch_name',key or '未分批扫描'))
    for batch in project.get('batches',[]):
        if batch['id'] in labels:labels[batch['id']]=batch.get('name',batch['id'])
    return labels


def save_stat_group(groups,name,keys):
    name=' '.join(name.split())
    if not name or name==ALL_BATCHES or len(name)>32:
        raise ValueError('请输入不超过 32 字的名称，且不能使用「全部批次」。')
    if not keys:raise ValueError('请至少选一个批次。')
    groups[name]=list(dict.fromkeys(keys))
    return name


def project_statistics(project,batch_ids=None,name=ALL_BATCHES):
    questions = project.get('questions', [])
    if not questions:
        raise ValueError('当前项目还没有试题。')
    revision = project['revision']
    chosen=None if batch_ids is None else set(batch_ids)
    active={i for i,s in enumerate(project['submissions']) if not s.get('excluded')
            and (chosen is None or (s.get('batch_id') or '') in chosen)}
    latest = {}
    for run in project.get('runs', []):
        if run.get('revision') == revision and not run.get('comparison_only') and run.get('submission') in active:
            latest[run['submission']] = run
    from core.choice_stats import options,reference_choices,selected
    selections={q['id']:dict.fromkeys((*options(q),'未答','不明'),0) for q in questions if options(q)}
    # 保留学生实际选择。只在已核对且判错的作答里计数，不能把最热门的正确项当作错选。
    wrong_selections = {key: Counter() for key in selections}
    blanks = Counter()
    counts = Counter()
    fully_reviewed = []
    earned_scores = []
    for index, run in latest.items():
        rows = {r['id']: r for r in run['results']}
        correct = reviewed = earned = 0
        for q in questions:
            r = rows.get(q['id'], {})
            if not score_issue(q, r, run, project['submissions'][index]):
                # A blank is an assessed wrong answer, not a missing review.
                value=score(r)
                if r.get('is_blank'):
                    blanks[q['id']] += 1
                if q['id'] in selections:
                    dist=selections[q['id']]
                    picks = selected(q,r)
                    if value == 0 and picks:
                        wrong_selections[q['id']].update(picks)
                    for key in picks or ['未答' if r.get('is_blank') else '不明']:
                        dist[key]+=1
                counts[(q['id'],value)]+=1
                reviewed += 1
                correct += value
                earned += value * points(q)
        if reviewed == len(questions):
            fully_reviewed.append(correct)
            earned_scores.append(round(earned, 3))
    items = []
    for i,q in enumerate(questions,1):
        correct,partial,wrong=(counts[(q['id'],value)] for value in (1,.5,0))
        n=correct+partial+wrong
        items.append(dict(question=q,ordinal=i,choice_counts=selections.get(q["id"]),correct=correct,partial=partial,wrong=wrong,reviewed=n,
                          wrong_choices=dict(wrong_selections.get(q['id'], {})), blank=blanks[q['id']],
                          reference_choices=reference_choices(q) if q['id'] in selections else [],
                          pending=len(active)-n,rate=(correct+.5*partial)/n if n else None))
    averages = sum(earned_scores)/len(earned_scores) if earned_scores else None
    distribution = Counter(band(n,len(questions)) for n in fully_reviewed)
    batches = {project['submissions'][i].get('batch_id') for i in active}
    return dict(name=name,items=items, papers=len(active), batches=len(batches), complete=len(fully_reviewed),
                pending=len(active)-len(fully_reviewed), average=averages,
                max_score=maximum(questions),
                mean_rate=sum(fully_reviewed)/len(fully_reviewed)/len(questions) if fully_reviewed else None,
                bands=[(n,distribution[n]) for n in range(100,-1,-10)])


def attendance_summary(project,classrooms,batch_ids=None):
    """Report absence within the selected assignment batches, using local bindings."""
    from core.classrooms import ordered_students

    scope=None if batch_ids is None else set(batch_ids)
    selected=[b for b in project.get('batches',[]) if scope is None or b['id'] in scope]
    by_batch={b['id']:b for b in selected}
    papers={bid:[] for bid in by_batch}
    unassigned=0
    for sub in project['submissions']:
        bid=sub.get('batch_id') or ''
        if sub.get('excluded') or (scope is not None and bid not in scope):
            continue
        if bid in papers and by_batch[bid].get('classroom'):
            papers[bid].append(sub)
        else:
            unassigned+=1
    roster={c['id']:c for c in classrooms}
    groups={}
    for batch in selected:
        room=batch.get('classroom') or {}
        if not room.get('id'):
            continue
        group=groups.setdefault(room['id'],{'name':room.get('name','班级'),'batches':[]})
        group['batches'].append(batch)
    items=[]
    for cid,group in groups.items():
        room=roster.get(cid)
        students=ordered_students(room['students']) if room else []
        if not students:
            items.append({'name':group['name'],'roster_unavailable':True})
            continue
        valid={s['id'] for s in students}
        present=set()
        declared=set()
        pending=0
        has_papers=False
        for batch in group['batches']:
            declared.update(batch.get('absent_student_ids',()))
            count=Counter()
            for sub in papers[batch['id']]:
                has_papers=True
                sid=confirmed_student_id(sub)
                if sid in valid:
                    count[sid]+=1
                else:
                    pending+=1
            present.update(count)
            pending+=sum(n-1 for n in count.values())
        remaining=valid-present
        absent=remaining & declared if pending or unassigned or not has_papers else remaining
        def names(ids):
            return [{'name':s['name'],'number':s.get('number','')} for s in students if s['id'] in ids]
        items.append({'name':room.get('name') or group['name'],'submitted':len(present),'total':len(students),
                      'absent':names(absent),'unconfirmed':names(remaining-absent),'unpaired_papers':pending})
    return {'classes':items,'unassigned_papers':unassigned} if items else None


def _cell(text):
    value = str(text)
    return "'" + value if re.match(r'^\s*[=+@-]',value) or value.startswith(('\t','\r','\n')) else value


def write_project_csv(path, stats):
    with Path(path).open('w',encoding='utf-8-sig',newline='') as out:
        write=csv.writer(out).writerow
        has_partial=any(i.get('partial') for i in stats['items'])
        rates=['正确率（已审核，半对计半分）','半对'] if has_partial else ['正确率（已审核）']
        write(['题号','页码','题号ID','标准答案（已确认）','判对','判错','已审核','待审核或未完成',*rates])
        for i in stats['items']:
            q=i['question']
            write([_cell(q.get('label',q['id'])),q['page'],_cell(q['id']),
                   _cell(q.get('answer','')) if q.get('confirmed') and not q.get('needs_context') else '',
                   i['correct'],i['wrong'],i['reviewed'],i['pending'],percentage(i['rate']),
                   *([i.get('partial',0)] if has_partial else [])])
        write([])
        write(['全卷汇总','人数或数值'])
        write(['统计范围',_cell(stats.get('name',ALL_BATCHES))])
        write(['合并扫描批次',stats['batches']])
        write(['有效作业',stats['papers']])
        write(['整卷已审核（纳入分布）',stats['complete']])
        write(['整卷待审核或未完成',stats['pending']])
        write(['每卷满分',stats.get('max_score',len(stats['items']))])
        write(['平均分',f'{stats["average"]:.2f}' if stats['average'] is not None else '—'])
        write(['平均正确率',percentage(stats['mean_rate'])])
        write([])
        write(['个人正确率分段（按未四舍五入的比值）','人数'])
        for n,count in stats['bands']:
            write([band_name(n),count])
