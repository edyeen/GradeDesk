"""普通数学练习的作答证据。只识别内置规则包，不按题干关键词切换学科。"""
import re
import unicodedata


def is_math(q):
    return bool(q and q.get('_grading_preset') in ('数学 v1.1', '数学 v1.2'))


def is_v12_problem(q):
    """按整题版面或应用题题型识别，保留旧规则、填空和涂卡的原判法。"""
    if q.get('_grading_preset') != '数学 v1.2' or q.get('omr_boxes'):
        return False
    from core.math_layout import OTHER, PROBLEM, SOURCE
    kind = str(q.get('type') or '')
    return q.get('layout_source') == SOURCE or bool(
        not OTHER.search(kind) and PROBLEM.search(kind + str(q.get('group') or '')))


def math_questions(project, questions):
    """复核入口拿到的是存档原题。只给判分副本补回受信任的学科标记。"""
    from core.subjects import apply_rules, is_preset
    if any(is_preset(project, '数学', v) for v in ('1.1', '1.2')):
        return apply_rules(project, questions)
    if any('_grading_preset' in q for q in questions):
        return [{k: v for k, v in q.items() if k != '_grading_preset'} for q in questions]
    return questions


# 不用 NFKC 或 casefold。“2²”和“22”、“mg”和“Mg”有不同含义。
_WIDTH = {i: i - 0xfee0 for i in range(0xff01, 0xff5f)}
_WIDTH[ord('−')] = '-'


def transcription_key(text):
    return ' '.join(unicodedata.normalize('NFC', str(text or '')).translate(_WIDTH).split())


def symbol_answer(q, key):
    """区分选择单位/变量与填写印刷选项的字母。"""
    if not is_math(q) or q.get('omr_boxes') or q.get('option_letters'):
        return False
    kind = q.get('type') or ''
    prompt = q.get('prompt') or ''
    rule = q.get('rubric') or ''
    if re.search(r'选项(?:编号|字母)|填(?:写)?(?:序号|选项)|选对字母|对应选项', rule + prompt):
        return False
    if re.search(r'(?<![A-Za-z])A[.．、:：)）].*?B[.．、:：)）]', prompt, re.S):
        return False
    if re.search(r'判断|正误|对错', kind):
        return False
    if re.search(r'填(?:写|入)?(?:合适的)?单位|(?<!不)区分大小写|变量名', prompt + rule):
        return True
    if key in 'ABCDEFGH' and re.search(r'单选|选择题', kind) and '填空' not in kind:
        return False
    return bool(re.search(r'单位|变量|未知数|代数式|量纲', kind)
                or '单位符号' in prompt + rule
                or ('填空' in kind and key not in 'ABCDEFGHTF'))


def missing_steps(q, reading, score):
    """仅拦截明确要求过程、实读只有数值且理由也明说没列式的满分票。"""
    if not is_math(q) or score.get('verdict') != 'correct':
        return False
    rule = q.get('rubric') or ''
    if not re.search(r'(?:必须|务必|要求|须)(?:写出?|有)?(?:列式|算式|计算式|竖式)|只写结果不得分', rule):
        return False
    if re.search(r'(?:不(?:要求|必|须)|无需|可省略)(?:写出?|有)?(?:列式|算式|计算式|竖式)|只(?:要求|需)(?:写)?结果', rule):
        return False
    text = transcription_key(reading.get('transcription'))
    return bool(re.fullmatch(r'[+-]?\d+(?:[./]\d+)?\s*[%°℃a-zA-Z一-龥²³]*[。.]?', text)
                and re.search(r'(?:^|[。，,；;\s])(?:学生)?(?:未|没有|没)(?:写出?|给出)?(?:列式|算式|计算式|竖式)',
                              score.get('reason') or ''))
