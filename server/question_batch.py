"""Atomic, same-page edits to the Step 2 question layout."""
from copy import deepcopy
from hashlib import sha256
import json
from math import isfinite
from uuid import uuid4

from core.app_state import invalidate_print_jobs
from core.batching import corner_marks
from core.marks import valid_box


def layout_token(session):
    project = session.project
    # 只读核题与比较不可给旧作业补写 ID。生成标识、保存图片均不改变本会话的题框。
    state = [id(project), session.project_generation, project['revision'],
             project.get('teacher_layout_approval'), project.get('questions'), len(project.get('runs', ()))]
    return sha256(json.dumps(state, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def synced_row(preview, run, row, question):
    """Compute one new mark against a staged layout. Never override a manual mark."""
    version = question['region_version'] - 1
    if (row.get('region_stale') or row.get('answer_stale') or row.get('region_version', version) != version
            or run.get('coordinate_space') != 'template' or row.get('page') != question['page']):
        raise ValueError(f"题目 {question['id']} 存在已失效或跨页的旧结果，请先重批此题。")
    updated = row.copy()
    if not row.get('position_pending'):
        if row.get('manual_mark') and not valid_box(row.get('mark_box')):
            raise ValueError(f"题目 {question['id']} 的手动批注位置无效，请先核对。")
        updated.pop('corner_target', None)
        card = bool(question.get('omr_boxes'))
        if card and not (row.get('manual_mark') or row.get('teacher_position')):
            updated.pop('mark_box', None)
        corner_marks(preview, run, [updated])
        # 涂卡的圈、勾以实涂格为准，不能要求存在普通书写框右下角的坐标。
        if not valid_box(updated.get('mark_box' if card else 'corner_target')):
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


def move_card_cells(question, box):
    from core.layout import relative_box
    from core.omr import rect
    cells = question['omr_boxes']
    if not (isinstance(cells, list) and 2 <= len(cells) <= 8 and all(valid_box(cell) for cell in cells)):
        raise ValueError('涂卡选项框不完整，请重新识别空白卡。')
    # 旧版项目可能只改过外框，直接以实际选项的边界为原点，按原选项顺序缩放。
    source = rect(cells)
    moved = []
    for cell in cells:
        mapped = relative_box(cell, source, box)
        rounded = [round(v, 6) for v in mapped] if mapped else None
        if not valid_box(rounded):
            raise ValueError('选项框过小或超出纸面，请重新框选整组选项。')
        moved.append(rounded)
    question['omr_boxes'] = moved
    question['bbox'] = box[:]
    question.pop('teacher_fill_levels', None)


def _adjust(q, field, box):
    from core.layout import apply_manual_box
    if (field not in ('write_box', 'number_bbox') or not valid_box(q.get(field))
            or not valid_box(box) or any(type(n) not in (int, float) for n in box)):
        raise ValueError('题框无效或超出纸面，请重新调整。')
    box = [round(v, 8) for v in box]
    if not valid_box(box) or box == q[field]:
        raise ValueError('题框未移动或尺寸太小。')
    result = deepcopy(q)
    if field == 'write_box' and q.get('omr_boxes'):
        move_card_cells(result, box)
    apply_manual_box(result, field, box)
    if field == 'write_box' or q.get('omr_boxes'):
        result['region_version'] = q.get('region_version', 0) + 1
    return result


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
    if project.get('runs') and payload.get('sync_marks_only') is not True:
        raise ValueError('已有批改记录，请确认同步各批次批注并保留判分。')
    if payload.get('action') == 'adjust' and len(selected) == 1:
        moved = {ids[0]: _adjust(selected[0], payload.get('field'), payload.get('box'))}
    elif payload.get('action') == 'move':
        dx, dy = payload.get('dx'), payload.get('dy')
        if (not all(type(v) in (int, float) and isfinite(v) and abs(v) <= 1 for v in (dx, dy))
                or not (round(dx, 8) or round(dy, 8))):
            raise ValueError('请设置有效的移动距离。')
        moved = {q['id']: _translate(q, dx, dy) for q in selected}
    else:
        raise ValueError('不支持的批量操作。')
    if not project.get('runs') and any(p.get('student_card_template') for p in project['blank']):
        for q in selected:
            updated = moved[q['id']]
            updated['card_layout_edited'] = True
            if updated.get('number_bbox') != q.get('number_bbox'):
                updated.update(card_number_pending=True, card_number_source='pending', card_number_note='题号已修改，请核对')
    new_qs = [moved.get(q['id'], q) for q in qs]
    if payload.get('action') == 'adjust' and payload['field'] == 'number_bbox' and not selected[0].get('omr_boxes'):
        return new_qs, []
    latest = {run['submission']: i for i, run in enumerate(project.get('runs', ()))
              if run.get('revision') == project['revision'] and not run.get('comparison_only')}
    preview = dict(project, questions=new_qs)
    changes = []
    for i in latest.values():
        run = project['runs'][i]
        for j, row in enumerate(run['results']):
            if row['id'] in moved:
                q = moved[row['id']]
                changes.append((i, j, row, synced_row(preview, run, row, q)))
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
        if undo and 'card_snapshot' in saved:
            from core.layout_approval import signature
            digest, notes, replaced, old_notes = saved['card_snapshot']
            if previous.get('runs') or signature(previous) != digest or previous.get('notes') != notes:
                raise ValueError('答题卡已变化，不能撤销定位。')
            blank = list(previous['blank'])
            for index,page in replaced.items():
                blank[index] = page.copy()
            project.update(blank=blank,notes=old_notes)
            project['revision'] += 1
        elif len(questions) != len(previous['questions']):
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
