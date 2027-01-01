"""Local class register and roster import."""

from contextlib import closing
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import sys
import unicodedata
import uuid
import xml.etree.ElementTree as ET
import zipfile


def register_path():
    location = os.environ.get('LOCALAPPDATA')
    return (Path(location) if location else Path.home() / '.config') / 'GradeDesk' / 'classrooms.sqlite3'


class ClassRegister:
    def __init__(self, path):
        self.path = Path(path)

    def connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("""CREATE TABLE IF NOT EXISTS classes (
                id TEXT PRIMARY KEY, name TEXT COLLATE NOCASE UNIQUE NOT NULL,
                archived INTEGER NOT NULL DEFAULT 0, students TEXT NOT NULL DEFAULT '[]'
            )""")
            conn.execute('PRAGMA foreign_keys=ON')
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS assignments (
                    assignment_id TEXT PRIMARY KEY, class_id TEXT NOT NULL REFERENCES classes(id),
                    project_id TEXT NOT NULL, name TEXT NOT NULL, date TEXT NOT NULL,
                    total_questions INTEGER NOT NULL, source_summary TEXT NOT NULL,
                    UNIQUE(project_id,class_id)
                );
                CREATE TABLE IF NOT EXISTS student_records (
                    assignment_id TEXT NOT NULL REFERENCES assignments(assignment_id) ON DELETE CASCADE,
                    student_id TEXT NOT NULL, student_name TEXT NOT NULL, batch_id TEXT NOT NULL,
                    question_id TEXT NOT NULL, ordinal INTEGER NOT NULL, question_type TEXT NOT NULL,
                    prompt TEXT NOT NULL, expected TEXT NOT NULL, transcription TEXT NOT NULL,
                    is_blank INTEGER NOT NULL, verdict TEXT NOT NULL, error_tag TEXT NOT NULL,
                    reviewed INTEGER NOT NULL, manual_tag INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY(assignment_id,student_id,question_id)
                );
                CREATE INDEX IF NOT EXISTS records_batch ON student_records(assignment_id,batch_id);
                CREATE TABLE IF NOT EXISTS student_atom_records (
                    id INTEGER PRIMARY KEY, class_id TEXT NOT NULL REFERENCES classes(id),
                    student_id TEXT NOT NULL, assignment_id TEXT NOT NULL REFERENCES assignments(assignment_id) ON DELETE CASCADE,
                    batch_id TEXT NOT NULL, question_id TEXT NOT NULL,
                    grade_band TEXT NOT NULL, competency TEXT NOT NULL, skill_domain TEXT NOT NULL,
                    sub_skill TEXT NOT NULL, cognitive_level TEXT NOT NULL, theme TEXT NOT NULL,
                    atom_type TEXT NOT NULL, atom_key TEXT NOT NULL, atom_label TEXT NOT NULL,
                    expected TEXT NOT NULL, actual TEXT NOT NULL, is_correct INTEGER NOT NULL,
                    error_subtype TEXT NOT NULL, recorded_at TEXT NOT NULL,
                    target_word TEXT NOT NULL, dictation_hint TEXT NOT NULL,
                    UNIQUE(assignment_id,batch_id,student_id,question_id,atom_key)
                );
                CREATE INDEX IF NOT EXISTS atoms_class ON student_atom_records(class_id,student_id);
                CREATE INDEX IF NOT EXISTS atoms_batch ON student_atom_records(assignment_id,batch_id);
            """)
        except Exception:
            conn.close()
            raise
        return conn

    def list(self, include_archived=False):
        if not self.path.exists():
            return []
        sql = 'SELECT * FROM classes' if include_archived else 'SELECT * FROM classes WHERE archived=0'
        with closing(self.connect()) as conn:
            return [{**dict(row), 'students': json.loads(row['students'])}
                    for row in conn.execute(sql + ' ORDER BY archived, name')]

    def save_name(self, name, class_id=None):
        name = name.strip()
        if not name:
            raise ValueError('请输入班级名称。')
        try:
            with closing(self.connect()) as conn, conn:
                if class_id is None:
                    class_id = uuid.uuid4().hex
                    conn.execute('INSERT INTO classes(id,name) VALUES (?,?)', (class_id, name))
                else:
                    conn.execute('UPDATE classes SET name=? WHERE id=?', (name, class_id))
        except sqlite3.IntegrityError as exc:
            raise ValueError('已有同名班级（包括已归档班级）。') from exc
        return class_id

    def archive(self, class_id, archived):
        with closing(self.connect()) as conn, conn:
            conn.execute('UPDATE classes SET archived=? WHERE id=?', (int(archived), class_id))

    def replace_students(self, classroom, students):
        with closing(self.connect()) as conn, conn:
            result = conn.execute('UPDATE classes SET students=? WHERE id=? AND archived=0 AND students=?',
                                  (json.dumps(students, ensure_ascii=False), classroom['id'],
                                   json.dumps(classroom['students'], ensure_ascii=False)))
            if result.rowcount != 1:
                raise ValueError('班级名单已在其他窗口更新。请刷新后重试。')

    def batch_import_classes(self, entries, *, allow_conflicts=False):
        """Atomically create or update multiple classes and import their rosters."""
        if not entries:
            raise ValueError('没有可导入的班级工作表。')
        try:
            with closing(self.connect()) as conn, conn:
                conn.execute('BEGIN IMMEDIATE')
                existing_rows = conn.execute('SELECT id, name, archived, students FROM classes').fetchall()
                existing_by_key = {
                    sqlite_nocase_key(row['name']): {
                        **dict(row),
                        'students': json.loads(row['students']),
                    }
                    for row in existing_rows
                }
                seen_keys = {}
                prepared = []
                conflict_details = []
                for entry in entries:
                    sheet_name = str(entry.get('sheet_name') or entry.get('class_name') or '').strip()
                    raw_name = entry.get('class_name') if entry.get('class_name') is not None else sheet_name
                    class_name = str(raw_name).strip()
                    if not class_name:
                        raise ValueError('班级名称不能为空。')
                    key = sqlite_nocase_key(class_name)
                    if key in seen_keys:
                        raise ValueError(f'批量导入中包含重复的班级名称：「{class_name}」与「{seen_keys[key]}」。')
                    seen_keys[key] = sheet_name or class_name
                    raw_incoming = list(entry.get('students') or ())
                    incoming, _ = summarize_roster_rows(raw_incoming)
                    if not incoming:
                        raise ValueError(f'工作表「{sheet_name or class_name}」没有可导入的学生。')
                    seen_numbers = set()
                    for student in incoming:
                        number = student['number']
                        if number:
                            number_key = unicodedata.normalize('NFKC', number).casefold()
                            if number_key in seen_numbers:
                                raise ValueError(f'工作表「{sheet_name or class_name}」存在重复学号：{number}')
                            seen_numbers.add(number_key)
                    existing = existing_by_key.get(key)
                    # Check planned imports against the locked rows before reconciling any IDs.
                    # Legacy callers can still submit raw rows without a preview.
                    if 'action' in entry or 'existing_class_id' in entry:
                        _check_batch_target(entry, existing)
                    if existing and existing['archived']:
                        raise ValueError(
                            f'已有同名的已归档班级「{existing["name"]}」，请先恢复该班级或修改工作表名称。'
                        )
                    if existing:
                        previous = existing['students']
                        conflicts = roster_number_conflicts(previous, incoming)
                        if conflicts and not allow_conflicts:
                            sample = '、'.join(
                                f"{c['number']}号（原：{c['previous_name']} → 新：{c['incoming_name']}）"
                                for c in conflicts[:3]
                            )
                            extra = f' 等共 {len(conflicts)} 处' if len(conflicts) > 3 else ''
                            conflict_details.append(f'「{existing["name"]}」：{sample}{extra}')
                        prepared.append((entry, class_name, existing, previous, incoming, conflicts))
                    else:
                        prepared.append((entry, class_name, None, [], incoming, []))

                if conflict_details:
                    raise ValueError(
                        '以下班级存在学号冲突：' + '；'.join(conflict_details)
                        + '。已阻止导入以防止成绩归档错配，请核对工作表与班级是否对应。'
                    )

                results = []
                for entry, class_name, existing, previous, incoming, conflicts in prepared:
                    merged = reconcile_students(previous, incoming)
                    payload = json.dumps(merged, ensure_ascii=False)
                    if existing:
                        updated = conn.execute(
                            'UPDATE classes SET students=? WHERE id=? AND archived=0',
                            (payload, existing['id']),
                        )
                        if updated.rowcount != 1:
                            raise ValueError(f'班级「{existing["name"]}」状态已变更，请刷新后重试。')
                        results.append({
                            'id': existing['id'],
                            'name': existing['name'],
                            'sheet': entry.get('sheet_name') or existing['name'],
                            'action': 'updated',
                            'count': len(merged),
                            'duplicates_removed': int(entry.get('duplicates_removed', 0)),
                            'source_columns': list(entry.get('source_columns', ())),
                            'conflicts': conflicts,
                        })
                    else:
                        class_id = uuid.uuid4().hex
                        conn.execute(
                            'INSERT INTO classes(id,name,archived,students) VALUES (?,?,0,?)',
                            (class_id, class_name, payload),
                        )
                        results.append({
                            'id': class_id,
                            'name': class_name,
                            'sheet': entry.get('sheet_name') or class_name,
                            'action': 'created',
                            'count': len(merged),
                            'duplicates_removed': int(entry.get('duplicates_removed', 0)),
                            'source_columns': list(entry.get('source_columns', ())),
                            'conflicts': [],
                        })
                return results
        except sqlite3.IntegrityError as exc:
            raise ValueError('批量导入时检测到同名班级冲突（包括已归档班级），请刷新后重试。') from exc

    def archive_batch(self, assignment, batch_id, rows):
        """Replace a batch snapshot and preserve confirmed tags on unchanged answers."""
        with closing(self.connect()) as conn, conn:
            conn.execute('BEGIN IMMEDIATE')
            cls=conn.execute('SELECT students FROM classes WHERE id=?',(assignment['class_id'],)).fetchone()
            if not cls:raise ValueError('找不到该班级。')
            roster={s['id'] for s in json.loads(cls['students'])}
            if any(r['student_id'] not in roster for r in rows):
                raise ValueError('有学生已不在当前名单，请核对配对。')
            aid=assignment['assignment_id']
            current=conn.execute('SELECT source_summary FROM assignments WHERE assignment_id=?',(aid,)).fetchone()
            elsewhere={r['student_id'] for r in conn.execute(
                'SELECT DISTINCT student_id FROM student_records WHERE assignment_id=? AND batch_id<>?',(aid,batch_id))}
            if elsewhere.intersection(r['student_id'] for r in rows):
                raise ValueError('有学生已在同一作业的另一批次归档。请先核对并更新原批次配对。')
            if rows and elsewhere and current and current['source_summary']!=assignment['source_summary']:
                raise ValueError('题目或答案已更新。请先清除其他批次的旧归档，再按本版答案重批并归档。')
            old={(r['student_id'],r['question_id']):r for r in conn.execute(
                'SELECT * FROM student_records WHERE assignment_id=? AND batch_id=?',(aid,batch_id))}
            if rows:conn.execute("""INSERT INTO assignments VALUES (:assignment_id,:class_id,:project_id,:name,:date,:total_questions,:source_summary)
                 ON CONFLICT(assignment_id) DO UPDATE SET name=excluded.name,date=excluded.date,
                 total_questions=excluded.total_questions,source_summary=excluded.source_summary""",assignment)
            prior_atoms={(r['student_id'],r['question_id'],r['atom_key']):r['recorded_at'] for r in conn.execute(
                'SELECT * FROM student_atom_records WHERE assignment_id=? AND batch_id=?',(aid,batch_id))}
            conn.execute("""DELETE FROM student_atom_records WHERE batch_id=? AND assignment_id IN
                 (SELECT assignment_id FROM assignments WHERE project_id=?)""",(batch_id,assignment['project_id']))
            recorded_at=conn.execute("SELECT strftime('%Y-%m-%dT%H:%M:%fZ','now')").fetchone()[0]
            conn.execute("""DELETE FROM student_records WHERE batch_id=? AND assignment_id IN
                 (SELECT assignment_id FROM assignments WHERE project_id=?)""",(batch_id,assignment['project_id']))
            for row in rows:
                previous=old.get((row['student_id'],row['question_id']))
                manual=bool(previous and previous['manual_tag'] and all(
                    previous[k]==row[k] for k in ('verdict','transcription','expected','prompt','is_blank')))
                tag=previous['error_tag'] if manual else row['error_tag']
                conn.execute("""INSERT INTO student_records VALUES
                    (:assignment_id,:student_id,:student_name,:batch_id,:question_id,:ordinal,:question_type,
                     :prompt,:expected,:transcription,:is_blank,:verdict,:error_tag,1,:manual_tag)""",
                    {**row,'assignment_id':aid,'batch_id':batch_id,'error_tag':tag,'manual_tag':int(manual)})
                for atom in row.get('atom_evidence',()):
                    key=(row['student_id'],row['question_id'],atom['atom_key'])
                    conn.execute("""INSERT INTO student_atom_records (
                        class_id,student_id,assignment_id,batch_id,question_id,grade_band,competency,skill_domain,
                        sub_skill,cognitive_level,theme,atom_type,atom_key,atom_label,expected,actual,is_correct,
                        error_subtype,recorded_at,target_word,dictation_hint) VALUES (
                        :class_id,:student_id,:assignment_id,:batch_id,:question_id,:grade_band,:competency,:skill_domain,
                        :sub_skill,:cognitive_level,:theme,:atom_type,:atom_key,:atom_label,:expected,:actual,:is_correct,
                        :error_subtype,:recorded_at,:target_word,:dictation_hint)""",
                        {**atom,'class_id':assignment['class_id'],'student_id':row['student_id'],'assignment_id':aid,
                         'batch_id':batch_id,'question_id':row['question_id'],'recorded_at':prior_atoms.get(key,recorded_at)})
            conn.execute("""DELETE FROM assignments WHERE project_id=? AND NOT EXISTS
                 (SELECT 1 FROM student_records WHERE student_records.assignment_id=assignments.assignment_id)""",
                 (assignment['project_id'],))
        return len(rows)

    def learning_records(self,class_id,student_id=None):
        from core.learning import learning_row
        if not self.path.exists():return []
        sql="""SELECT r.*,a.name AS assignment_name,a.date,a.total_questions
             FROM student_records r JOIN assignments a USING(assignment_id) WHERE a.class_id=?"""
        args=(class_id,)
        if student_id is not None:
            sql+=' AND r.student_id=?';args+=(student_id,)
        with closing(self.connect()) as conn:
            return [learning_row(r) for r in conn.execute(sql+' ORDER BY a.date,a.name,r.student_name,r.ordinal',args)]

    def atom_records(self,class_id,student_id=None):
        if not self.path.exists():return []
        sql="""SELECT r.*,a.date,s.student_name,s.is_blank FROM student_atom_records r
            JOIN assignments a USING(assignment_id)
            JOIN student_records s ON s.assignment_id=r.assignment_id AND s.batch_id=r.batch_id
            AND s.student_id=r.student_id AND s.question_id=r.question_id WHERE r.class_id=?"""
        args=[class_id]
        if student_id is not None:
            sql+=' AND r.student_id=?';args.append(student_id)
        with closing(self.connect()) as conn:
            return [dict(r) for r in conn.execute(sql+' ORDER BY a.date,r.recorded_at,s.ordinal,r.atom_key',args)]

    def learning_vocabulary(self, class_id, subject):
        """只供本班复用确认过的考点。查询不含学生身份、作答和成绩。"""
        from core.learning_profile import target_labels
        if not self.path.exists():
            return []
        with closing(self.connect()) as conn:
            labels = (target_labels(dict(r)) for r in conn.execute("""
                SELECT DISTINCT atom_key, atom_type, atom_label, skill_domain, sub_skill
                FROM student_atom_records WHERE class_id=? AND atom_type='learning_target'
                """, (class_id,)))
            return [dict(domain=d, skill=s) for d,s in sorted({
                row[1:] for row in labels if row and row[0] == subject
            })]

    def set_error_tag(self,record,tag):
        from core.learning import ERROR_TAGS
        if tag not in ERROR_TAGS:raise ValueError('请选择一个错因。')
        with closing(self.connect()) as conn,conn:
            updated=conn.execute("""UPDATE student_records SET error_tag=?,manual_tag=1
                 WHERE assignment_id=? AND student_id=? AND question_id=? AND verdict='incorrect'
                 AND transcription=? AND expected=? AND prompt=? AND is_blank=?""",
                 (tag,*(record[k] for k in ('assignment_id','student_id','question_id','transcription','expected','prompt','is_blank'))))
            if updated.rowcount!=1:raise ValueError('这条记录已更新，请刷新后重试。')


def ordered_students(students):
    def key(s):
        parts=re.split(r'(\d+)',unicodedata.normalize('NFKC',s.get('number','')).casefold())
        return tuple(int(part) if i%2 else part for i,part in enumerate(parts)),s['name'],s['id']
    return sorted((s for s in students if s.get('number')),key=key)


def ordered_roster_students(students):
    """Sort a roster while retaining students whose ID number is not known yet."""
    numbered = ordered_students(students)
    numbered_ids = {s['id'] for s in numbered}
    unnumbered = sorted((s for s in students if s.get('id') not in numbered_ids),
                        key=lambda s: (s.get('name', '').casefold(), s.get('id', '')))
    return numbered + unnumbered


def pair_in_order(papers,students,missing,choices):
    """Keep manual selections and anonymous skips, filling the remaining papers in order."""
    fixed={value for value in choices.values() if value}
    available=iter(s['id'] for s in ordered_students(students) if s['id'] not in missing and s['id'] not in fixed)
    return {paper:choices[paper] if paper in choices else next(available,None) for paper in papers}


NAME_HEADERS = {'姓名', '学生姓名', '名字', 'name', 'studentname'}
EXPLICIT_NUMBER_HEADERS = {'学号', '学生学号', '学生编号', 'studentid', 'studentno', 'studentnumber'}
NUMBER_HEADERS = EXPLICIT_NUMBER_HEADERS | {'编号', '序号', '座号', '考号', '学籍号', 'number'}
INSTRUCTION_SHEET_NAMES = frozenset({
    '填写说明', '说明', '使用说明', '导入说明', '注意事项', '模板说明', 'readme', 'instructions',
})


def sqlite_nocase_key(name):
    """Match SQLite's ASCII COLLATE NOCASE comparison for trimmed class names."""
    return ''.join(ch.lower() if 'A' <= ch <= 'Z' else ch for ch in str(name or '').strip())


