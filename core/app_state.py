"""Local recent projects and workflow status independent of Tk."""
from datetime import datetime
import json
import os
from pathlib import Path
import re

STEPS = ('导入试题', '核对答案', '扫卷批改', '核对疑点', '打印与讲评')
NOT_STARTED, WORKING, DONE = '未开始', '进行中', '已完成'
RECENT_LIMIT = 200


def _recent_path(value):
    if not isinstance(value,str) or not value or '\0' in value:
        return None
    try:return Path(value).resolve()
    except (OSError, RuntimeError, ValueError):return None


def project_name(path):
    name=Path(path).name
    for suffix in ('.gradedesk.json','.json'):
        if name.lower().endswith(suffix):
            return name[:-len(suffix)]
    return name


def read_recent_projects(path):
    try:rows=json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):return []
    if not isinstance(rows,list):return []
    result=[]
    seen=set()
    for row in rows:
        if not isinstance(row,dict) or (project:=_recent_path(row.get('path'))) is None:
            continue
        key=os.path.normcase(str(project))
        if key in seen:continue
        seen.add(key)
        saved=row.get('saved_at','')
        if not isinstance(saved,str):saved=''
        try:
            saved=datetime.fromtimestamp(project.stat().st_mtime).isoformat(timespec='minutes',sep=' ')
        except (OSError,ValueError,OverflowError):
            pass
        result.append(dict(path=str(project),name=project_name(project),saved_at=saved))
        if len(result)==RECENT_LIMIT:break
    return result


def remember_project(index, path):
    from core.project_store import write_json_atomic
    project=_recent_path(os.fspath(path))
    if project is None:return
    rows=read_recent_projects(index)
    key=os.path.normcase(str(project))
    newest=dict(path=str(project),saved_at=datetime.fromtimestamp(project.stat().st_mtime).isoformat(timespec='minutes',sep=' '))
    write_json_atomic(index,[newest,*[r for r in rows if os.path.normcase(r['path'])!=key]][:RECENT_LIMIT])


def working_class_index(classes, preferred_id):
    """Use the saved class, or the only active class on first use. Zero means no class."""
    if preferred_id is None and len(classes)==1:
        return 1
    return next((i for i,row in enumerate(classes,1) if row['id']==preferred_id),0)


def new_assignment_path(folder, project):
    from core.project_store import project_id
    blank=next(iter(project.get('blank',())),{})
    source=str(blank.get('name','')).split(' / ',1)[0].strip()
    title=re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', Path(source).stem).strip(' .')[:50] or '作业'
    timestamp=datetime.now().strftime('%Y-%m-%d %H%M')
    identifier=project_id(project)
    rooms=class_names(project)
    if rooms:title=rooms+' '+title
    return Path(folder)/f'{timestamp} {title} [{identifier[:12]}].gradedesk.json'


