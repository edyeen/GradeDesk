"""学生巩固卷、教师解析和回测项目共用排版，全部在内存中生成。"""
from dataclasses import dataclass
import re

import fitz

from core.learning import PAPER_SIZES
from core.stat_sheet import Canvas, INK, MM, MUTED
from core.targeted_practice import _project_from_pdf


_TITLE = '专项巩固练习'
_MARGIN = 12 * MM
_TOP = 88
_BOTTOM = 48
_GUTTER = 36
_LINE = 18
_WRITE = 24
_SPACE = 16
_SIZE = 11.5
_KEYS = ('subject', 'domain', 'skill', 'type', 'prompt', 'answer', 'explanation')
_RULE = (.62, .68, .72)


@dataclass
class _Part:
    number: int
    continued: bool
    lines: list
    writing: int

    @property
    def height(self):
        return _LINE * len(self.lines) + _writing_height(self.writing)


def _writing_height(rows):
    return rows * _WRITE + 6 if rows else 0


def _writing_rows(kind):
    # 不根据参考答案的字数改变学生卷，以免版面泄露作答线索。
    if re.search(r'选择|单选|多选|判断|正误|默写|填空|choice|true.?false|fill|dictation', kind, re.I):
        return 1
    if re.search(r'解答|应用|证明|计算|简答|分析|阅读|作文|写作|essay|explain|proof|solution', kind, re.I):
        return 4
    return 2


def _lines(text, font, width):
    """逐字量宽，保留选项分行和填空留白。英文优先在单词间换行。"""
    for paragraph in text.splitlines():
        paragraph = paragraph.expandtabs(4).strip()
        if not paragraph:
            continue
        widths = font.char_lengths(paragraph, _SIZE)
        start = 0
        while start < len(paragraph):
            end, used = start, 0
            while end < len(paragraph) and used + widths[end] <= width:
                used += widths[end]
                end += 1
            if end < len(paragraph):
                cut = end
                while cut > start and (paragraph[cut] in '。，、？！：；）”】,.?!;:)' or
                                       paragraph[cut-1] in '（“【(' or
                                       (paragraph[cut].isascii() and paragraph[cut].isalnum() and
                                        paragraph[cut-1].isascii() and paragraph[cut-1].isalnum())):
                    cut -= 1
                if cut > start:
                    end = cut
            yield paragraph[start:end].rstrip()
            start = end
            while start < len(paragraph) and paragraph[start].isspace():
                start += 1