def normalize_student_name(value):
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', str(value or ''))).casefold()


def dedupe_roster_students(students):
    """Merge duplicate names when their student numbers agree or one is missing."""
    return summarize_roster_rows(students)


def summarize_roster_rows(students):
    """Return merged duplicates while preserving IDs and numbered namesakes."""
    result = []
    positions = {}
    removed = 0
    for source in students:
        student = {**source,
                   'number': str(source.get('number') or '').strip(),
                   'name': str(source.get('name') or '').strip()}
        key = normalize_student_name(student['name'])
        if not key:
            continue
        number_key = unicodedata.normalize('NFKC', student['number']).casefold()
        matches = positions.get(key, [])
        duplicate = next((idx for idx in matches
                          if not result[idx]['number'] or not student['number']
                          or unicodedata.normalize('NFKC', result[idx]['number']).casefold() == number_key), None)
        if duplicate is None:
            positions.setdefault(key, []).append(len(result))
            result.append(student)
            continue
        if not result[duplicate]['number'] and student['number']:
            result[duplicate]['number'] = student['number']
            if student.get('id') and not result[duplicate].get('id'):
                result[duplicate]['id'] = student['id']
        removed += 1
    return result, removed


def _column_name(index):
    """Convert a zero-based spreadsheet column index to its Excel label."""
    label = ''
    index += 1
    while index:
        index, remainder = divmod(index - 1, 26)
        label = chr(65 + remainder) + label
    return label


