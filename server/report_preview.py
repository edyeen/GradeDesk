"""Page-by-page review of the exact in-memory report used for export or printing."""
import base64
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import uuid

import fitz

from core.image_store import image_base64_hash


def _image_key(page):
    if page and ('image' in page or 'image_ref' in page):
        return page.get('name'), image_base64_hash(page)
    return None


def _blank_key(path):
    if not path:
        return None
    digest = hashlib.sha256()
    try:
        with Path(path).open('rb') as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b''):
                digest.update(block)
    except OSError as exc:
        raise ValueError('无法读取讲评空白稿，请重新选择并预览。') from exc
    return str(path), digest.hexdigest()


def report_signature(session, runs, scope, stats, paper, options, blank_path):
    """Revision alone misses replacement scans, changed registrations and manual edits."""
    project = session.project
    templates = []
    for page in project['blank']:
        clean = page.get('clean_reference') or {}
        templates.append((_image_key(page), _image_key(clean), page.get('pdf_mm'), clean.get('pdf_mm'),
                          page.get('header_box'), page.get('local_ocr'), page.get('answer_mode'),
                          page.get('report_teacher_sheet'), page.get('student_consensus'), page.get('teacher_layout'),
                          page.get('student_card_template'),
                          clean.get('student_consensus'), clean.get('teacher_layout')))
    # Samples may come from other batches even when statistics cover just one.
    submissions = [(s.get('id'), s.get('batch_id'), s.get('student_id'), s.get('student_name'),
                    s.get('student_binding_locked'), s.get('student_match_status'), s.get('mapping'),
                    s.get('excluded'), s.get('teacher_scored'),
                    [_image_key(p) for p in s.get('pages', [])] if not s.get('excluded') else [])
                   for s in project['submissions']]
    aligned = [(index, run['submission'], run.get('coordinate_space'), run.get('registrations'),
                [(side, _image_key(page)) for side, page in (run.get('review_pages') or {}).items()])
               for index, run in runs]
    key = (session.project_generation, project['revision'], templates, submissions, aligned,
           _blank_key(blank_path), scope, stats, paper, vars(options))
    return hashlib.sha256(json.dumps(key, ensure_ascii=False, default=str).encode()).digest()


@dataclass
class ReportPreview:
    signature: bytes
    pdf: bytes
    detail: dict
    page: int = 0
    token: str = ''

    def confirm(self, signature, preview_id, action):
        # A raw preview ID (including from older clients) is never consent.
        if signature != self.signature or not self.token or preview_id != 'confirmed:' + self.token:
            raise ValueError('讲评卷来源、内容或确认状态已变，请重新预览并逐页确认。')
        last_page = self.page == self.detail['pages']
        if (action == 'preview' and last_page) or (action != 'preview' and not last_page):
            raise ValueError('请按顺序预览并确认讲评卷的每一页。')

    def next_page(self):
        with fitz.open(stream=self.pdf, filetype='pdf') as doc:
            page = doc[self.page]
            scale = 2400 / max(page.rect.width, page.rect.height)
            pixmap = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
            image = base64.b64encode(pixmap.tobytes('png')).decode('ascii')
        self.page += 1
        self.token = uuid.uuid4().hex
        return {'path': '', 'detail': {**self.detail, 'preview_id': self.token,
                                       'preview_page': self.page, 'preview_image': image}}
