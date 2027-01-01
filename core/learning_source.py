"""原题与能力仅用于学情。用题目身份和原卷内容校验教师确认的关联。"""
from collections import Counter
from hashlib import sha256
import json
import re
import unicodedata

from core.image_store import image_base64, image_base64_hash
from core.learning_profile import _placeholder, _labels, english_subject


def is_card(project):
    return bool(project.get('card_mode') or any(
        p.get('student_card_template') for p in project.get('blank', ())))


def subject_name(project):
    name = (project.get('subject_pack') or {}).get('name')
    if not name:
        names = {q['learning_target'].get('subject') for q in project.get('questions', ())
                 if isinstance(q.get('learning_target'), dict)}
        if len(names) == 1:
            name = names.pop()
    return str(name or '通用').strip() or '通用'


def source_pages(project, saved=None):
    if not is_card(project):
        return 'exercise', []
    if saved and saved.get('source') == 'import':
        return 'import', saved.get('pages') or []
    pages = [p for p in project.get('context', ()) if p.get('card_paper')]
    kinds = {p['card_paper'] for p in pages}
    if kinds in ({'blank'}, {'student'}) and all(
            not p.get('teacher_demo') and not p.get('student_card_template') for p in pages):
        return ('student' if 'student' in kinds else 'paper'), pages
    return 'none', []


def _digest(data):
    return sha256(json.dumps(data, ensure_ascii=False, separators=(',', ':'),
                             sort_keys=True).encode()).hexdigest()


def _page_ids(pages):
    return [image_base64_hash(p) for p in pages]


def local_page_flags(project, pages):
    """已知学生来源随原图保留。重选同一张图或同一份 PDF 不会变回空白试题。"""
    from core.reference_pair import STUDENT_REFERENCE

    def private(page):
        return (page.get('learning_local_only') or page.get('teacher_demo') or
                page.get('student_card_template') or page.get('card_paper') == 'student' or
                page.get('answer_mode') == 'student' or page.get('reference_kind') == STUDENT_REFERENCE)

    try:
        groups = (project.get('context', ()), project.get('blank', ()),
                  (project.get('learning_source') or {}).get('pages', ()))
        blocked = {image_base64_hash(p) for group in groups for p in group if private(p)}
        return [bool(private(p) or image_base64_hash(p) in blocked) for p in pages]
    except (ValueError, OSError):
        return [True] * len(pages)


def mark_local_pages(project, pages):
    flags = local_page_flags(project, pages)
    return [dict(page, learning_local_only=True) if local else page for page, local in zip(pages, flags)]


def allows_paper_ai(project, source, pages):
    return source in ('paper', 'import') and bool(pages) and not any(local_page_flags(project, pages))


def paper_for_ai(project, source, pages, signature):
    """两个界面在发送前重查来源，只读取与已核对内容一致的图像快照。"""
    if not allows_paper_ai(project, source, pages):
        raise ValueError('学生试题只能在本机核对。请另选无个人信息的空白原卷。')
    copies = [dict(image=image_base64(p)) for p in pages]
    if fingerprint(project, source, copies) != signature:
        raise ValueError('原卷内容已变化，请重新核对。')
    return copies


def fingerprint(project, source, pages):
    """题号、大题、选项、答案、底图或原卷变化都需重新核对。"""
    fields = ('id', 'group', 'label', 'page', 'type', 'prompt', 'answer', 'accepted_answers',
              'option_letters', 'rubric', 'learning_target', 'curriculum_tags', 'knowledge_atoms')
    questions = [[*(q.get(k) for k in fields), len(q.get('omr_boxes') or ())]
                 for q in project.get('questions', ())]
    return _digest([project.get('project_id'), is_card(project), subject_name(project), questions,
                    _page_ids(project.get('blank', ())) if is_card(project) else [],
                    source, _page_ids(pages)])


def original_rows(project):
    questions = project.get('questions', ())
    ids = [q.get('id') for q in questions]
    if not ids or not all(isinstance(i, str) and i for i in ids) or len(set(ids)) != len(ids):
        raise ValueError('请先在第 2 步核对题目，确保每题有唯一编号。')
    card = is_card(project)
    subject = (project.get('subject_pack') or {}).get('name')
    rows = []
    for q in questions:
        tags = q.get('curriculum_tags') or {}
        target = q.get('learning_target') or {}
        domain, skill = target.get('domain'), target.get('skill')
        if (not domain and not card and (not subject or english_subject(subject))
                and tags.get('skill_domain') and tags.get('sub_skill')):
            domain, skill = tags['skill_domain'], tags['sub_skill']
        rows.append(dict(id=q['id'], label=str(q.get('label') or q['id']),
                         group=str(q.get('group') or ''), kind=str(q.get('type') or ''),
                         page=0 if card else int(q.get('page') or 1),
                         prompt='' if card else str(q.get('prompt') or ''),
                         domain='' if card else str(domain or ''), skill='' if card else str(skill or '')))
    return rows


def meaningful_prompt(prompt):
    """答案字母、涂卡占位符和纯编号均不足以用作练习题干。"""
    if _placeholder(prompt):
        return False
    compact = re.sub(r'\s+', '', unicodedata.normalize('NFKC', prompt))
    compact = re.sub(r'^(?:第?\d+(?:题|[.、:]))+', '', compact)
    return bool(len(compact) >= 3 and not re.fullmatch(
        r'(?:[A-H\d/、.,()①-⑳_\-]+|[（(]?(?:涂卡)?(?:单项?选[择题]*|多项?选[择题]*|选择题?|填空题?|判断题?)[）)]?'
        r'|略|同上|无题干|原题见卷|详见原卷|见原卷|待补充|待识别|无法识别|待核对)', compact, re.I))