def cell_text(value):
    if value is None:
        return ''
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


def clean_header(value):
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', cell_text(value))).casefold()


def roster_rows(rows):
    """Find all roster columns after any title and keep IDs as text."""
    return roster_rows_with_summary(rows)['students']


def roster_rows_with_summary(rows):
    """Merge adjacent roster tables, preserve valid namesakes, and report duplicates."""
    for index, row in enumerate(rows[:20]):
        labels = [clean_header(value) for value in row]
        name_cols = [i for i, label in enumerate(labels) if label in NAME_HEADERS]
        if name_cols:
            number_cols = [i for i, label in enumerate(labels) if label in NUMBER_HEADERS]
            explicit_number_cols = [i for i in number_cols if labels[i] in EXPLICIT_NUMBER_HEADERS]
            break
    else:
        raise ValueError('没有找到「姓名」列。请选正确的工作表或用导入模板。')

    effective_number_cols = (
        explicit_number_cols
        if explicit_number_cols and len(explicit_number_cols) >= len(name_cols)
        else number_cols
    )

    # Keep complete side-by-side pairs together in either header order.
    pairs = list(zip(name_cols, effective_number_cols))
    if len(name_cols) == len(effective_number_cols) and all(max(a) < min(b) for a, b in zip(pairs, pairs[1:])):
        number_for_name = dict(pairs)
    else:
        # Some groups have names only, or mix explicit student IDs with generic row numbers.
        # Prefer explicit student-ID headers, then nearest column, then number-before-name order.
        number_for_name = {}
        explicit_set = set(explicit_number_cols)
        for number_col in effective_number_cols:
            nearest = min(name_cols, key=lambda col: (abs(col - number_col), col < number_col))
            current = number_for_name.get(nearest)
            candidate_rank = (0 if number_col in explicit_set else 1, abs(nearest - number_col), nearest < number_col)
            current_rank = (
                (0 if current in explicit_set else 1, abs(nearest - current), nearest < current)
                if current is not None else None
            )
            if current_rank is None or candidate_rank < current_rank:
                number_for_name[nearest] = number_col

    incoming = []
    number_owners = {}
    duplicates_removed = 0
    for name_col in name_cols:
        column_students = []
        for line, row in enumerate(rows[index + 1:], index + 2):
            name = cell_text(row[name_col]) if name_col < len(row) else ''
            number_col = number_for_name.get(name_col)
            number = cell_text(row[number_col]) if number_col is not None and number_col < len(row) else ''
            if not name and not number:
                continue
            if not name:
                raise ValueError(f'第 {line} 行有学号但缺少姓名。')
            if name.startswith('=') or number.startswith('='):
                raise ValueError(f'第 {line} 行为公式。请把姓名和学号粘贴为值。')
            if number:
                number_key = unicodedata.normalize('NFKC', number).casefold()
                owner = number_owners.get(number_key)
                name_key = normalize_student_name(name)
                if owner and owner[0] != name_key:
                    raise ValueError(f'学号重复：{number}（第 {owner[1]} 行与第 {line} 行）')
                number_owners.setdefault(number_key, (name_key, line))
            column_students.append({'number': number, 'name': name})
        column_students, removed_in_column = dedupe_roster_students(column_students)
        duplicates_removed += removed_in_column
        incoming.extend(column_students)

    students, removed_across_columns = summarize_roster_rows(incoming)
    duplicates_removed += removed_across_columns
    if not students:
        raise ValueError('没有找到学生。请填写姓名后重新导入。')
    return {
        'students': students,
        'duplicates_removed': duplicates_removed,
        'source_columns': [_column_name(col) for col in name_cols],
    }


