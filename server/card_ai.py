"""教师预览底图、请求 AI 建议、勾选应用。图像与待选结果不写进项目。"""
from copy import deepcopy
from threading import Event
from uuid import uuid4
from urllib.parse import urlsplit

from core import card_ai_layout as ai
from core.card_paper import _key
from core.engine import validate_questions
from core.layout_approval import approved, signature
from core.privacy import optional_edge_mask
from server import workflow_ops as wf
from server.question_batch import layout_token


def _state(session, token):
    project = session.project
    blank = project.get('blank', [])
    if (not project.get('card_mode') or len(blank) not in (1,2)
            or not all(p.get('student_card_template') for p in blank)):
        raise ValueError('请先导入学生整叠答题卡。')
    if project.get('runs') or approved(project):
        raise ValueError('题框已确认或已有批改结果，不能补定位。')
    if not token or token != layout_token(session):
        raise ValueError('题单已变化，请刷新后重新预览。')
    return (token, signature(project), optional_edge_mask(project.get('settings',{})))


def _model(config):
    return tuple(config.get(k) for k in ('provider','url','model'))


def preview(session, token):
    with session._lock:
        session._ensure_no_active_project_task('预览答题卡')
        state = _state(session, token)
        config = wf._answer_config(session)
        wf.validate_connection(config, '拆题模型')
        images = ai.previews(session.project['blank'],session.project['settings'])
        uid = uuid4().hex
        session._card_ai_preview = (uid,state,_model(config),images)
        session._card_ai_proposal = None
        host = urlsplit(str(config.get('url') or '')).hostname
        return dict(preview_id=uid,model=config.get('model'),host=host,
                    images=[ai.engine.upload_image(p) for p in images])


def _summary(q, old):
    def title(item):
        return '·'.join(str(item.get(k) or '') for k in ('group','label')).strip('·')
    kind = 'add' if not old else 'number' if (old.get('write_box')==q['write_box']
                                                and old.get('omr_boxes')==q.get('omr_boxes')) else 'box'
    return dict(id=q['id'],page=q['page'],kind=kind,before=title(old) if old else '',
                after=title(q),question_type=q.get('type'),
                **{k:q[k] for k in ('write_box','number_bbox','omr_boxes') if q.get(k)})


def start(session, tasks, payload):
    token = payload.get('layout_token')
    with session._lock:
        session._ensure_no_active_project_task('AI 补定位')
        state = _state(session,token)
        previewed = getattr(session,'_card_ai_preview',None)
        config = wf._answer_config(session)
        if (payload.get('consent') is not True or not previewed or payload.get('preview_id') != previewed[0]
                or state != previewed[1] or _model(config) != previewed[2]):
            raise ValueError('请先核对当前底图及所选模型，确认后再发送。')
        wf.validate_connection(config, '拆题模型')
        session._card_ai_preview = None
        project = session.project
        questions = deepcopy(project['questions'])
        images = previewed[3]

        def work(report,cancel):
            cancel = cancel or Event()
            records = []
            try:
                with session._lock:
                    if cancel.is_set():
                        return None
                    if session.project is not project or state != _state(session,token):
                        raise ValueError('底图已变化，未发送。')
                found = ai.locate(config,questions,images,report,cancel,records.append)
                if cancel.is_set():
                    return None
                report('正在本机核对印刷位置', .95)
                changes, skipped = ai.proposals(questions,images,found)
            finally:
                with session._lock:
                    if records and session.project is project:
                        project.setdefault('records',[]).extend(records)
                        wf._checkpoint(session)
            with session._lock:
                if cancel.is_set():
                    return None
                if session.project is not project or state != _state(session,token):
                    raise ValueError('答题卡已变化，请重新预览。')
                old = {q['id']:q for q in questions}
                uid = uuid4().hex
                session._card_ai_proposal = (uid,state,{q['id']:q for q in changes})
                return dict(proposal_id=uid,skipped_count=skipped,
                            changes=[_summary(q,old.get(q['id'])) for q in changes])

        return wf._submit_project_task(session,tasks,'analyze',work)


def _insert_new(rows, q):
    """只在同页同组按数字递增时插入缺题，保留所有原题的相对顺序。"""
    group, number = _key(q)
    neighbors = [(i,_key(other)[1]) for i,other in enumerate(rows) if other.get('page')==q['page']
                 and _key(other) and _key(other)[0]==group]
    if neighbors and all(label.isdigit() for _,label in neighbors):
        labels = [int(label) for _,label in neighbors]
        if labels == sorted(labels):
            rows.insert(next((i for i,label in neighbors if int(label)>int(number)),neighbors[-1][0]+1),q)
            return
    rows.append(q)


def apply_selected(session, payload):
    with session._lock:
        session._ensure_no_active_project_task('应用补定位')
        state = _state(session,payload.get('layout_token'))
        saved = getattr(session,'_card_ai_proposal',None)
        if not saved or state != saved[1] or payload.get('proposal_id') != saved[0]:
            raise ValueError('建议已过期，请重新核对底图。')
        ids = payload.get('ids')
        if (not isinstance(ids,list) or not ids or not all(isinstance(k,str) and k in saved[2] for k in ids)
                or len(set(ids)) != len(ids)):
            raise ValueError('请勾选有效的补定位建议。')
        project = session.project
        old, dirty = project.copy(), session.dirty
        rows = {q['id']:q for q in project['questions']}
        if len(rows) != len(project['questions']):
            raise ValueError('题目标识重复，请先核对。')
        types = payload.get('types',{})
        if not isinstance(types,dict) or not set(types).issubset(ids):
            raise ValueError('请检查新增题型。')
        for k,q in saved[2].items():
            if k in ids:
                if k not in rows and q.get('omr_boxes'):
                    if types.get(k) not in ('涂卡单选','涂卡多选'):
                        raise ValueError('请确认新增涂卡题为单选或多选。')
                    q = dict(q,type=types[k])
                rows[k] = q
        for k in ids:
            key = _key(rows[k])
            if not key or any(i!=k and _key(q) and _key(q)[1]==key[1] and _key(q)[0] in ('',key[0])
                              for i,q in rows.items()):
                raise ValueError('题号重复或缺少分组，原题框已保留。')
        # 校验器会重置 confirmed，只给它副本，不能动未勾选的题或教师改判。
        ordered = [rows.pop(q['id']) for q in project['questions']]
        for q in rows.values():
            _insert_new(ordered,q)
        validate_questions({'questions':deepcopy(ordered)},len(project['blank']))
        from core.card_gaps import clean_added_pairs
        templates = clean_added_pairs(project['blank'],ordered,rows.values())
        try:
            project.update(blank=templates,questions=ordered,notes=f'已核对并应用 {len(ids)} 项定位建议。请补充缺少的答案。')
            project.pop('teacher_layout_approval',None)
            wf._invalidate(session)
            wf._checkpoint(session)
        except Exception:
            project.clear()
            project.update(old)
            session.dirty = dirty
            raise
        session._card_ai_proposal = None
        session._question_undo = None
        return dict(questions=wf.get_questions_state(session),state=session.state_summary())
