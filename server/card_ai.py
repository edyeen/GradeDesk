"""教师预览底图、请求 AI 建议、勾选应用。图像与待选结果不写进项目。"""
from copy import deepcopy
from threading import Event
from uuid import uuid4
from urllib.parse import urlsplit

from core import card_ai_layout as ai
from core.card_paper import _key
from core.engine import validate_questions
from core.image_store import image_base64
from core.layout_approval import approved, signature
from core.privacy import optional_edge_mask, suggestion_route as _model
from server import workflow_ops as wf
from server.question_batch import layout_token


def _read_only(project):
    return bool(project.get('runs') or approved(project))


def _state(session, token, redo):
    project = session.project
    blank = project.get('blank', [])
    if type(redo) is not bool or not project.get('card_mode') or len(blank) not in (1,2):
        raise ValueError('请先导入一份单面或双面答题卡。')
    student = [bool(p.get('student_card_template')) for p in blank]
    if any(student) != all(student) or (not redo and not all(student)):
        raise ValueError('请先导入学生整叠答题卡。')
    if not redo and _read_only(project):
        raise ValueError('题框已确认或已有批改结果，不能补定位。')
    if not token or token != layout_token(session):
        raise ValueError('题单已变化，请刷新后重新预览。')
    return dict(token=token, signature=signature(project), privacy=optional_edge_mask(project.get('settings',{})),
                headers=deepcopy([p.get('header_box') for p in blank]), student=student, redo=redo)


def preview(session, token, *, redo=False):
    with session._lock:
        session._ensure_no_active_project_task('预览答题卡')
        state = _state(session, token, redo)
        config = wf._answer_config(session)
        wf.validate_connection(config, '拆题模型')
        images = ai.previews(session.project['blank'],session.project['settings'])
        uid = uuid4().hex
        session._card_ai_preview = (uid,state,_model(config),images)
        session._card_ai_proposal = None
        host = urlsplit(str(config.get('url') or '')).hostname
        return dict(preview_id=uid,model=config.get('model'),host=host,redo=redo,
                    read_only=_read_only(session.project),
                    images=[ai.engine.upload_image(p) for p in images])


def _summary(q, old, locked='', *, keep=False):
    def title(item):
        return '·'.join(str(item.get(k) or '') for k in ('group','label')).strip('·')
    kind = 'keep' if keep else 'add' if not old else 'number' if (old.get('write_box')==q['write_box']
                                                and old.get('omr_boxes')==q.get('omr_boxes')) else 'box'
    before = {'old_'+k:old[k] for k in ('write_box','number_bbox','omr_boxes') if old and old.get(k)}
    return dict(id=q['id'],page=q['page'],kind=kind,before=title(old) if old else '',
                after=title(q),question_type=q.get('type'),locked=locked,**before,
                **{k:q[k] for k in ('write_box','number_bbox','omr_boxes') if q.get(k)})