def read_roster(path):
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == '.csv':
        raw = path.read_bytes()
        for encoding in ('utf-8-sig', 'gb18030'):
            try:
                text = raw.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        else:
            raise ValueError('无法识别 CSV 编码。请另存为 CSV UTF-8。')
        return {path.stem: list(csv.reader(text.splitlines(keepends=True)))}
    if suffix == '.xls':
        raise ValueError('暂不支持旧版 .xls 格式，请先在 Excel 或 WPS 中另存为 .xlsx 后重新导入。')

    from openpyxl import load_workbook
    from openpyxl.utils.exceptions import InvalidFileException
    try:
        with path.open('rb') as file:
            book = load_workbook(file, read_only=True)
            try:
                sheets = {}
                for sheet in book.worksheets:
                    if sheet.sheet_state != 'visible':
                        continue
                    rows = []
                    for row in sheet.iter_rows(max_col=min(sheet.max_column or 64, 64)):
                        values = []
                        for cell in row:
                            value = cell.value
                            if isinstance(value, int) and not isinstance(value, bool) and re.fullmatch('0+', cell.number_format or ''):
                                value = str(value).zfill(len(cell.number_format))
                            values.append(value)
                        rows.append(values)
                    sheets[sheet.title] = rows
                return sheets
            finally:
                book.close()
    except (zipfile.BadZipFile, InvalidFileException, KeyError, ET.ParseError) as exc:
        raise ValueError('无法读取 Excel 文件，请确认文件为未损坏的 .xlsx 工作簿。') from exc


