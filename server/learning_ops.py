"""Project-bound, explicitly confirmed learning sources and personal practice."""
import base64
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
import secrets

import fitz
from PIL import Image

from core import engine, learning_assist as assist, learning_source as src
from core.image_store import image_pil
from server.workflow_ops import _answer_config


@dataclass
class Source:
    token: str
    generation: int
    batch_id: str
    class_id: str
    source: str
    pages: list
    signature: str
    rows: list
    vocabulary: list
    confirmed: bool = False

    def view(self, project, rows=None):
        return dict(token=self.token, card=src.is_card(project), subject=src.subject_name(project),
                    source=self.source, pages=len(self.pages), confirmed=self.confirmed and rows is None,
                    rows=self.rows if rows is None else rows, vocabulary=self.vocabulary)


def _class_id(project, batch_id):
    for b in project.get('batches', ()):
        if b['id'] == batch_id and (b.get('classroom') or {}).get('id'):
            return b['classroom']['id']
    raise ValueError('请先为本批次关联班级。')


def _stage(session, token, batch_id=None):
    stage = getattr(session, '_learning_source', None)
    if (not token or not stage or stage.token != token or stage.generation != session.project_generation
            or (batch_id is not None and stage.batch_id != batch_id)
            or stage.class_id != _class_id(session.project, stage.batch_id)):
        raise ValueError('当前作业或批次已变化，请重新打开归档。')
    source, pages = src.source_pages(session.project, dict(source=stage.source, pages=stage.pages))
    if stage.signature != src.fingerprint(session.project, source, pages):
        raise ValueError('题目或试卷已变化，请重新打开归档核对。')
    return stage


def ensure_archive_stage(session, token, batch_id):
    if token:
        stage = _stage(session, token, batch_id)
        if not stage.confirmed or stage.rows != src.confirmed_rows(session.project):
            raise ValueError('请先保存并确认完整原题的对应关系。')


def _import(paths):
    pages, texts = [], []
    for value in paths:
        path = Path(value).expanduser()
        if (not path.is_absolute() or path.suffix.lower() not in (
                '.pdf', '.jpeg', '.jpg', '.png', '.bmp', '.tif', '.tiff', '.webp', '.heic', '.heif')):
            raise ValueError('请选择完整的原试题 PDF 或图片。')
        engine._check_file_size(path, path.stat().st_size)
        if path.suffix.lower() == '.pdf':
            # Use the same in-memory bytes for the text suggestions and the preview.
            data = path.read_bytes()
            engine._check_file_size(path, len(data))
            try:
                with fitz.open(stream=data, filetype='pdf') as doc:
                    if doc.needs_pass or not doc.page_count:
                        raise ValueError('请选择未加密且有内容的原试题。')
                    texts.extend(page.get_text(sort=True) for page in doc)
                values = engine.pdf_pages(data, '原试题.pdf')
            except (RuntimeError, fitz.FileDataError) as exc:
                raise ValueError('无法读取原试题，请检查 PDF 文件。') from exc
        else:
            values = engine.load_pages(path)
            texts.extend('' for _ in values)
        for page in values:
            pages.append(dict(image=page['image'], name=f'原试题第 {len(pages)+1} 页'))
    if not pages:
        raise ValueError('请导入完整的原试题。')
    return pages, texts


def prepare_source(session, batch_id, paths=None, token=None):
    with session.project_operation() as (project, generation, pid, _):
        with session._lock:
            class_id = _class_id(project, batch_id)
            if paths:
                _stage(session, token, batch_id)
                if not src.is_card(project):
                    raise ValueError('普通练习请直接核对当前题干。')
            else:
                rows = src.original_rows(project)
                source, pages = src.source_pages(project, project.get('learning_source'))
                confirmed = False
                if project.get('learning_source'):
                    try:
                        rows = src.confirmed_rows(project)
                        confirmed = True
                    except ValueError:
                        # The previous mapping is stale. Do not transfer old labels by position.
                        pass
        if paths:
            pages, texts = _import(paths)
            source, confirmed = 'import', False
        with session._lock:
            if not session.same_project_target(project, generation, pid):
                raise ValueError('当前项目已切换，请重新打开归档。')
            if paths:
                _stage(session, token, batch_id)
                rows = src.suggest_pdf_rows(src.original_rows(project), texts)
            vocabulary = session.class_register.learning_vocabulary(class_id, src.subject_name(project))
            stage = Source(secrets.token_hex(16), generation, batch_id, class_id, source, pages,
                           src.fingerprint(project, source, pages), rows, vocabulary, confirmed)
            session._learning_source = stage
            return stage.view(project)


