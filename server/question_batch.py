"""Atomic, same-page edits to the Step 2 question layout."""
from copy import deepcopy
from hashlib import sha256
import json
from math import isfinite
from uuid import uuid4

from core.app_state import invalidate_print_jobs
from core.batching import corner_marks
from core.marks import valid_box
from core.project_store import project_id


def layout_token(session):
    project = session.project
    state = [project_id(project), session.project_generation, project['revision'],
             project.get('teacher_layout_approval'), project.get('questions'), len(project.get('runs', ()))]
    return sha256(json.dumps(state, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def synced_row(preview, run, row, question, old_box=None):
    """Compute one new mark against a staged layout. Never override a manual mark."""
    version = question['region_version'] - 1
    if (row.get('region_stale') or row.get('answer_stale') or row.get('region_version', version) != version
            or run.get('coordinate_space') != 'template' or row.get('page') != question['page']):
        raise ValueError(f"题目 {question['id']} 存在已失效或跨页的旧结果，请先重批此题。")
    updated = row.copy()
    # A pure move of the answer box also shifts the reading slot anchored to it.
    if question.get('answer_slot') and old_box and row.get('slot_box') == old_box:
        updated['slot_box'] = question['write_box'][:]
    if not row.get('position_pending'):
        if row.get('manual_mark') and not valid_box(row.get('mark_box')):
            raise ValueError(f"题目 {question['id']} 的手动批注位置无效，请先核对。")
        updated.pop('corner_target', None)
        corner_marks(preview, run, [updated])
        if not valid_box(updated.get('corner_target')):
            raise ValueError('新书写框无法映射到原纸，请检查位置。尚未修改任何批注。')
        updated['mark_region_version'] = version + 1
    for key in ('verdict_region_version', 'transcription_region_version'):
        if updated.get(key) == version:
            updated[key] = version + 1
    updated['region_version'] = version + 1
    return updated


def _translate(q, dx, dy):
    def shift(box):
        if valid_box(box):
            result = [round(x + offset, 8) for x, offset in zip(box, (dx, dy, dx, dy))]
            if valid_box(result):
                return result
        raise ValueError(f"题目 {q['id']} 的题框无效或移出纸面，请减小移动距离。")

    moved = deepcopy(q)
    moved['write_box'] = shift(q.get('write_box'))
    for key in ('number_bbox', 'read_region', 'choice_slot_box', 'slot_box'):
        if q.get(key) is not None:
            moved[key] = shift(q[key])
    if q.get('omr_boxes'):
        cells = q['omr_boxes']
        if not isinstance(cells, list) or not 2 <= len(cells) <= 8:
            raise ValueError('涂卡选项框不完整，请重新核对。')
        moved['omr_boxes'] = [shift(cell) for cell in cells]
        moved['bbox'] = shift(q.get('bbox') or q['write_box'])
        moved.pop('teacher_fill_levels', None)
    if q.get('ink_row_y') is not None:
        y = q['ink_row_y'] + dy
        if not 0 <= y <= 1:
            raise ValueError('书写行超出纸面，请减小移动距离。')
        moved['ink_row_y'] = round(y, 8)
    x, y, u, v = moved['write_box']
    moved.update(anchor=[(x + u) / 2, (y + v) / 2], layout_source='manual', layout_confirmed=True,
                 region_version=q.get('region_version', 0) + 1)
    moved.pop('auto_layout_note', None)
    return moved


def _prepare(project, payload):
    qs = project['questions']
    ids = payload.get('ids')
    page = payload.get('page')
    if (type(page) is not int or not 1 <= page <= len(project['blank'])
            or not isinstance(ids, list) or not ids or not all(isinstance(i, str) for i in ids)
            or len(set(ids)) != len(ids)):
        raise ValueError('请在同一面选择题目，题号不可重复。')
    chosen = set(ids)
    selected = [q for q in qs if q['id'] in chosen]
    if len(selected) != len(ids) or {q['id'] for q in selected} != chosen or any(q['page'] != page for q in selected):
        raise ValueError('选区包含其他页面或已不存在的题目，请重新选择。')
    if payload.get('action') == 'delete':
        if project.get('runs'):
            raise ValueError('已有批改记录，不能删除题目。')
        if payload.get('confirm_delete') is not True:
            raise ValueError('请先确认删除所选题目。')
        return [q for q in qs if q['id'] not in chosen], []
    if payload.get('action') == 'set_number_box':
        box = payload.get('box')
        if not isinstance(box, (list, tuple)) or len(box) != 4 or not valid_box(box):
            raise ValueError('题号框坐标无效。')
        rounded = [round(float(x), 5) for x in box]
        return [dict(q, number_bbox=rounded, layout_source='manual', layout_confirmed=True)
                if q['id'] in chosen else q for q in qs], []
    if payload.get('action') == 'move_number_boxes':
        dx, dy = payload.get('dx'), payload.get('dy')
        if (not all(type(v) in (int, float) and isfinite(v) and abs(v) <= 1 for v in (dx, dy))
                or not (round(dx, 8) or round(dy, 8))):
            raise ValueError('请设置有效的移动距离。')
        moved = {}
        for q in selected:
            b = q.get('number_bbox')
            if not valid_box(b):
                continue
            nb = [round(x + off, 5) for x, off in zip(b, (dx, dy, dx, dy))]
            if not valid_box(nb):
                raise ValueError('题号框移出纸面，请减小移动距离。')
            moved[q['id']] = nb
        return [dict(q, number_bbox=moved[q['id']], layout_source='manual', layout_confirmed=True)
                if q['id'] in moved else q for q in qs], []
    if payload.get('action') != 'move':
        raise ValueError('不支持的批量操作。')
    dx, dy = payload.get('dx'), payload.get('dy')
    if (not all(type(v) in (int, float) and isfinite(v) and abs(v) <= 1 for v in (dx, dy))
            or not (round(dx, 8) or round(dy, 8))):
        raise ValueError('请设置有效的移动距离。')
    if project.get('runs') and payload.get('sync_marks_only') is not True:
        raise ValueError('已有批改记录，请确认同步各批次批注并保留判分。')
    old_write = {q['id']: q.get('write_box') for q in selected}
    moved = {q['id']: _translate(q, dx, dy) for q in selected}
    new_qs = [moved.get(q['id'], q) for q in qs]
    latest = {run['submission']: i for i, run in enumerate(project.get('runs', ()))
              if run.get('revision') == project['revision'] and not run.get('comparison_only')}
    preview = project.copy()
    changes = []
    for i in latest.values():
        run = project['runs'][i]
        for j, row in enumerate(run['results']):
            if row['id'] in moved:
                q = moved[row['id']]
                preview['questions'] = [q]
                changes.append((i, j, row, synced_row(preview, run, row, q, old_write.get(row['id']))))
    return new_qs, changes


def apply_batch(session, payload):
    """Caller holds the workspace lock. Validate every row before the single checkpoint."""
    session._ensure_no_active_project_task('编辑题框')
    project = session.project
    token = layout_token(session)
    if payload.get('layout_token') != token:
        raise ValueError('项目或题框已变化，请刷新后重新选择。')
    undo = payload.get('action') == 'undo'
    if undo:
        saved = getattr(session, '_question_undo', None)
        if not saved or saved['token'] != token or saved['id'] != payload.get('undo_id'):
            raise ValueError('当前操作无法撤销，请重新核对题框。')
        questions = saved['questions']
        changes = []
        for i, j, before, after in saved['changes']:
            rows = project['runs'][i]['results']
            if j >= len(rows) or rows[j] != after:
                raise ValueError('批改记录已改变，无法撤销，以免覆盖教师修改。')
            changes.append((i, j, rows[j], before))
    else:
        questions, changes = _prepare(project, payload)

    previous = project.copy()
    dirty = session.dirty
    try:
        project['questions'] = questions
        project.pop('teacher_layout_approval', None)
        if undo and saved['approval']:
            project['teacher_layout_approval'] = saved['approval']
        if len(questions) != len(previous['questions']):
            project['revision'] += 1
        if changes:
            batches = set()
            for i, j, _, updated in changes:
                run = project['runs'][i]
                run['results'][j] = updated
                batches.add(project['submissions'][run['submission']].get('batch_id'))
            if project.get('print_jobs'):
                project['print_jobs'] = deepcopy(project['print_jobs'])
                invalidate_print_jobs(project, faces={changes[0][3]['page']}, batch_ids=batches,
                                      reason='批注位置已调整，请重新导出')
        session.dirty = True
        history = None if undo else dict(id=uuid4().hex, token=layout_token(session),
                                         questions=deepcopy(previous['questions']),
                                         approval=previous.get('teacher_layout_approval'),
                                         changes=deepcopy(changes))
        session.checkpoint()
    except Exception:
        for i, j, before, _ in changes:
            project['runs'][i]['results'][j] = before
        project.clear()
        project.update(previous)
        session.dirty = dirty
        raise
    session._question_undo = history
    return history['id'] if history else None