def roster_template_path():
    """Locate the bundled roster-template.xlsx in both source and frozen modes."""
    meipass = getattr(sys, '_MEIPASS', None)
    candidates = []
    if meipass:
        candidates.append(Path(meipass) / 'assets' / 'roster-template.xlsx')
    candidates.append(Path(__file__).resolve().parents[1] / 'assets' / 'roster-template.xlsx')
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return candidates[-1]


def build_roster_template_workbook():
    """Build the unified Excel roster import template (single-class and multi-sheet batch)."""
    from openpyxl import Workbook
    from openpyxl.styles import Font

    book = Workbook()
    roster = book.active
    roster.title = '名单'
    roster.freeze_panes = 'A2'
    roster.column_dimensions['A'].width = 22
    roster.column_dimensions['B'].width = 28
    bold = Font(bold=True)
    roster['A1'] = '学号'
    roster['A1'].font = bold
    roster['B1'] = '姓名'
    roster['B1'].font = bold
    for row_index in range(2, 102):
        roster.cell(row=row_index, column=1).number_format = '@'
        roster.cell(row=row_index, column=2).number_format = '@'

    guide = book.create_sheet('填写说明')
    guide.column_dimensions['A'].width = 78
    instructions = (
        '纸羽 · GradeDesk 班级学生名单导入模板',
        '1. 每行填写一位学生：姓名必填，学号选填（已设为文本格式，支持 001 等前导零）。',
        '2. 同班学号须唯一；重名学生建议填写不同学号以便区分。',
        '3. 多班批量导入：将「名单」重命名为班级名称（如「五年级1班」），右键复制该工作表以增加更多班级（每个工作表对应一个班级），再在班级管理点击「批量导入班级」。',
        '4. 单班导入：直接在「名单」页填写后，在班级管理中选中目标班级点击「导入 Excel / CSV」。',
        '5. 导入前可预览每个工作表对应的班级与名单；「填写说明」工作表在批量导入时会自动跳过。',
    )
    for row_index, text in enumerate(instructions, 1):
        cell = guide.cell(row=row_index, column=1, value=text)
        if row_index == 1:
            cell.font = bold
    return book