def source_page(session, token, page):
    with session._lock:
        stage = _stage(session, token)
        if not 1 <= page <= len(stage.pages):
            raise ValueError('请选择有效的原题页。')
        preview = image_pil(stage.pages[page-1]).convert('RGB')
    preview.thumbnail((1650, 2250), Image.Resampling.LANCZOS)
    buffer = BytesIO()
    preview.save(buffer, 'JPEG', quality=90)
    return {'image': 'data:image/jpeg;base64,' + base64.b64encode(buffer.getvalue()).decode('ascii')}


def suggest_source(session, token, consent, prompts=None):
    if consent is not True:
        raise ValueError('请先核对发送范围并确认。')
    with session._lock:
        stage = _stage(session, token)
        rows = stage.rows
        if stage.source == 'exercise':
            # 教师可能已在核对框中删除敏感文字。禁止回退到未编辑的原始题干。
            if not isinstance(prompts, list) or len(prompts) != len(rows) or any(
                not isinstance(edit, dict) or edit.get('id') != row['id'] or
                not isinstance(edit.get('prompt'), str) or len(edit['prompt']) > 8000
                for edit, row in zip(prompts, rows)
            ):
                raise ValueError('请核对当前可发送的题干后再试。')
            rows = [dict(row, prompt=edit['prompt']) for row, edit in zip(rows, prompts)]
        config = _answer_config(session)
        subject = src.subject_name(session.project)
        if getattr(session, '_suggesting_source', None):
            raise ValueError('正在生成建议，请勿重复点击。')
        session._suggesting_source = token
    try:
        rows = assist.annotate(config, subject, stage.source, stage.pages, rows)
        with session._lock:
            return _stage(session, token).view(session.project, rows)
    finally:
        with session._lock:
            session._suggesting_source = None


def confirm_source(session, token, rows, confirmed):
    if confirmed is not True:
        raise ValueError('请逐题核对完整试题后再确认。')
    with session._lock:
        session._ensure_no_active_project_task('保存学情原题')
        stage = _stage(session, token)
        project = session.project
        link = src.make_link(project, stage.source, stage.pages, rows)
        old = project.get('learning_source')
        project['learning_source'] = link
        try:
            session.checkpoint()
        except Exception:
            if old is None:
                project.pop('learning_source', None)
            else:
                project['learning_source'] = old
            raise
        stage.rows = link['rows']
        stage.confirmed = True
        stage.token = secrets.token_hex(16)
        return stage.view(project)


def outdated_batches(session, class_id, records, student_id=None):
    """只比较当前打开作业有归档的批次，不扫描或改写其他项目。"""
    from hashlib import sha256
    from core.learning import assignment_snapshot
    project = getattr(session, 'project', {})
    pid = project.get('project_id')
    if not pid or not records:
        return set()
    aid = sha256(f'{pid}:{class_id}'.encode()).hexdigest()
    archived = [r for r in records if r['assignment_id'] == aid]
    batches = {r['batch_id'] for r in archived}
    if not batches:
        return set()
    room = next((c for c in session.class_register.list(include_archived=True) if c['id'] == class_id), None)
    if not room:
        return batches
    fields = ('student_id', 'question_id', 'prompt', 'expected', 'verdict', 'transcription', 'is_blank')
    # 旧英语项目可仅有能力维度、具体考点，atom_key 为空。旧原子也可用显示名作为考点。
    def atom_signature(atom):
        return tuple(atom.get(k) or '' for k in ('atom_key', 'atom_type', 'atom_label', 'skill_domain', 'sub_skill'))
    atom_keys = {(a['batch_id'], a['student_id'], a['question_id'], atom_signature(a))
                 for a in session.class_register.atom_records(class_id, student_id or None)
                 if a['assignment_id'] == aid}
    def compare(rows):
        return {tuple(r[k] for k in fields) for r in rows if not student_id or r['student_id'] == student_id}
    stale = set(batches)
    for batch in project.get('batches', ()):
        bid = batch['id']
        if bid not in batches:
            continue
        old = [r for r in archived if r['batch_id'] == bid]
        try:
            _, current, _ = assignment_snapshot(project, batch, room, old[0]['assignment_name'], old[0]['date'])
            expected_atoms = {(bid, r['student_id'], r['question_id'], atom_signature(a))
                              for r in current if not student_id or r['student_id'] == student_id
                              for a in r.get('atom_evidence', ())}
            if compare(old) == compare(current) and expected_atoms == {a for a in atom_keys if a[0] == bid}:
                stale.discard(bid)
        except (OSError, ValueError):
            continue
    return stale


