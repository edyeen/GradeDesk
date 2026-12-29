"""主动重读教师示范卡。发送和采用分开确认，候选只在当前会话有效。"""
from copy import deepcopy
from threading import Event
from urllib.parse import urlsplit
from uuid import uuid4

from core.card_layout import default_card_rubric
from core.demo_answers import read_demo, validate_demo
from core.engine import upload_image
from core.image_store import image_base64_hash
from core.privacy import masked_source_page, suggestion_route as _model
from server import workflow_ops as wf
from server.question_batch import layout_token


def _pages(p):
    return [page for page in p.get('context', []) if page.get('answer_key')
            or page.get('teacher_demo') or page.get('card_paper')]


def _state(session):
    p = session.project
    pages = _pages(p)
    if (not p.get('card_mode') or not p.get('questions') or not pages or len(pages) != len(p['blank'])
            or any(not page.get('teacher_demo') or not page.get('answer_key')
                   or not (page.get('image') or page.get('image_ref')) for page in pages)):
        raise ValueError('请先导入完整的教师示范卡并核对题框。')
    validate_demo(p['questions'], pages)
    # 保存后内联图片会转成资源引用。按内容校验，既接受这种重开，也拦截同名替图。
    return (layout_token(session), tuple(map(image_base64_hash, pages)),
            tuple(map(image_base64_hash, p['blank'])), deepcopy(p.get('settings')),
            deepcopy([page.get('header_box') for page in pages + p['blank']]))


def preview(session):
    with session._lock:
        session._ensure_no_active_project_task('预览教师示范卡')
        state = _state(session)
        config = wf._answer_config(session)
        wf.validate_connection(config, '示范卡重读模型')
        rows = session.project['questions']
        sides = sorted({q['page'] for q in rows})
        pages = _pages(session.project)
        images = [upload_image(masked_source_page(pages[side-1], config,
                              card_template=session.project['blank'][side-1])) for side in sides]
        outbound = [{} for _ in pages]
        for side, data in zip(sides, images):
            outbound[side-1] = dict(image=data.split(',',1)[1])
        uid = uuid4().hex
        session._demo_preview = (uid, state, _model(config), outbound)
        session._demo_proposal = None
        return dict(preview_id=uid, model=config['model'], host=urlsplit(config.get('url') or '').hostname,
                    count=len(rows), bubbles=sum(bool(q.get('omr_boxes')) for q in rows),
                    sides=sides, images=images, compare_only=bool(session.project.get('runs')))


def _differences(rows, result):
    changes, same, skipped = [], 0, 0
    for q, candidate in zip(rows, result['questions']):
        before, after = str(q.get('answer') or ''), candidate.get('answer')
        if not after or q.get('context_status_error') or q.get('accepted_answers') or q.get('teacher_override_note'):
            skipped += 1
        elif before.strip() == after:
            same += 1
        else:
            changes.append(dict(id=q['id'], page=q['page'], before=before, after=after,
                                label='·'.join(str(q.get(k) or '') for k in ('group','label')).strip('·'),
                                confirmed=bool(q.get('confirmed')), question_type=q.get('type')))
    return changes, same, skipped


def start(session, tasks, payload):
    with session._lock:
        session._ensure_no_active_project_task('AI 重读示范卡')
        previewed = getattr(session, '_demo_preview', None)
        config = wf._answer_config(session)
        if (payload.get('consent') is not True or not previewed or payload.get('preview_id') != previewed[0]
                or _state(session) != previewed[1] or _model(config) != previewed[2]):
            raise ValueError('请先核对当前示范卡、发送范围和所选模型，确认后再发送。')
        wf.validate_connection(config, '示范卡重读模型')
        session._demo_preview = None
        project = session.project
        snapshot = previewed[1]
        rows = deepcopy(project['questions'])
        config.update(_cache_namespace='demo-reread-'+uuid4().hex, _cache={}, _cache_write=None)
        config.pop('_legacy_cache_namespace', None)
        config.pop('_review_fallback', None)
        # 只发送刚才逐面展示的遮罩图，不重新打开源文件或再次裁切。
        config.pop('_privacy_bands', None)

        def work(report, cancel):
            cancel = cancel or Event()
            records = []
            config['_cancel_event'] = cancel
            def before_send():
                with session._lock:
                    if (session.project is not project or snapshot != _state(session)
                            or _model(wf._answer_config(session)) != previewed[2]):
                        raise ValueError('示范卡、题单或模型已变化，已停止发送。')

            try:
                result = read_demo(config, rows, previewed[3], records.append, report, cancel,
                                   ai_reread=True, before_send=before_send)
            finally:
                with session._lock:
                    if records and session.project is project:
                        from core.privacy import suggestion_record
                        project.setdefault('records', []).extend(
                            suggestion_record(r, r.get('stage','示范卡 AI 重读'), config['model']) for r in records)
                        wf._checkpoint(session)
            with session._lock:
                if cancel.is_set() or result is None:
                    return None
                if session.project is not project or snapshot != _state(session):
                    raise ValueError('示范卡或答案已变化，未采用重读结果。')
                changes, same, skipped = _differences(rows, result)
                uid = uuid4().hex
                readonly = bool(project.get('runs'))
                if not readonly:
                    session._demo_proposal = (uid, snapshot, {c['id']:dict(c) for c in changes}, config['model'])
                return dict(proposal_id='' if readonly else uid, changes=changes, same=same,
                            skipped=skipped, compare_only=readonly)

        return wf._submit_project_task(session, tasks, 'analyze', work)


def apply_selected(session, payload):
    with session._lock:
        session._ensure_no_active_project_task('采用示范卡重读答案')
        if session.project.get('runs'):
            raise ValueError('已有批改结果，只能对照。请到第 2 步修改参考答案并重批对应题目。')
        saved = getattr(session, '_demo_proposal', None)
        if not saved or payload.get('proposal_id') != saved[0] or saved[1] != _state(session):
            raise ValueError('重读结果已过期，请重新核对示范卡和答案。')
        ids = payload.get('ids')
        if (not isinstance(ids, list) or not ids or not all(isinstance(k,str) and k in saved[2] for k in ids)
                or len(set(ids)) != len(ids)):
            raise ValueError('请逐题选择要采用的重读答案。')
        if any(saved[2][k]['before'] or saved[2][k]['confirmed'] for k in ids) and payload.get('replace') is not True:
            raise ValueError('所选题包含已有答案，请明确确认替换。')
        p = session.project
        previous, dirty = p.copy(), session.dirty
        rows = deepcopy(p['questions'])
        for q in rows:
            if q['id'] not in ids:
                continue
            answer = saved[2][q['id']]['after']
            if not q.get('rubric') or q['rubric'] == default_card_rubric(q,q.get('answer')):
                q['rubric'] = default_card_rubric(q,answer)
            q.pop('teacher_fill_levels', None)
            q.update(answer=answer, confirmed=False, needs_context=False, context_note='',
                     demo_answer_source='ai_reread')
        note = f'已采用 {len(ids)} 道示范卡重读答案，请到第 2 步核对答案和评分规则。'
        try:
            p.update(questions=rows, notes=note)
            p['drafts'] = [*p.get('drafts', []), dict(model=saved[3],data=dict(questions=deepcopy(rows),notes=note))]
            wf._invalidate(session)
            wf._checkpoint(session)
        except Exception:
            p.clear()
            p.update(previous)
            session.dirty = dirty
            raise
        session._demo_proposal = None
        return dict(state=session.state_summary(), count=len(ids))