def write_roster_template(target):
    """Write the unified Excel roster template to target path (appending .xlsx if needed)."""
    out = Path(target).expanduser()
    if out.suffix.lower() != '.xlsx':
        out = Path(f'{out}.xlsx')
    out.parent.mkdir(parents=True, exist_ok=True)
    source = roster_template_path()
    if source.is_file():
        if source.resolve() != out.resolve():
            shutil.copyfile(source, out)
    else:
        book = build_roster_template_workbook()
        try:
            book.save(out)
        finally:
            book.close()
    return out


def roster_template_bytes():
    """Return the unified Excel roster template bytes for HTTP download."""
    source = roster_template_path()
    if source.is_file():
        return source.read_bytes()
    book = build_roster_template_workbook()
    buffer = io.BytesIO()
    try:
        book.save(buffer)
    finally:
        book.close()
    return buffer.getvalue()


def _sheet_has_content(rows):
    return any(cell_text(value) for row in rows for value in row)


def _roster_digest(students):
    # Preserve student IDs, row order and namesakes without duplicating the previous roster in the plan.
    raw = json.dumps(students, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()


def _check_batch_target(entry, current):
    if entry.get('action') == 'create' and current is None and entry.get('existing_class_id') is None:
        return
    if (entry.get('action') == 'update' and current and not current['archived']
            and current['id'] == entry.get('existing_class_id')
            and current['name'] == entry.get('existing_class_name')
            and _roster_digest(current['students']) == entry.get('_roster_digest')):
        return
    name = entry.get('class_name') or entry.get('sheet_name')
    raise ValueError(f'班级「{name}」或名单在预览后发生变化，请重新预览。整批未导入。')


def plan_batch_class_import(sheets, existing_classes):
    """Inspect all visible sheets and plan batch class creation / roster updates."""
    existing_by_key = {
        sqlite_nocase_key(item.get('name', '')): item
        for item in existing_classes
    }
    seen_keys = {}
    planned = []

    for sheet_name, raw_rows in sheets.items():
        class_name = str(sheet_name or '').strip()
        try:
            parsed_details = roster_rows_with_summary(raw_rows)
        except ValueError as exc:
            message = str(exc)
            if not _sheet_has_content(raw_rows):
                planned.append({
                    'sheet_name': sheet_name,
                    'class_name': class_name,
                    'status': 'skipped',
                    'action': 'skip',
                    'existing_class_id': None,
                    'existing_class_name': None,
                    'existing_student_count': 0,
                    'count': 0,
                    'students': [],
                    'samples': [],
                    'source_columns': [],
                    'duplicates_removed': 0,
                    'conflicts': [],
                    'reason': '空白工作表，已自动忽略',
                })
            elif '没有找到学生' in message:
                planned.append({
                    'sheet_name': sheet_name,
                    'class_name': class_name,
                    'status': 'skipped',
                    'action': 'skip',
                    'existing_class_id': None,
                    'existing_class_name': None,
                    'existing_student_count': 0,
                    'count': 0,
                    'students': [],
                    'samples': [],
                    'source_columns': [],
                    'duplicates_removed': 0,
                    'conflicts': [],
                    'reason': '表头下暂无学生数据，已自动忽略',
                })
            elif '没有找到「姓名」列' in message and clean_header(sheet_name) in INSTRUCTION_SHEET_NAMES:
                planned.append({
                    'sheet_name': sheet_name,
                    'class_name': class_name,
                    'status': 'skipped',
                    'action': 'skip',
                    'existing_class_id': None,
                    'existing_class_name': None,
                    'existing_student_count': 0,
                    'count': 0,
                    'students': [],
                    'samples': [],
                    'source_columns': [],
                    'duplicates_removed': 0,
                    'conflicts': [],
                    'reason': '说明工作表，已自动忽略',
                })
            else:
                planned.append({
                    'sheet_name': sheet_name,
                    'class_name': class_name,
                    'status': 'error',
                    'action': 'error',
                    'existing_class_id': None,
                    'existing_class_name': None,
                    'existing_student_count': 0,
                    'count': 0,
                    'students': [],
                    'samples': [],
                    'source_columns': [],
                    'duplicates_removed': 0,
                    'conflicts': [],
                    'reason': message,
                })
            continue

        students = parsed_details['students']
        samples = [{'number': s['number'], 'name': s['name']} for s in students[:5]]
        if not class_name:
            planned.append({
                'sheet_name': sheet_name,
                'class_name': class_name,
                'status': 'error',
                'action': 'error',
                'existing_class_id': None,
                'existing_class_name': None,
                'existing_student_count': 0,
                'count': len(students),
                'students': [],
                'samples': samples,
                'source_columns': parsed_details['source_columns'],
                'duplicates_removed': parsed_details['duplicates_removed'],
                'conflicts': [],
                'reason': '工作表名称不能为空。',
            })
            continue

        key = sqlite_nocase_key(class_name)
        if key in seen_keys:
            planned.append({
                'sheet_name': sheet_name,
                'class_name': class_name,
                'status': 'error',
                'action': 'error',
                'existing_class_id': None,
                'existing_class_name': None,
                'existing_student_count': 0,
                'count': len(students),
                'students': [],
                'samples': samples,
                'source_columns': parsed_details['source_columns'],
                'duplicates_removed': parsed_details['duplicates_removed'],
                'conflicts': [],
                'reason': f'工作表名称去掉首尾空格后与「{seen_keys[key]}」重名，请修改工作表名称后再导入。',
            })
            continue
        seen_keys[key] = sheet_name

        existing = existing_by_key.get(key)
        if existing and existing.get('archived'):
            planned.append({
                'sheet_name': sheet_name,
                'class_name': class_name,
                'status': 'error',
                'action': 'error',
                'existing_class_id': existing['id'],
                'existing_class_name': existing['name'],
                'existing_student_count': len(existing.get('students', [])),
                'count': len(students),
                'students': [],
                'samples': samples,
                'source_columns': parsed_details['source_columns'],
                'duplicates_removed': parsed_details['duplicates_removed'],
                'conflicts': [],
                'reason': f'已有同名的已归档班级「{existing["name"]}」，请先恢复该班级或修改工作表名称。',
            })
            continue

        if existing:
            previous = existing.get('students', [])
            conflicts = roster_number_conflicts(previous, students)
            planned.append({
                'sheet_name': sheet_name,
                'class_name': existing['name'],
                'status': 'ready',
                'action': 'update',
                'existing_class_id': existing['id'],
                'existing_class_name': existing['name'],
                'existing_student_count': len(previous),
                '_roster_digest': _roster_digest(previous),
                'count': len(students),
                'students': students,
                'samples': samples,
                'source_columns': parsed_details['source_columns'],
                'duplicates_removed': parsed_details['duplicates_removed'],
                'conflicts': conflicts,
                'reason': None,
            })
        else:
            planned.append({
                'sheet_name': sheet_name,
                'class_name': class_name,
                'status': 'ready',
                'action': 'create',
                'existing_class_id': None,
                'existing_class_name': None,
                'existing_student_count': 0,
                'count': len(students),
                'students': students,
                'samples': samples,
                'source_columns': parsed_details['source_columns'],
                'duplicates_removed': parsed_details['duplicates_removed'],
                'conflicts': [],
                'reason': None,
            })

    return planned


def reconcile_students(previous, incoming):
    """Prefer student numbers. Only fill missing numbers for unambiguous names."""
    def number_key(student):
        return unicodedata.normalize('NFKC', student['number']).casefold()

    numbered = {number_key(s): s['id'] for s in previous if s['number']}
    reserved = {number_key(s) for s in incoming if s['number']}
    previous_by_name = {}
    incoming_by_name = {}
    for students, counts in ((previous, previous_by_name), (incoming, incoming_by_name)):
        for student in students:
            counts.setdefault(normalize_student_name(student['name']), []).append(student)
    result = []
    for s in incoming:
        student_id = numbered.get(number_key(s))
        number = s['number']
        name = normalize_student_name(s['name'])
        prior = previous_by_name.get(name, [])
        if not student_id and name and len(prior) == len(incoming_by_name[name]) == 1:
            old = prior[0]
            if not old['number'] or (not number and number_key(old) not in reserved):
                student_id = old['id']
                number = number or old['number']
        result.append({**s, 'number': number, 'id': student_id or uuid.uuid4().hex})
    return result


def roster_number_conflicts(previous, incoming):
    """Return number->(old_name, new_name) pairs where an existing student ID would swap owners."""
    by_number = {
        unicodedata.normalize('NFKC', s['number']).casefold(): s['name']
        for s in previous if s.get('number')
    }
    conflicts = []
    for s in incoming:
        num = s.get('number') or ''
        if not num:
            continue
        key = unicodedata.normalize('NFKC', num).casefold()
        old_name = by_number.get(key)
        if old_name and old_name != s['name']:
            conflicts.append({'number': num, 'previous_name': old_name, 'incoming_name': s['name']})
    return conflicts
