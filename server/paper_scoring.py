"""整份作业共用卷面分规则。编辑时不改答案、题框、原始判分或历史班级档案。"""
from copy import deepcopy
from hashlib import sha256
import json

from core import paper_scores as scores
from core.app_state import invalidate_print_jobs


def version(session):
    project = session.project
    # 打开旧作业复核时不能为主文件补写 ID，否则按原文件生成的复核增量无法回放。
    state = [getattr(session,'project_generation',0), id(project), project.get('project_id'), project.get('revision'),
             _items(project.get('questions', [])), project.get('paper_score'), (project.get('settings') or {}).get('paper')]
    return sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()


def _items(questions):
    return [dict(id=q['id'], page=q.get('page') or 1, group=str(q.get('group') or ''),
                 label=str(q.get('label') or q['id']), points=scores.points(q)) for q in questions]


def state(session):
    with session._lock:
        project = session.project
        return dict(version=version(session), config=scores.settings(project), size=list(scores.SIZE),
                    paper=list((project.get('settings') or {}).get('paper') or session.equipment['paper']),
                    default_position=list(scores.DEFAULT_POSITION), items=_items(project['questions']))


def save(session, payload):
    with session._lock:
        session._ensure_no_active_project_task('调整卷面分')
        project = session.project
        if payload.get('version') != version(session):
            raise ValueError('试题或卷面分设置已变化，请关闭后重新打开。')
        config = scores.check_config(payload.get('config'))
        items = payload.get('items')
        questions = project['questions']
        if not questions or not isinstance(items, list) or len(items) != len(questions):
            raise ValueError('请按当前题目逐题设置分值。')
        staged, changed = [], False
        for q, item in zip(questions, items):
            if not isinstance(item, dict) or item.get('id') != q['id']:
                raise ValueError('题目顺序已变化，请刷新后重试。')
            value = scores.check_points(item.get('points'))
            if value != scores.points(q):
                changed = True
                q = dict(q, paper_points=value)
            staged.append(q)
        if not scores.maximum(staged):
            raise ValueError('至少有一道题的分值须大于 0。')
        before = scores.settings(project)
        if not changed and before == config:
            return state(session)
        previous = project.copy()
        dirty = session.dirty
        try:
            project.update(paper_score=config, questions=staged)
            if project.get('print_jobs') and (before['enabled'] or config['enabled']):
                project['print_jobs'] = deepcopy(project['print_jobs'])
                invalidate_print_jobs(project, faces={1}, reason='卷面成绩已调整，请重新导出')
            session.dirty = True
            session.checkpoint()
        except Exception:
            project.clear()
            project.update(previous)
            session.dirty = dirty
            raise
        return state(session)


def move(session, payload):
    with session._lock:
        current = state(session)
        if payload.get('version') != current['version'] or not current['config']['enabled']:
            raise ValueError('卷面分设置已变化，请刷新后重试。')
        current['config']['position'] = payload.get('position')
        return save(session, current)
