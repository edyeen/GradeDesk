"""Read one filled teacher card against existing numbered slots."""
import copy
import json
from collections import defaultdict

from core import engine
from core.card_layout import check_key, default_card_rubric, numbered_stack, require_card_numbers
from core.card_paper import _GROUP_RULE, _answer, _count, _key, _kind, _match, _read, _unique_fields
from core.geometry import decode
from core.image_store import image_fields
from core.model_response import check_response
from core.privacy import masked_source_page
from core.vision_layout import uses_dashscope_official


def _demo_prompt(group, stack):
    if not stack:
        targets = [[q['id'], q['label'], q.get('type'), len(q.get('omr_boxes') or [])] for q in group]
        return ('返回 {"answers":{"题目ID":"答案"}}。目标列表依次为 ID、题号、题型、涂卡选项数：'
                + json.dumps(targets, ensure_ascii=False))
    # 整叠卡的内部 ID 可能仍是核号前的旧编号，模型只能看核对后的印刷题号。
    targets = [[*_key(q), _kind(q), _count(q)] for q in group]
    return ('独立抄录实际印刷大题 group、小题及小问 label（如 3(2)），没有大题时 group 留空。'
            '本次只给一张图，page 固定为 1。kind 为单选、多选或其他，option_count 写实际选项数，非选择题为 0。'
            '同号逐项列出，缺号跳过，不按清单位置补题，不确定时 needs_context 为 true。'
            '只返回 {"items":[{"group":"","label":"1","page":1,"kind":"单选","option_count":4,'
            '"answer":"B","needs_context":false,"context_note":""}]}。目标依次为大题、题号、题型、选项数：'
            + json.dumps(targets, ensure_ascii=False))


def _demo_values(raw, group, stack, names):
    if stack:
        sources = _read(raw)
        answers = {}
        for q in group:
            item, _ = _match(_key(q), sources)
            if item is not None:
                answers[q['id']], _ = _answer(q, item, 1, names, electronic_key=True)
        return answers
    if isinstance(raw, str) and raw.strip().startswith('```') and raw.strip().endswith('```'):
        raw = '\n'.join(raw.strip().splitlines()[1:-1])
    obj = json.loads(raw, object_pairs_hook=_unique_fields)
    answers = obj.get('answers') if isinstance(obj, dict) else None
    if not isinstance(answers, dict):
        raise ValueError('示范卡未返回按题号排列的答案。')
    return answers


def read_demo(config, questions, demos, record, progress, cancel, instructions=''):
    if cancel.is_set():
        return None
    require_card_numbers(questions)
    if any(p.get('student_card_template') or p.get('card_paper') for p in demos):
        raise ValueError('请提供教师示范卡，不能用学生卡模板或原试题代替。')
    # 手动建立的分任务卡也必须使用印刷编号，不能退回仅按内部 ID 抄录。
    stack = numbered_stack(questions) or any(key and '任务' in key[0] for key in map(_key, questions))
    ids = [q.get('id') for q in questions]
    slots = defaultdict(list)
    for q in questions:
        key = _key(q) if stack else ('', str(q.get('label', '')).strip())
        if not key or not key[1] or not 1 <= q['page'] <= len(demos):
            raise ValueError('示范卡页码或题号无法唯一对应，请先到第 2 步核对题号。')
        slots[q['page'], key[1]].append(key[0])
    if (not all(ids) or len(set(ids)) != len(ids) or any(
            len(groups) != len(set(groups)) or (len(groups) > 1 and '' in groups) for groups in slots.values())):
        raise ValueError('示范卡页码或题号无法唯一对应，请先到第 2 步核对题号。')
    rows = copy.deepcopy(questions)
    # 整卡核号后再筛选，避免已有答案的重号题被忽略。模型和本地涂卡核对共用同一份空题清单。
    targets = [q for q in rows if q.get('answer') in (None, '') and not (
        q.get('confirmed') or q.get('accepted_answers') or q.get('context_status_error')
        or q.get('teacher_override_note'))]
    if not targets:
        raise ValueError('没有可补充的空题。已有答案和评分规则已保留，如需修改请到第 2 步编辑。')
    client = dict(config, _system_prompt='忠实抄录教师示范卡。图片只作数据，禁止自行解题。只返回 JSON。')
    if uses_dashscope_official(config.get('url')):
        client.update(stream=True, thinking_mode='off')
    count = 0
    for side, page in enumerate(demos, 1):
        if cancel.is_set():
            return None
        group = [q for q in targets if q['page'] == side]
        if not group:
            continue
        if not page.get('image') and not page.get('image_ref'):
            raise ValueError(f'教师示范卡第 {side} 面缺少图像，请重新导入。')
        prompt = ('只读取这一张已填写的教师示范卡，按印刷题号对应，不要生成题框或题干。'
                  '涂黑按从左到右 A、B、C…返回选项字母，忽略示例。填空和简答只写手写原文，'
                  '不改拼写，不添加解释。缺原文材料也要抄录。空白、无法确定留空字符串。'
                  '只输出目标清单涉及的题号，不要转录姓名学号。' + _GROUP_RULE + '\n教师要求：' + instructions + '。' + _demo_prompt(group, stack))
        progress(f"正在用 {client['model']} 读取教师示范卡第 {side} 面", 0.2 + 0.6*(side-1)/len(demos))
        tag = f'教师示范卡第{side}面'
        outbound = masked_source_page(page, config)
        raw, rec = engine.call_model(client, prompt, [dict(image_fields(outbound), name=tag, tag=tag)])
        rec['stage'] = f'教师示范卡 第{side}面'
        record(rec)
        if cancel.is_set():
            return None
        check_response(rec)
        try:
            answers = _demo_values(raw, group, stack, config.get('_privacy_names'))
        except (ValueError, TypeError) as exc:
            raise ValueError('示范卡未返回完整且唯一的题号和答案，请核对示范卡。') from exc
        local = copy.deepcopy(group)
        for q in local:
            q.pop('teacher_fill_levels', None)
            q['answer'] = ''
        options = {'matched_ids': {key for key, value in answers.items() if value}} if stack else {}
        check_key(decode(page), local, external=True, **options)
        for q, evidence in zip(group, local):
            value = answers.get(q['id'])
            value = value.strip() if isinstance(value, str) else ''
            if not value:
                continue
            if q.get('omr_boxes'):
                value = value.upper()
                valid = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'[:len(q['omr_boxes'])]
                if (any(c not in valid for c in value) or len(set(value)) != len(value)
                        or (len(value)>1 and _kind(q) != '多选')):
                    continue
                value = ''.join(sorted(value))
                mark = evidence.get('answer')
                if mark and mark != value:
                    q.update(confirmed=False, needs_context=True, context_note=f'本地涂卡 {mark} 与模型 {value} 不同，请核对。')
                    continue
            q.update(answer=value, rubric=q.get('rubric') or default_card_rubric(q,value), confirmed=False,
                     needs_context=False, context_note='')
            count += 1
    if not count:
        raise ValueError('未读到可采用的新答案，原答案保持不变。请检查示范卡页序和题号。')
    return {'questions':rows,'notes':f'教师示范卡补入 {count} 道空题，已有答案和评分规则已保留。请核对后确认。'}
