"""单个学生的逐题能力证据。只读归档快照，不按题型、答案或错因推测考点。"""
from collections import Counter, defaultdict
import json
import re
import unicodedata

from core.curriculum import ATOM_PREFIX, DOMAINS, TAG_CHOICES
from core.marks import DECIDED, score


_IDENTITY = ('student_id', 'assignment_id', 'batch_id', 'question_id')
_EXAMPLE = ('assignment_id', 'batch_id', 'question_id', 'ordinal', 'date', 'assignment_name', 'verdict')
_PRIORITY = {'优先巩固': 0, '待观察': 1, '近期稳定': 2}
_PREFIX = 'target:'
_UNKNOWN = {'', '-', '—', '未知', '无', '未标注', '未分类', '未指定', '待标注', '待确认', '未标题型'}


def _clean(value):
    return ' '.join(unicodedata.normalize('NFC', value).split()) if isinstance(value, str) else ''


def _placeholder(text):
    # card_layout、student_card_numbers 和旧手工题框只存下题号、选项或题型。
    text = ''.join(unicodedata.normalize('NFKC', text).split())
    if text in ('答题卡', '答题卡占位', '题号待核对'):
        return True
    return bool(re.fullmatch(r'(?:答题卡)?(?:第[0-9A-Za-z一二三四五六七八九十百〇零任务.·、_()\-]+题|题号待核对)'
                             r'(?:\([^()]*\))?', text))


def _labels(subject, domain, skill):
    labels = tuple(map(_clean, (subject, domain, skill)))
    if any(value in _UNKNOWN for value in labels) or _placeholder(labels[2]):
        return None
    return labels


def _key(labels):
    # 旧表没有学科列。以结构化键保存完整三元组，避免分隔符碰撞或挪用英语课标字段。
    return _PREFIX + json.dumps(labels, ensure_ascii=False, separators=(',', ':'))


def _fields(labels):
    subject, domain, skill = labels
    return dict(atom_type='learning_target', atom_key=_key(labels), atom_label=f'{subject} · {skill}',
                skill_domain=domain, sub_skill=skill)


def target_atom(subject, domain, skill, row):
    """返回可直接放入 atom_evidence 的一条记录。未标注的题应跳过此调用。"""
    labels = _labels(subject, domain, skill)
    if not labels:
        raise ValueError('请明确学科、能力和考点，未标注的题目不生成能力记录。')
    if row.get('verdict') not in DECIDED:
        raise ValueError('请先确认本题判分。')
    credit = score(row)
    error = '' if credit == 1 else row.get('error_tag') or ''
    atom = dict.fromkeys(TAG_CHOICES, '')
    atom.update(_fields(labels), target_word='', dictation_hint='',
                expected=row.get('expected') or '', actual=row.get('transcription') or '',
                is_correct=credit, error_subtype='空白未写' if row.get('is_blank') else error)
    return atom


def target_labels(atom):
    key = atom.get('atom_key')
    if not isinstance(key, str) or not key.startswith(_PREFIX):
        return None
    try:
        values = json.loads(key[len(_PREFIX):])
    except (ValueError, RecursionError):
        return None
    if not isinstance(values, list) or len(values) != 3:
        return None
    labels = _labels(*values)
    if labels and all(atom.get(k) == v for k, v in _fields(labels).items()):
        return labels


def english_subject(name):
    return '英语' in _clean(name) or bool(re.search(r'\benglish\b', _clean(name), re.I))


def english_profile_rows(rows):
    """经典版英语档案仅使用英语课标和已作答记录。保留没有学科列的旧英语记录。"""
    rows = list(rows)
    # 同一份旧题可能同时有原课标记录和后来明确标注的其他学科，后者覆盖前者。
    def identity(row):
        return tuple(row.get(field) for field in _IDENTITY)
    excluded = set()
    for row in rows:
        if row.get('atom_type') == 'learning_target':
            labels = target_labels(row)
            if not labels or not english_subject(labels[0]):
                excluded.add(identity(row))
    return [r for r in rows if not r.get('is_blank') and identity(r) not in excluded]


def _legacy_target(atom, row):
    # 英语旧课标以能力维度及具体考点为证。只凭选项、拼写推断或宽泛领域不入档。
    domain = _clean(atom.get('skill_domain'))
    kind = atom.get('atom_type') or ''
    prompt = _clean(row.get('prompt'))
    if domain not in DOMAINS or _placeholder(prompt):
        return None
    if not prompt and re.search('答题卡|涂卡', _clean(row.get('question_type'))):
        return None
    if kind and (not isinstance(kind, str) or kind not in ATOM_PREFIX):
        return None
    skill = _clean(atom.get('sub_skill'))
    if not skill and kind:
        pattern = ATOM_PREFIX[kind] + r':[a-z][a-z0-9]*(?:_[a-z0-9]+)*'
        if re.fullmatch(pattern, _clean(atom.get('atom_key'))):
            skill = atom.get('atom_label')
    return _labels('英语', domain, skill)