def _parts(items, font, width, height, teacher):
    pages = [[]]
    capacity = height - _TOP - _BOTTOM
    remaining = capacity
    for n, item in enumerate(items, 1):
        lines = [('', s) for s in _lines(item['prompt'], font, width)]
        writing = 0 if teacher else _writing_rows(item['type'])
        if teacher:
            for label, key in (('答案', 'answer'), ('解析', 'explanation')):
                lines.extend((label, s) for s in _lines(item[key], font, width - 32))
        continued = False
        while lines:
            height_needed = len(lines) * _LINE + _writing_height(writing)
            if pages[-1] and height_needed > remaining:
                pages.append([])
                remaining = capacity
            if len(pages) > 200:
                raise ValueError('巩固练习超过 200 页，请缩短题面或解析后重试。')
            # 正常题整题换页。超长题续页保留题号，最后一段与作答区不得分开。
            take = len(lines)
            if height_needed > capacity:
                take = min(int(capacity // _LINE), len(lines) - 2)
            part = _Part(n, continued, lines[:take], writing if take == len(lines) else 0)
            pages[-1].append(part)
            remaining -= part.height + _SPACE
            lines = lines[take:]
            continued = True
    return pages


def _question(item, part, page, width, height, top, writing_top):
    left = _MARGIN + _GUTTER
    def box(x, y, u, v):
        return [x / width, y / height, u / width, v / height]
    area = box(left, writing_top, width - _MARGIN, writing_top + _WRITE * part.writing + 3)
    cx, cy = (area[0]+area[2])/2, (area[1]+area[3])/2
    return dict(id=f'Q{part.number}', label=str(part.number), group=_TITLE, page=page,
                type=item['type'], prompt=item['prompt'], answer=item['answer'],
                rubric=item['explanation'], needs_context=False, confirmed=False,
                layout_source='manual', layout_confirmed=True, bbox=area[:], write_box=area,
                number_bbox=box(_MARGIN, top, _MARGIN + 25, top + 18),
                prompt_bbox=box(left, top, width - _MARGIN, writing_top - 3),
                anchor=[cx, cy], mark_x=cx, mark_y=cy,
                learning_target={key: item[key] for key in ('subject', 'domain', 'skill')})


def _render(items, paper, teacher):
    if not isinstance(paper, str) or paper not in PAPER_SIZES:
        raise ValueError('巩固练习纸型请选择 A4 或 16K。')
    if not isinstance(items, list) or not 1 <= len(items) <= 10:
        raise ValueError('请提供 1 至 10 道巩固练习。')
    if type(teacher) is not bool:
        raise ValueError('请选择学生版或教师版。')
    for n, item in enumerate(items, 1):
        if not isinstance(item, dict) or any(not isinstance(item.get(k), str) or
                                             not item[k].strip() or '\x00' in item[k] for k in _KEYS):
            raise ValueError(f'第 {n} 题缺少完整的考点、题型、题面、答案或解析。')
    width, height = (v * MM for v in PAPER_SIZES[paper])
    margin, right = _MARGIN, width - _MARGIN
    x = margin + _GUTTER
    font = fitz.Font('china-s')
    pages = _parts(items, font, right - x - 2, height, teacher)
    accent = (.59, .20, .10) if teacher else (.02, .33, .32)
    tint = (.98, .92, .88) if teacher else (.88, .94, .93)
    edition = '教师版' if teacher else '学生版'
    questions = []
    with fitz.open() as doc:
        for index, parts in enumerate(pages, 1):
            page = doc.new_page(width=width, height=height)
            canvas = Canvas(page, font)
            text = canvas.text
            text(margin, 44, _TITLE, 19, accent)
            page.draw_rect((margin+126, 26, margin+176, 48), color=None, fill=accent)
            text(margin+134.5, 41.5, edition, 11, (1, 1, 1))
            if teacher:
                text(right-100, 42, '参考答案与解析', 13, accent)
                note = '供教师核对，请勿发给学生。'
            else:
                for start, label in ((right-225, '姓名'), (right-106, '学号')):
                    text(start, 43, label, 10, MUTED)
                    page.draw_line((start+26, 45), (start+106, 45), color=MUTED, width=.6)
                note = '请在每题下方的横线上作答。'
            text(margin, 65, f'共 {len(items)} 题    {note}', 9.5, MUTED)
            page.draw_line((margin, 75), (right, 75), color=accent, width=1.2)
            top = _TOP
            spare = height - _BOTTOM - top - sum(part.height for part in parts)
            spacing = min(32, spare / max(1, len(parts)-1))
            for part in parts:
                page.draw_rect((margin, top, margin+25, top+18), color=None, fill=tint)
                number = f'{part.number:02d}'
                text(margin + (25-font.text_length(number, 10))/2, top+13, number, 10, accent)
                if part.continued:
                    text(margin+8, top+32, '续', 9, MUTED)
                y = top
                previous = None
                for kind, line in part.lines:
                    if kind and kind != previous:
                        text(x, y+13, kind, 10, accent)
                    text(x + (32 if kind else 0), y+13, line, _SIZE, INK)
                    previous = kind
                    y += _LINE
                if part.writing:
                    y += 3
                    text(margin+8, y+_WRITE-3, '答', 9, MUTED)
                    for row in range(1, part.writing+1):
                        baseline = y + row * _WRITE
                        page.draw_line((x, baseline), (right, baseline), color=_RULE, width=.6)
                    questions.append(_question(items[part.number-1], part, index, width, height, top, y))
                top += part.height + spacing
            text(margin, height-27, '纸羽  /  '+edition, 9, MUTED)
            if index < len(pages) and pages[index][0].continued:
                notice = f'第 {parts[-1].number} 题续下页'
                text((width-font.text_length(notice, 9))/2, height-27, notice, 9, accent)
            folio = f'第 {index} / {len(pages)} 页'
            text(right-font.text_length(folio, 9), height-27, folio, 9, MUTED)
            canvas.finish()
        try:
            doc.subset_fonts()
        except (ValueError, ImportError, RuntimeError):
            pass
        return doc.tobytes(garbage=3, deflate=True), len(pages), questions


def practice_document(items, paper, teacher=False):
    """返回可打印的 PDF 字节及实际页数。"""
    data, count, _ = _render(items, paper, teacher)
    return data, count


def practice_project(items, paper):
    """创建未确认答案的独立回测项目，不读写路径。"""
    data, _, questions = _render(items, paper, False)
    project = _project_from_pdf(data, questions, PAPER_SIZES[paper], _TITLE)
    for page in project['blank']:
        width, height = page['native_size']
        page['header_box'] = [(width - _MARGIN - 235)/width, 20/height,
                              (width - _MARGIN + 6)/width, 59/height]
    return project
