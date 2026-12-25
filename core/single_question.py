"""AI re-recognition for selected questions: revise identity and answer only."""
import json
import re

from core import engine

PLACEHOLDERS = {
    '可填写多种合理答案',
    '例如：拼写完全正确得满分，大小写不敏感',
    '选择/判断/填空',
}
ID_PATTERN = re.compile(r'^[\w.\-:：（）()一-鿿]{1,80}$')
FIELDS = ('id', 'label', 'group', 'type', 'prompt', 'answer', 'rubric', 'needs_context', 'context_note')


def _clean(value):
    if not isinstance(value, str):
        return ''
    text = value.strip()
    return '' if text in PLACEHOLDERS else text


def clean_id(value, fallback):
    text = _clean(value)
    return text if ID_PATTERN.fullmatch(text) else fallback


def recognize_questions(config, questions, pages, record, instructions=''):
    """Return proposed patches for the selected questions; never mutates the project."""
    allowed = {str(q['id']) for q in questions}
    hints = [{'id': str(q['id']), 'page': q.get('page', 1),
              'write_box': q.get('write_box') or q.get('bbox'),
              'current': {k: q.get(k, '') for k in ('label', 'group', 'type', 'prompt', 'answer', 'rubric')}}
             for q in questions]
    prompt = (
        f'只重新识别下列指定的 {len(questions)} 道题目，不重排题号、不重画题框、不修改其他题目。'
        '请按每题的书写框（模板整页 0 到 1 坐标）查看该框上方和附近的印刷题号、大题标题与题干，'
        '再结合所附资料独立作答。逐字核对印刷题号与所属大题标题，不要沿用系统自动编号（如“第31题”或“Q31”），'
        '不要输出“可填写多种合理答案”或“例如：…”一类的占位文字。\n'
        '只输出 JSON 对象，结构为 {"items":[{"id":"原ID","new_id":"按印刷题号生成的ID",'
        '"label":"...","group":"...","type":"...","prompt":"...","answer":"...","rubric":"...",'
        '"needs_context":false,"context_note":""}]}。'
        'items 数量必须等于指定题目数，且 id 必须逐字使用下列原 ID（用于对应，不要替换）；'
        '若需要修正题目 ID，把正确 ID 写在 new_id 字段，不需要改则留空。\n'
        '字段要求：label 为印刷题号（如“4.下格”），无印刷题号时留空；'
        'new_id 为稳定题目 ID（如“P1-Q4-下格”），不得与卷面其他题重复；'
        'group 为所属大题标题原文；type 为实际题型（如“十字数阵填数”）；'
        'prompt 为完整题干与图中已知条件；answer 只写参考答案本身；'
        'rubric 为可执行评分规则（如“该格填4得1分，其他不得分。”）。'
        '若印刷内容或资料不足，needs_context 设 true 并在 context_note 说明，answer 与 rubric 留空，不要编造。\n'
        '教师要求：' + instructions + '\n指定题目：' + json.dumps(hints, ensure_ascii=False)
    )
    raw, rec = engine.call_model(config, prompt, pages)
    rec['stage'] = '选中题目重新识别'
    record(rec)
    items = engine.parse_json(raw, rec).get('items')
    if not isinstance(items, list) or len(items) != len(questions) or any(not isinstance(t, dict) for t in items):
        raise ValueError('单题识别未返回与所选题目一一对应的结果，原题目保持不变。')
    seen = set()
    by_id = {}
    for item in items:
        key = item.get('id')
        if not isinstance(key, str) or key not in allowed or key in seen:
            raise ValueError('单题识别返回了漏题、重复或未知题号，原题目保持不变。')
        seen.add(key)
        by_id[key] = item
    results = []
    for q in questions:
        qid = str(q['id'])
        item = by_id[qid]
        current = {k: q.get(k, '') for k in FIELDS}
        patch = {k: _clean(item.get(k)) for k in ('label', 'group', 'type', 'prompt', 'answer', 'rubric', 'context_note')}
        patch['id'] = clean_id(item.get('new_id'), qid)
        patch['needs_context'] = item.get('needs_context') is True
        if patch['needs_context']:
            patch['answer'] = ''
            patch['rubric'] = ''
        results.append({'question_id': qid, 'original': current, 'patch': patch})
    return results


def recognize_question(config, question, pages, record, instructions=''):
    """Single-question wrapper returning one patch dict."""
    return recognize_questions(config, [question], pages, record, instructions)[0]['patch']
