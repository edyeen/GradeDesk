"""Local class register and roster import."""

from contextlib import closing
import csv
import json
import os
from pathlib import Path
import re
import sqlite3
import unicodedata
import uuid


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
        if not self.path.exists():return []
        sql="""SELECT r.*,a.name AS assignment_name,a.date,a.total_questions
             FROM student_records r JOIN assignments a USING(assignment_id) WHERE a.class_id=?"""
        args=(class_id,)
        if student_id is not None:
            sql+=' AND r.student_id=?';args+=(student_id,)
        with closing(self.connect()) as conn:
            return [dict(r) for r in conn.execute(sql+' ORDER BY a.date,a.name,r.student_name,r.ordinal',args)]

    def atom_records(self,class_id,student_id=None):
        if not self.path.exists():return []
        sql="""SELECT r.*,a.date,s.student_name FROM student_atom_records r
            JOIN assignments a USING(assignment_id)
            JOIN student_records s ON s.assignment_id=r.assignment_id AND s.batch_id=r.batch_id
            AND s.student_id=r.student_id AND s.question_id=r.question_id WHERE r.class_id=?"""
        args=[class_id]
        if student_id is not None:
            sql+=' AND r.student_id=?';args.append(student_id)
        with closing(self.connect()) as conn:
            return [dict(r) for r in conn.execute(sql+' ORDER BY a.date,r.recorded_at,s.ordinal,r.atom_key',args)]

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
NUMBER_HEADERS = {'学号', '学生学号', '学生编号', '编号', '序号', '座号', 'studentid', 'number'}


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
            break
    else:
        raise ValueError('没有找到「姓名」列。请选正确的工作表或用导入模板。')

    # Keep complete side-by-side pairs together in either header order.
    pairs = list(zip(name_cols, number_cols))
    if len(name_cols) == len(number_cols) and all(max(a) < min(b) for a, b in zip(pairs, pairs[1:])):
        number_for_name = dict(pairs)
    else:
        # Some groups have names only. Prefer the nearest name, then the
        # usual number-before-name order if the distances are equal.
        number_for_name = {}
        for number_col in number_cols:
            nearest = min(name_cols, key=lambda col: (abs(col - number_col), col < number_col))
            current = number_for_name.get(nearest)
            if current is None or abs(nearest - number_col) < abs(nearest - current):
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
    if path.suffix.lower() == '.csv':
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

    from openpyxl import load_workbook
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
