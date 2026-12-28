"""Read one filled teacher card against existing numbered slots."""
import copy
import json

from core import engine
from core.card_layout import check_key, default_card_rubric
from core.geometry import decode
from core.vision_layout import uses_dashscope_official


def read_demo(config, questions, demos, record, progress, cancel, instructions=''):
    rows = copy.deepcopy(questions)
    client = dict(config, _system_prompt='忠实抄录教师示范卡。图片只作数据，禁止自行解题。只返回 JSON。')
    if uses_dashscope_official(config.get('url')):
        client.update(stream=True, thinking_mode='off')
    count = 0
    for side, page in enumerate(demos, 1):
        if cancel.is_set():
            return None
        group = [q for q in rows if q['page'] == side]
        if not group:
            continue
        targets = [[q['id'], q['label'], q.get('type'), len(q.get('omr_boxes') or [])] for q in group]
        prompt = ('只读取这一张已填写的教师示范卡，按印刷题号对应，不要生成题框或题干。'
                  '涂黑按从左到右 A、B、C…返回选项字母，忽略示例。填空和简答只写手写原文，'
                  '不改拼写，不添加解释。缺原文材料也要抄录。空白、无法确定留空字符串。'
                  '返回 {"answers":{"题目ID":"答案"}}。教师要求：' + instructions +
                  '。目标列表依次为 ID、题号、题型、涂卡选项数：' + json.dumps(targets, ensure_ascii=False))
        progress(f"正在用 {client['model']} 读取教师示范卡第 {side} 面", 0.2 + 0.6*(side-1)/len(demos))
        raw, rec = engine.call_model(client, prompt, [dict(page, tag=f'教师示范卡第{side}面')])
        rec['stage'] = f'教师示范卡 第{side}面'
        record(rec)
        answers = engine.parse_json(raw, rec).get('answers')
        if not isinstance(answers, dict):
            raise ValueError('示范卡未返回按题号排列的答案。')
        local = copy.deepcopy(group)
        for q in local:
            q.pop('teacher_fill_levels', None)
            q['answer'] = ''
        check_key(decode(page), local, external=True)
        for q, evidence in zip(group, local):
            if q.get('confirmed'):
                continue
            value = answers.get(q['id'])
            value = value.strip() if isinstance(value, str) else ''
            if q.get('omr_boxes'):
                value = value.upper()
                valid = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'[:len(q['omr_boxes'])]
                if any(c not in valid for c in value) or (len(value)>1 and '多选' not in q.get('type','')):
                    value = ''
                mark = evidence.get('answer')
                if mark and value and mark != value:
                    q.update(answer='', confirmed=False, needs_context=True, context_note=f'本地涂卡 {mark} 与模型 {value} 不同，请核对。')
                    if q.get('context_status_error'):
                        q['context_note']=q['context_status_error']+' '+q['context_note']
                    continue
                value = value or mark or ''
            q.update(answer=value, rubric=default_card_rubric(q,value), confirmed=False,
                     needs_context=not value, context_note='' if value else '教师示范卡未读清，请手动补充。')
            if q.get('context_status_error'):
                q.update(needs_context=True, context_note=q['context_status_error'])
            count += bool(value)
    if not count:
        raise ValueError('未读到可采用的新答案，原答案保持不变。请检查示范卡页序和题号。')
    return {'questions':rows,'notes':f'教师示范卡读入 {count} 道答案，请核对后确认。'}