def _status(periods):
    """同一作业多次失分只记一次。连续两次整项全对后，清除之前的失分次数。"""
    mistakes = streak = 0
    for rows in reversed(periods.values()):  # 从最早的作业向后看
        if all(not r['is_blank'] and r['verdict'] == 'correct' for r in rows):
            streak += 1
            if streak >= 2:
                mistakes = 0
        else:
            streak = 0
            if any(not r['is_blank'] and r['verdict'] in ('incorrect', 'partial') for r in rows):
                mistakes += 1
    if mistakes >= 2:
        return '优先巩固'
    return '近期稳定' if streak >= 2 else '待观察'


def _summarize(labels, examples, times):
    # 同日作业按首次归档时间排序，单份作业内使用原始题序。
    examples.sort(key=lambda r: (r['ordinal'], r['batch_id'], r['question_id']))
    examples.sort(key=lambda r: (r['date'], times.get(r['assignment_id'], ''), r['assignment_id']), reverse=True)
    periods = defaultdict(list)
    for row in examples:
        periods[row['assignment_id']].append(row)
    counts = Counter(r['verdict'] for r in examples if not r['is_blank'])
    tried = sum(counts.values())
    earned = counts['correct'] + counts['partial'] * .5
    subject, domain, skill = labels
    return dict(key=_key(labels), subject=subject, domain=domain, skill=skill,
                tried=tried, correct=counts['correct'], partial=counts['partial'], wrong=counts['incorrect'],
                blank=len(examples)-tried, rate=100 * earned / tried if tried else None,
                status=_status(periods), assignments=len(periods), latest=examples[0]['date'], examples=examples)


def personal_profile(records, atoms):
    """汇总一名学生的已审核题次。标注的空白计入覆盖和作业次数，不计入得分率分母。

    每次作业内的同一题在每个考点上只计一次。总覆盖按题次去重，缺交不补行。
    两份作业失分才提示优先巩固，连续两份全对后标记近期稳定。其余待观察。
    空白不算失分证据，也不满足整项全对。历史得分率保留全部已作答题次。
    examples 仅提供定位及判分，包含正确、半对、错题和空白，便于追溯和选题。
    """
    students, classes = set(), set()

    def identity(row):
        if row.get('student_id'):
            students.add(row['student_id'])
        if row.get('class_id'):
            classes.add(row['class_id'])
        if len(students) > 1 or len(classes) > 1:
            raise ValueError('个人学情只能包含同一班级的一名学生。')
        key = tuple(row.get(k) for k in _IDENTITY)
        return key if all(isinstance(v, str) and v.strip() for v in key) else None

    questions = {}
    for row in records:
        key = identity(row)
        if (not key or not row.get('reviewed', True) or row.get('verdict') not in DECIDED
                or row.get('is_absent') or row.get('absent')):
            continue
        if key in questions and any(row.get(k) != questions[key].get(k) for k in (*_EXAMPLE, 'is_blank', 'prompt')):
            raise ValueError('同一题有冲突的归档记录，请刷新后核对。')
        questions[key] = row

    explicit, legacy = defaultdict(set), defaultdict(set)
    times = {}
    for atom in atoms:
        key = identity(atom)
        if key not in questions:
            continue
        record = questions[key]
        if atom.get('date') and atom['date'] != record.get('date'):
            continue
        if atom.get('atom_type') == 'learning_target':
            targets, labels = explicit[key], target_labels(atom)
        else:
            targets, labels = legacy[key], _legacy_target(atom, record)
        if labels:
            targets.add(labels)
            if stamp := atom.get('recorded_at'):
                aid = record['assignment_id']
                times[aid] = min(times.get(aid, stamp), stamp)

    groups = defaultdict(list)
    covered = blank = 0
    for key, record in questions.items():
        is_blank = bool(record.get('is_blank'))
        blank += is_blank
        # 显式标注优先，避免旧英语推断与后来补上的其他学科标注并存。
        labels = explicit.get(key, legacy.get(key, ()))
        if labels:
            covered += 1
            for label in labels:
                example = {k: record[k] for k in _EXAMPLE}
                example['is_blank'] = is_blank
                groups[label].append(example)
    targets = [_summarize(label, examples, times) for label, examples in groups.items()]
    targets.sort(key=lambda t: (_PRIORITY[t['status']], t['rate'] if t['rate'] is not None else 101, t['key']))
    return dict(total=len(questions), covered=covered, unmapped=len(questions)-covered, blank=blank, targets=targets)
