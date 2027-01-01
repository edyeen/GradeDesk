"""Local fraction comparison practice. No student data, model calls or grading edits."""
from fractions import Fraction
from math import gcd, lcm
from random import Random
import re
import unicodedata


def _text(value):
    return unicodedata.normalize('NFKC', value).strip() if isinstance(value, str) else ''


def _mode(subject, domain, skill):
    if not isinstance(domain, str) or _text(subject) not in ('数学', '小学数学'):
        return ''
    area, topic = (''.join(_text(s).split()) for s in (domain, skill))
    if not topic or re.search('小数|百分数|负数|带分数|假分数|应用题|四则', area):
        return ''
    # Match a whole skill. A passing mention in a longer task is not a local template.
    topic = re.sub(r'[(](同分母|异分母|同分子)[)]$', r'\1', topic)
    topic = re.sub(r'同分母[/、和与]异分母', '', topic)
    modes = re.findall('同分母|异分母|同分子', topic)
    if len(modes) > 1:
        return ''
    mode = modes[0] if modes else ''
    if mode:
        topic = topic.replace(mode, '')
    if topic in ('比较大小', '大小比较', '比大小', '比较') and (mode or area == '分数'):
        topic = '分数比较'
    if not re.fullmatch(r'分数的?(?:大小的?比较|比较大小|比大小|比较)|比较(?:两个)?分数的?大小', topic):
        return ''
    return mode or '综合'


def supports(subject, domain, skill) -> bool:
    return bool(_mode(subject, domain, skill))


def _value(pair):
    return Fraction(*pair)


def _show(pair):
    return f'{pair[0]}/{pair[1]}'


def _terms(rng, mode, d, i, count):
    # Distinct denominator plans also prevent repeating the same pair in reverse.
    sort = count >= 3 and i == count - 1
    width = 3 if sort else 2
    if mode == '同分母' or (mode == '综合' and i == 0):
        first = rng.choice([n for n in range(1, d) if gcd(n, d) == 1])
        rest = rng.sample([n for n in range(1, d) if n != first], width-1)
        return [(n, d) for n in [first, *rest]]
    if mode == '同分子' or (mode == '综合' and i == 1 and count >= 5):
        n = rng.randrange(1, d)
        return [(n, d+j) for j in range(width)]
    if count >= 4 and i == count // 2:
        n = rng.randrange(1, d)
        return [(n, d), (2*n, 2*d)]
    if sort:
        ds = rng.choice(((3, 4, 6), (4, 6, 8), (5, 6, 10), (6, 8, 12)))
    elif i < count // 2 or count == 1:
        ds = (d, 2*d)
    else:
        ds = (d-1, d)
    # Reduced proper fractions with distinct denominators cannot tie.
    return [(rng.choice([a for a in range(1, b) if gcd(a, b) == 1]), b) for b in ds]