def _value(row, field, limit):
    value = row.get(field, '')
    if not isinstance(value, str) or len(value) > limit or '\x00' in value:
        raise ValueError(f'题干或考点格式有误，请检查长度（最多 {limit} 字）。')
    return value.strip()


def validate_rows(project, source, pages, edits):
    card = is_card(project)
    if card and (source not in ('paper', 'import', 'student') or not pages or
                 any(not isinstance(p, dict) or p.get('teacher_demo') or p.get('student_card_template')
                     or not (p.get('image') or p.get('image_ref')) for p in pages)):
        raise ValueError('请先导入完整试题，示范卡、答题卡和答案表无法代替原卷。')
    originals = original_rows(project)
    if not isinstance(edits, list) or len(edits) != len(originals) or not all(
            isinstance(r, dict) and isinstance(r.get('id'), str) for r in edits):
        raise ValueError('原题没有覆盖全部题目，请逐题核对。')
    mapped = {r['id']: r for r in edits}
    if len(mapped) != len(originals) or set(mapped) != {r['id'] for r in originals}:
        raise ValueError('题目重复或遗漏，请重新核对原题。')
    for base in originals:
        row = mapped[base['id']]
        tag = ' · '.join(filter(None, (base['group'], base['label'])))
        if any(base[k] != row.get(k, base[k]) for k in ('group', 'label', 'kind')):
            raise ValueError(f'{tag} 题号或题型已变化，请重新核对。')
        page = row.get('page', base['page'])
        prompt = _value(row, 'prompt', 8000)
        if card and (type(page) is not int or not 1 <= page <= len(pages)):
            raise ValueError(f'{tag} 请指定原试题所在页。')
        domain, skill = _value(row, 'domain', 64), _value(row, 'skill', 96)
        if bool(domain) != bool(skill):
            raise ValueError(f'{tag} 能力与考点请一起填写，暂不确定可以同时留空。')
        if domain and not _labels(subject_name(project), domain, skill):
            raise ValueError(f'{tag} 请填写具体的能力和考点，或同时留空。')
        if (card or domain) and not meaningful_prompt(prompt):
            raise ValueError(f'{tag} 请补全原题题干及必要的选项和材料。')
        base.update(page=page if card else base['page'], prompt=prompt, domain=domain, skill=skill)
    return originals


def make_link(project, source, pages, edits):
    rows = validate_rows(project, source, pages, edits)
    signature = fingerprint(project, source, pages)
    return dict(source=source, pages=mark_local_pages(project, pages) if source == 'import' else [], rows=rows,
                signature=signature, confirmation=_digest([signature, rows]))


def confirmed_rows(project):
    link = project.get('learning_source')
    if not link:
        if is_card(project):
            raise ValueError('答题卡归档前请在第 5 步导入完整试题，逐题核对原题对应关系。')
        return []
    source, pages = source_pages(project, link)
    if source != link.get('source') or link.get('signature') != fingerprint(project, source, pages):
        raise ValueError('原卷或题目信息已变化，请在第 5 步重新核对原题和考点。')
    rows = validate_rows(project, source, pages, link.get('rows'))
    if _digest([link['signature'], rows]) != link.get('confirmation'):
        raise ValueError('原题对应关系已变化，请重新核对。')
    return rows


def archive_questions(project):
    """只构造归档副本，绝不回填到批改、定位或打印数据。"""
    rows = {r['id']: r for r in confirmed_rows(project)}
    subject = subject_name(project)
    result = []
    for q in project['questions']:
        row = rows.get(q['id'])
        if row:
            q = {**q, 'prompt': row['prompt'], 'learning_target': None, '_learning_unlabelled': not row['domain']}
            if row['domain']:
                q['learning_target'] = dict(subject=subject, domain=row['domain'], skill=row['skill'])
        result.append(q)
    return result


def import_pages(paths):
    from pathlib import Path
    import fitz
    from core import engine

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


def suggest_pdf_rows(rows, texts):
    """本地只建议有唯一印刷题号的文本行。同号、跨栏或解析不明的保留给教师。"""
    from core.card_paper import _key
    grouped = Counter(_key(row) for row in rows)
    labels = Counter(key[1] for key in map(_key, rows) if key)
    found = []
    group = ''
    for page, text in enumerate(texts, 1):
        for raw in text.splitlines():
            line = unicodedata.normalize('NFKC', raw).strip()
            heading = re.match(r'^([一二三四五六七八九十百]+)[、.]\s*', line)
            if heading:
                group = heading[1]
                continue
            m = re.match(r'^(\d{1,4}(?:\(\d+\))*)\s*[、.:]\s*(.+)$', line)
            if not m or re.search(r'\s\d{1,3}[、.]\s', m[2]) or re.search(r'(?:答案|解析)\s*[:：]', line):
                continue
            found.append(((group, m[1]), page, m[2].strip()))
    for row in rows:
        key = _key(row)
        if not key or grouped[key] != 1:
            continue
        options = [(p, s) for k, p, s in found if k == key or (
            not key[0] and k[1] == key[1] and labels[k[1]] == 1)]
        if len(options) == 1 and meaningful_prompt(options[0][1]) and len(options[0][1]) <= 8000:
            row.update(page=options[0][0], prompt=options[0][1])
    return rows