def start(session, tasks, payload):
    token = payload.get('layout_token')
    with session._lock:
        session._ensure_no_active_project_task('AI 定位')
        previewed = getattr(session,'_card_ai_preview',None)
        redo = previewed[1]['redo'] if previewed else False
        state = _state(session,token,redo)
        config = wf._answer_config(session)
        if (payload.get('consent') is not True or not previewed or payload.get('preview_id') != previewed[0]
                or state != previewed[1] or _model(config) != previewed[2]):
            raise ValueError('请先核对当前底图及所选模型，确认后再发送。')
        wf.validate_connection(config, '拆题模型')
        session._card_ai_preview = None
        project = session.project
        questions = deepcopy(project['questions'])
        images = previewed[3]
        readonly = _read_only(project)

        def current():
            return (session.project is project and state == _state(session,token,redo)
                    and _model(wf._answer_config(session)) == previewed[2])

        def before_send():
            with session._lock:
                if not current():
                    raise ValueError('底图或模型已变化，已停止发送。')

        def work(report,cancel):
            cancel = cancel or Event()
            records = []
            try:
                found = ai.locate(config,questions,images,report,cancel,records.append,
                                  redo=redo,before_send=before_send)
                if cancel.is_set():
                    return None
                report('正在本机核对印刷位置', .95)
                if redo:
                    from core.card_layout_redo import compare
                    pairs, skipped = compare(questions,images,found)
                else:
                    changes, skipped = ai.proposals(questions,images,found)
                    pairs = [(q,'') for q in changes]
            finally:
                with session._lock:
                    if records and session.project is project:
                        project.setdefault('records',[]).extend(records)
                        wf._checkpoint(session)
            with session._lock:
                if cancel.is_set():
                    return None
                if not current():
                    raise ValueError('答题卡或模型已变化，请重新预览。')
                old = {q['id']:q for q in questions}
                uid = uuid4().hex
                editable = {q['id']:q for q,reason in pairs if not reason and not readonly}
                summaries = [_summary(q,old.get(q['id']),reason or ('仅对照' if readonly else ''))
                             for q,reason in pairs]
                if redo:
                    matched = {q['id'] for q,_ in pairs}
                    summaries.extend(_summary(q,q,'未匹配，保留原题',keep=True) for q in questions
                                     if q['id'] not in matched and ai.valid_box(q.get('write_box')))
                session._card_ai_proposal = (uid,state,editable,previewed[2])
                return dict(proposal_id=uid,skipped_count=skipped,changes=summaries)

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
        session._ensure_no_active_project_task('应用定位建议')
        saved = getattr(session,'_card_ai_proposal',None)
        if _read_only(session.project):
            raise ValueError('已有批改结果或已确认题框，只允许对照。')
        if (not saved or payload.get('proposal_id') != saved[0]
                or _state(session,payload.get('layout_token'),saved[1]['redo']) != saved[1]
                or _model(wf._answer_config(session)) != saved[3]):
            raise ValueError('建议已过期，请重新核对底图。')
        ids = payload.get('ids')
        if (not isinstance(ids,list) or not ids or not all(isinstance(k,str) and k in saved[2] for k in ids)
                or len(set(ids)) != len(ids)):
            raise ValueError('请勾选有效的定位建议。')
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
            if not key or any(i!=k and _key(q) and _key(q)[1]==key[1] and (not key[0] or _key(q)[0] in ('',key[0]))
                              for i,q in rows.items()):
                raise ValueError('题号重复或缺少分组，原题框已保留。')
        # 校验器会重置 confirmed，只给它副本，不能动未勾选的题或教师改判。
        ordered = [rows.pop(q['id']) for q in project['questions']]
        for q in rows.values():
            _insert_new(ordered,q)
        validate_questions({'questions':deepcopy(ordered)},len(project['blank']))
        from core.card_gaps import clean_added_pairs
        templates = clean_added_pairs(project['blank'],ordered,rows.values())
        # 保存时资源库会删除不再引用的旧图。只为实际清理过的底图保留一次内存撤销副本。
        replaced = {}
        for i,page in enumerate(project['blank']):
            if templates[i] is not page:
                replaced[i] = dict(page,image=image_base64(page))
                replaced[i].pop('image_ref',None)
        try:
            project.update(blank=templates,questions=ordered,notes=f'已核对并应用 {len(ids)} 项定位建议。请补充缺少的答案。')
            project.pop('teacher_layout_approval',None)
            wf._invalidate(session)
            history = dict(id=uuid4().hex,token=layout_token(session),questions=deepcopy(old['questions']),
                           approval=old.get('teacher_layout_approval'),changes=[],
                           card_snapshot=(signature(project),project['notes'],replaced,old.get('notes','')))
            wf._checkpoint(session)
        except Exception:
            project.clear()
            project.update(old)
            session.dirty = dirty
            raise
        session._card_ai_proposal = None
        session._question_undo = history
        return dict(questions=wf.get_questions_state(session),state=session.state_summary(),undo_id=history['id'])