def _explain(terms):
    if len({d for _, d in terms}) == 1:
        return f'分母都是{terms[0][1]}，分子越大，分数越大。'
    if len({n for n, _ in terms}) == 1:
        return f'分子都是{terms[0][0]}，分母越大，每份越小，分数越小。'
    common = lcm(*(d for _, d in terms))
    steps = [f'{n}/{d} = {n*(common//d)}/{common}' for n, d in terms if d != common]
    nums = sorted(n*(common//d) for n, d in terms)
    if nums[0] == nums[-1]:
        return steps[0] + '，两个分数相等。'
    return '，'.join(steps) + '。比较分子，' + ' < '.join(map(str, nums)) + '。'


def make_items(subject, domain, skill, count) -> list[dict[str, str]]:
    """Generate a fresh set with a local RNG, without changing shared random state."""
    mode = _mode(subject, domain, skill)
    if not mode or type(count) is not int or not 1 <= count <= 10:
        raise ValueError('请选择支持的数学分数比较考点，题量为 1 至 10 道。')
    rng = Random()
    start = rng.randint(3, 5)
    # Balance the two directions without a predictable alternating answer key.
    pairs = count - int(count >= 3) - int(count >= 4 and mode in ('综合', '异分母'))
    first = rng.randrange(2)
    directions = [(i+first) % 2 == 0 for i in range(pairs)]
    rng.shuffle(directions)
    items = []
    for i in range(count):
        terms = _terms(rng, mode, start+i, i, count)
        ordered = sorted(terms, key=_value)
        if len(terms) == 3:
            # Never present the three terms already in the requested order.
            rng.shuffle(terms)
            if terms == ordered:
                terms[0], terms[1] = terms[1], terms[0]
            prompt = '从小到大排列，用符号连接 ' + '、'.join(map(_show, terms)) + '。'
            answer = ' < '.join(map(_show, ordered))
            kind = '分数排序'
        else:
            reverse = directions.pop() if _value(ordered[0]) != _value(ordered[1]) else False
            terms = ordered[::-1] if reverse else ordered
            a, b = map(_value, terms)
            op = '=' if a == b else '>' if a > b else '<'
            prompt = '比较大小，用符号连接 ' + ' 和 '.join(map(_show, terms)) + '。'
            answer = f' {op} '.join(map(_show, terms))
            kind = '分数比较'
        items.append(dict(subject=subject, domain=domain, skill=skill, type=kind,
                          prompt=prompt, answer=answer, explanation=_explain(terms)))
    return items


# Only parse complete assertions, never a comparison embedded in arithmetic,
# a quote, a question, or a statement a student is being asked to disprove.
_JUDGE = re.compile(r'判断(?!两个分数的?大小|分数的?大小|大小)|辨析|反例|反驳|对错|对或错|正误|改错|纠错|找错|'
                    r'说法|对吗|对不对|是否正确|是否成立|正确吗|成立吗|错误的|不正确的|不成立')
_OPS = {'小于': '<', '大于': '>', '等于': '=', '不大于': '≤', '不小于': '≥',
        '小于等于': '≤', '大于等于': '≥', '<=': '≤', '>=': '≥'}
_SPLIT = re.compile(r'(小于等于|大于等于|不大于|不小于|小于|大于|等于|<=|>=|[<>=≤≥])')
_DIGITS = str.maketrans('零〇一二两三四五六七八九', '001223456789')


def _number(word):
    if re.fullmatch(r'[0-9]{1,9}', word):
        return int(word)
    word = word.translate(_DIGITS)
    if word in ('百', '1百'):
        return 100
    match = re.fullmatch(r'([1-9]?)十([1-9]?)', word)
    if match:
        return int(match[1] or 1)*10 + int(match[2] or 0)
    if re.fullmatch('[0-9]', word):
        return int(word)


def _fraction(token):
    token = token.strip()
    match = re.fullmatch(r'([0-9]{1,9})\s*[/⁄]\s*([0-9]{1,9})', token)
    if match:
        n, d = map(int, match.groups())
    elif token.count('分之') == 1:
        d, n = (_number(s.strip()) for s in token.split('分之'))
    else:
        return None
    if d and n is not None:
        return Fraction(n, d)


def _chain(text):
    parts = _SPLIT.split(text)
    values = [_fraction(t) for t in parts[::2]]
    if None in values:
        return [], []
    return values, [_OPS.get(op, op) for op in parts[1::2]]


def _wrong(x, op, y):
    return not {'<': x < y, '=': x == y, '>': x > y, '≤': x <= y, '≥': x >= y}[op]


def issue(item) -> str:
    """Return a review hint, never a replacement answer or a student verdict."""
    if not isinstance(item, dict):
        return ''
    subject, kind, prompt, answer, explanation = (
        _text(item.get(k)) for k in ('subject', 'type', 'prompt', 'answer', 'explanation'))
    if subject not in ('数学', '小学数学') or _JUDGE.search(kind + prompt):
        return ''
    if not re.search(r'[/⁄]|分之', prompt + answer + explanation):
        return ''
    if re.search(r'更正\s*(?:为|后|:|答案[:为])|改正为|修正为|应改为|答案有误|'
                 r'(?:答案|解析|结论|计算|结果)(?:存在)?(?:前后矛盾|自相矛盾)', answer + '\n' + explanation):
        return '答案或解析中有更正或矛盾，请核对最终答案。'

    answer = answer.rstrip('。.')
    result = _fraction(answer)
    for label, text in (('答案', answer), ('解析', explanation)):
        for clause in re.split(r'[,。;！!\n]', text):
            clause = re.sub(r'^(?:所以|因此|故|可得|即|通分后|通分:)\s*', '', clause.strip().rstrip('.'))
            declared = re.match(r'^(?:最终|正确|参考)?(?:答案|结论|比较结果|答)(?:是|为|应为|:)\s*', clause)
            if declared:
                clause = clause[declared.end():]
                stated = _fraction(clause)
                if stated is not None:
                    if result is not None and stated != result:
                        return '给出了两个不同的分数答案，请核对。'
                    result = stated
            values, ops = _chain(clause)
            for x, op, y in zip(values, ops, values[1:]):
                if _wrong(x, op, y):
                    return f'{label}中 {x} {op} {y} 不成立，请核对。'

    # Check edited short exercises against the printed terms. Do not infer
    # operands or the quantity requested by a word problem.
    given = prompt.rstrip('。')
    short = re.fullmatch(r'(比较大小|从小到大排列),用符号连接\s*(.+)', given)
    if short:
        terms = [_fraction(t) for t in re.split('[和、]', short[2])]
        values, ops = _chain(answer)
        if ops and None not in terms and len(terms) == len(values):
            if sorted(values) != sorted(terms):
                return '答案中的分数与题干不一致，请核对。'
            if short[1] == '从小到大排列' and values != sorted(values):
                return '题目要求从小到大排列，请核对答案顺序。'
    sign = _OPS.get(answer, answer)
    if sign in ('<', '>', '=', '≤', '≥'):
        if short:
            pieces = re.split('[和、]', short[2])
        else:
            pieces = re.split(r'○|〇|□|_+|\(\s*\)', re.sub(r'^比较大小[:。]?', '', given))
        if len(pieces) == 2:
            x, y = map(_fraction, pieces)
            if x is not None and y is not None and _wrong(x, sign, y):
                return '所填符号与两边分数的大小关系不符，请核对。'
    return ''