def compute_step_states(project):
    """Count only current official work and unfinished review issues."""
    from core.layout import output_issue, review_issue
    questions=project.get('questions',())
    scans=project.get('submissions',())
    active={i:s for i,s in enumerate(scans) if not s.get('excluded')}
    revision=project.get('revision',0)
    runs={run['submission']:run for run in project.get('runs',())
          if not run.get('comparison_only') and run.get('revision')==revision and run.get('submission') in active}
    results=[r for run in runs.values() for r in run.get('results',())]
    pending=sum(bool(review_issue(row)) for row in results)
    def _run_requests_finished(run):
        rows = run.get('results', ())
        if not rows:
            return False
        d_items = ((run.get('dual_review') or {}).get('items')) or {}
        p_items = ((run.get('precision_review') or {}).get('items')) or {}
        is_precise = run.get('grading_mode') == 'precise'
        for r in rows:
            if r.get('teacher_verdict'):
                continue
            if r.get('model_request_failed'):
                return False
            qid = r.get('id')
            if is_precise and (d_items.get(qid) or {}).get('state') == 'missing':
                return False
            if (p_items.get(qid) or {}).get('state') == 'missing':
                return False
        return True

    ready_answers=bool(questions) and all(q.get('confirmed') for q in questions)
    grading_done=bool(active) and len(runs)==len(active) and all(_run_requests_finished(run) for run in runs.values())
    review_done=grading_done and all(not output_issue(row) for row in results)
    active_faces={(s.get('batch_id'),side,s.get('id') or i) for i,s in active.items()
                  if s.get('batch_id') and not s.get('teacher_scored') for side in s.get('mapping',())}
    finished=set()
    from core.paper_scores import outdated_jobs
    expired=outdated_jobs(project,project.get('print_jobs',()))
    for job in project.get('print_jobs',()):
        if job.get('stale') or job.get('id') in expired or job.get('revision')!=revision or job.get('status')!='教师确认完成':
            continue
        bid,side=job.get('batch_id'),job.get('side')
        faces=(1,2) if side==0 else (side,)
        if 'paper_ids' in job:
            finished.update((bid,face,paper) for face in faces for paper in job['paper_ids'])
        elif not job.get('numbers'):
            # 旧记录没有分张标识，沿用按整批、整面确认的语义。
            finished.update(item for item in active_faces if item[0]==bid and item[1] in faces)
    states=(
        DONE if project.get('blank') else WORKING if project.get('context') else NOT_STARTED,
        DONE if ready_answers else WORKING if questions else NOT_STARTED,
        DONE if grading_done else WORKING if active or project.get('pending_scan') else NOT_STARTED,
        DONE if review_done else WORKING if results else NOT_STARTED,
        DONE if review_done and active_faces and active_faces<=finished else WORKING if review_done else NOT_STARTED,
    )
    return {'states':states,'pending_review':pending}


def invalidate_print_jobs(project, *, faces=None, batch_ids=None, revision=None,
                          reason='结果已更新，需重新打印'):
    """Mark matching print jobs (confirmed or unconfirmed) stale without deleting history."""
    changed = False
    for job in project.get('print_jobs', ()):
        if job.get('stale'):
            continue
        if revision is not None and job.get('revision') != revision:
            continue
        if batch_ids is not None and job.get('batch_id') not in batch_ids:
            continue
        side = job.get('side')
        if faces is not None and side != 0 and side not in faces:
            continue
        job['stale'] = True
        job['stale_reason'] = reason
        changed = True
    return changed

def class_names(project):
    names=dict.fromkeys(str(b.get('classroom',{}).get('name','')).strip() for b in project.get('batches',[]))
    return re.sub(r'[<>:"/\\|?*]', '_','、'.join(n if n.endswith('班') else n+'班' for n in names if n))

def history(index, *, include_deliveries=True):
    rows=read_recent_projects(index)
    folder=Path(index).parent/'作业'
    delivered=Path.home()/'纸羽作业'
    seen={os.path.normcase(r['path']) for r in rows}
    candidates=[]
    # Include local deliveries and one assignment subfolder, without traversing project assets.
    sources = [(folder,'*.gradedesk.json')]
    if include_deliveries:
        sources[:0] = [(delivered,'*.gradedesk.json'),(delivered,'*/*.gradedesk.json')]
    for directory,pattern in sources:
        try:
            for p in directory.glob(pattern):
                if p.is_symlink() or not p.is_file():continue
                resolved=_recent_path(str(p))
                target=resolved if resolved is not None else p
                key=os.path.normcase(str(target))
                if key in seen:continue
                try:candidates.append((target.stat().st_mtime,target))
                except OSError:continue
                seen.add(key)
        except OSError:continue
    for stamp,p in sorted(candidates,reverse=True)[:RECENT_LIMIT]:
        rows.append(dict(path=str(p),name=project_name(p),saved_at=datetime.fromtimestamp(stamp).strftime('%Y-%m-%d %H:%M')))
    for r in rows:
        p=Path(r['path'])
        try:
            stat=p.stat()
            if stat.st_size<12000000:
                title=_history_title(p,stat.st_mtime_ns)
                if title and title not in r['name']:r['name']=title+' · '+r['name']
        except (OSError,ValueError,AttributeError,TypeError):pass
    return rows

from functools import lru_cache
@lru_cache(maxsize=300)
def _history_title(p,stamp):
    return class_names(json.loads(p.read_text(encoding='utf-8-sig')))