def _topic(session, class_id, student_id, key):
    from core.learning_profile import personal_profile
    db = session.class_register
    room = next((c for c in db.list() if c['id'] == class_id), None)
    if not room or not student_id or not any(r['id'] == student_id for r in room['students']):
        raise ValueError('请在当前班级中选择一位学生。')
    records = db.learning_records(class_id, student_id)
    if outdated_batches(session, class_id, records, student_id):
        raise ValueError('当前作业与学情记录不一致，请先回到第 5 步重新归档。')
    profile = personal_profile(records, db.atom_records(class_id, student_id))
    target = next((t for t in profile['targets'] if t['key'] == key), None)
    if not target:
        raise ValueError('该学生的考点已变化，请刷新后重新选择。')
    return {k: target[k] for k in ('subject', 'domain', 'skill')}


def generate_practice(session, *, class_id, student_id, key, count, level, consent, local=False):
    from core.fraction_practice import make_items, supports, issue
    if not local and consent is not True:
        raise ValueError('请先确认只发送所选的学科、能力、考点、学段和题量。')
    if type(count) is not int or not 1 <= count <= 10:
        raise ValueError('请选择 1 至 10 题。')
    with session._lock:
        topic = _topic(session, class_id, student_id, key)
        if getattr(session, '_creating_practice', False):
            raise ValueError('正在出题，请勿重复点击。')
        if local and not supports(**topic):
            raise ValueError('当前考点暂不支持本机出题。')
        config = None if local else _answer_config(session)
        generation = session.project_generation
        session._creating_practice = True
    try:
        items = (make_items(**topic, count=count) if local else
                 assist.create_practice(config, **topic, count=count, level=level))
        with session._lock:
            if generation != session.project_generation:
                raise ValueError('作业已切换，请重新选择考点。')
            _topic(session, class_id, student_id, key)
            token = secrets.token_hex(16)
            session._practice_draft = (generation, token, class_id, student_id, key, count)
            return dict(token=token, items=items, issues=[issue(item) for item in items])
    finally:
        with session._lock:
            session._creating_practice = False


def export_practice(session, *, token, class_id, student_id, key, items, paper, kind, path, confirmed):
    from core.practice_output import practice_document, practice_project
    from core.project_store import _write_atomic, write_project
    from core.image_store import asset_directory
    from core.subjects import BUILTINS
    from core.fraction_practice import issue
    if confirmed is not True:
        raise ValueError('请核对练习题、答案和解析后再导出。')
    dest = Path(path).expanduser()
    extension = '.gradedesk.json' if kind == 'project' else '.pdf'
    if (not dest.is_absolute() or dest.is_symlink() or not dest.name.lower().endswith(extension)
            or kind not in ('project', 'teacher', 'student')):
        raise ValueError(f'请选择本机的 {extension} 保存路径。')
    with session._lock:
        if getattr(session, '_practice_draft', None) != (
                session.project_generation, token, class_id, student_id, key, len(items)):
            raise ValueError('练习草稿已变化，请重新选择学生和考点。')
        topic = _topic(session, class_id, student_id, key)
        checked = assist.reviewed_items(items, topic)
        for i, item in enumerate(checked, 1):
            if reason := issue(item):
                raise ValueError(f'第 {i} 题请再核对。{reason}')
    if kind == 'project':
        if dest.exists() or asset_directory(dest).exists():
            raise ValueError('为保留原作业，请另选新文件名保存回测项目。')
        project = practice_project(checked, paper)
        pack = next((p for p in BUILTINS if p['name'] == topic['subject']), None)
        if pack:
            project['subject_pack'] = dict(pack)
        write_project(dest, project)
        pages = len(project['blank'])
    else:
        data, pages = practice_document(checked, paper, teacher=kind == 'teacher')
        _write_atomic(dest, data)
    return dict(path=str(dest), pages=pages, count=len(checked))
