"""One output page per request, with shared references and exact-request reuse."""
import copy
import re,json
from core import engine
from core.curriculum import GRADE_BANDS, TAG_PROMPT, needs_tags, question_metadata


def generate_answers(config, prompt, pages, blank_count, record, progress=lambda text: None):
    questions, notes = [], []
    for page_no in range(1, blank_count + 1):
        progress(f'生成答案：第{page_no}/{blank_count}页（其余页保留作参考）')
        scoped = prompt + f'''
本次只输出“空白卷第{page_no}页”上的小题。其他试题页和补充资料仅作为跨页上下文，不输出那些页的题目。
page必须为{page_no}，不能根据图片次序重新编号。若本页只有阅读材料、没有题目，questions返回空数组。
精简输出以避免截断：只返回notes、questions。每题保留id、group、page、label、type、prompt、answer、rubric、needs_context、context_note、bbox、number_bbox。选择题另给report_letters（实际全部选项标号数组，如["A","B","C"]），同页独立选项另给option_boxes（以标号为键，值为该标号本身的紧致归一化[x0,y0,x1,y1]）。共享词库、跨页或不确定留空，勿框整段文字。
prompt保留完整解题条件和身份识别所需题干，长阅读原文不要逐题重复。rubric只写简短评分要点，每个独立答题格各有唯一id、单独bbox和该格的answer。表格比较级、最高级各自注明列名及原形词；同一行一格一项。
bbox为答题区；不要再重复输出write_box、mark_x、mark_y。坐标不确定填null。不要输出解题过程、无关提醒或排版空白。
题目按实际印刷位置逐题识别。紧接答题线的印刷数字也可能没有句点，注意保留该题。允许框重叠，不用统一行距推算。'''
        if blank_count>1:
            scoped+='\n扫描顺序可能与阅读顺序相反。先通读所有页，按印刷大题编号连接跨页的题干、对话、选项和材料。仅按实际作答空所在页输出一次。单独列出的选项 A–H、词库、阅读材料不是作答题，严禁当作独立小题。另一页提供了选项就结合两页解题，不因跨页标记缺资料。选择题框取题号前的完整括号，不能取句中横线。'
        scoped+=TAG_PROMPT
        fields=pages[page_no-1].get('native_fields',[]) if page_no<=len(pages) else []
        if fields and config.get('_math_work'):
            from core.math_grid import native_pages
            fields=native_pages([pages[page_no-1]])[0]['native_fields']
        if fields:
            index=[{'field_id':f['field_id'],'label':f.get('label'),'section':f.get('section'),
                    'prompt':f.get('prompt'),'column':f.get('column_text'),
                    'slots':f.get('slot_kinds',[])} for f in fields if f.get('field_id') and f['lines']]
            if index:
                scoped+='\n以下是从PDF底层读取的真实答题位索引。根据题干、题号和表格列匹配；对有对应项的小题另返回field_id与整数field_slot（从1开始）。同一编号有多个独立填空时，每空一个ID，field_slot按打印顺序；多行连续作文仍一题，不能拆成独立答案。表格每格一个ID。不要猜测索引或重复使用同一格。有索引的题只填引用，bbox和number_bbox填null，不猜框。没有对应索引的题仍应识别。\n'+json.dumps(index,ensure_ascii=False)
        if config.get('_math_work'):
            scoped+=('\n数学版面规则。独立填空、判断题括号和每个计算式仍逐格输出。'
                     '应用题或解决问题若在同一块留白连续作答，按印刷主编号只输出一题，label保留主编号，type写应用题。'
                     '把所有分问按顺序写进同一题的prompt、answer和rubric，逐问列出必要结果，不能省略第二问或把辅助图单独出题。'
                     '应用题的bbox覆盖从本题题干到下一题之前的完整解答空间，包含所有列式、答句和可用留白，禁止缩到教师笔迹或下划线。'
                     '双栏须注明左栏或右栏，题号重新起算时分别识别，number_bbox只框印刷题号。'
                     '竖排分数先核对分子、分母，除号与分数线分开。计算题prompt用纯算式，保留括号、×、÷、分数斜线和百分号。'
                     '若是独立解题，必须代回验算再填answer。教师卷则忠实提取，不改变其答案。')
        from core.long_work import context_pages
        visible=context_pages(pages,blank_count,page_no)
        if len(visible)<len(pages):
            scoped+='只提供部分页面，严格按图片上的原始页标签识别，不能按图片次序重新编号。缺少材料时标记 needs_context。'
        raw, rec = engine.call_model(config, scoped, visible)
        rec['stage'] = f'生成答案 第{page_no}/{blank_count}页'
        if rec.get('http_status') == 404:
            step = {'override':'第 1 步单独选择的拆题模型', 'stage':'模型设置中的自定义拆题阶段'}.get(
                config.get('_analyze_source'), '第 1 步显示的拆题模型')
            rec['error'] = (f"拆题第{page_no}/{blank_count}页 · {rec.get('error') or 'HTTP 404。'}"
                            f'请对照{step}与测试时的选择。未自动重试。')
        record(rec)
        obj = engine.parse_json(raw, rec)
        items = obj.get('questions')
        if not isinstance(items, list):
            raise ValueError(f'第{page_no}页未返回questions列表；请查看调用记录')
        if any(not isinstance(q, dict) or type(q.get('page')) is not int or q['page'] != page_no for q in items):
            raise ValueError(f'第{page_no}页返回了其他页的题目，已停止合并，请查看调用记录；不会自动重试')
        if items:
            for item in items:
                item.pop('context_status_error', None)  # 仅本地校验可设置此标记
            obj = engine.validate_questions(obj, blank_count)
            for q in obj['questions']:
                q = copy.deepcopy(q)
                from core.choice_stats import capture_options
                capture_options(q)
                metadata=question_metadata(q)
                q.pop('curriculum_tags',None);q.pop('knowledge_atoms',None)
                q.update(metadata)
                q['id'] = f'P{page_no}:' + q['id']
                questions.append(q)
        if obj.get('notes'):
            notes.append(f"第{page_no}页：{obj['notes']}")
    from core.worksheet_rows import collapse_options
    obj=engine.validate_questions({'questions': collapse_options(questions), 'notes': '\n'.join(notes)}, blank_count)
    if config.get('_math_work'):
        from core.math_judgments import bind
        bind(obj['questions'], pages[:blank_count])
    return obj


_PENDING_RUBRIC=re.compile(r'(?:[，,；;。]\s*)?待(?:教师|老师)?确认[。.!！\s]*$')
_OPEN_ANSWER=re.compile(r'开放|问答|简答|open.ended|short answer',re.I)
_TEACHER_RANGE=re.compile(
    r'(?:只(?:能|可)(?:从|在)|限(?:从|在|于)?)([A-Za-z\s,，、/]+)中(?:选|选择)')


def effective_rubric(q):
    text=q.get('rubric','') or ''
    if not q.get('confirmed'):return text
    text=_PENDING_RUBRIC.sub('',text.rstrip()).strip()
    return open_answer_rubric(q,text)


def open_answer_rubric(q,text):
    if not _OPEN_ANSWER.search(q.get('type','')):return text
    if '语义合理即判对' in text:return text
    match=_TEACHER_RANGE.search(text)
    if not match:return text
    items=list(dict.fromkeys(v.strip() for v in re.split(r'[,，、/]',match[1]) if v.strip()))
    if not items or any(not re.fullmatch(r'[A-Za-z]+(?:[ -][A-Za-z]+){0,4}',v) for v in items):
        return text
    # Preserve other teacher rules in addition to turning the note into an explicit criterion.
    return text+'。提及限定范围内任一选项（'+'、'.join(items)+'）且语义合理即判对；' \
           '写出范围外具体物品判错。参考答案是示例，接受合理简短回答及同义表述。'


def can_bulk_confirm(q, *, override=False):
    return bool(not q.get('context_status_error') and (override or not q.get('needs_context'))
                and q.get('answer','').strip() and q.get('rubric','').strip())


def confirm_rubric(q, *, individual=False):
    if q.get('context_status_error'):
        if not individual or q.get('needs_context') is not False or not q.get('answer','').strip():
            raise ValueError('资料状态异常，请核对后单独保存并确认此题。')
        if not effective_rubric(dict(q,confirmed=True)):
            raise ValueError('请填写实际评分规则。')
        q['teacher_override_note']=q.get('context_note') or q['context_status_error']
        q.pop('context_status_error')
        q.pop('context_note',None)
    q['confirmed']=True
    q['rubric']=effective_rubric(q)


def needs_answer(q):
    return not q.get('confirmed') and (q.get('needs_context') or any(
        not isinstance(q.get(key),str) or not q[key].strip() for key in ('answer','rubric')))


def fill_missing_answers(config, pages, questions, record, instructions=''):
    targets=[{k:q.get(k,'') for k in ('id','page','group','label','type','prompt','context_note')}
             for q in questions if needs_answer(q)]
    if not targets:return {}
    if len(pages)>8:
        from core.long_work import context_pages
        count=sum(str(p.get('tag','')).startswith('空白卷第') for p in pages)
        if not count:count=len(pages)
        merged={}
        for side in dict.fromkeys(q['page'] for q in targets):
            group=[q for q in questions if q.get('page')==side]
            merged.update(fill_missing_answers(config,context_pages(pages,count,side),group,record,instructions))
        return merged
    prompt=('只用所附试题和补充资料为指定题目补参考答案。按指定ID返回，不重新识别试卷、不重排题号。'
            '若资料仍不足，needs_context为true，说明缺少什么，不要编答案。'
            '若可作答，needs_context为false，给出非空answer和rubric（简明评分规则）。'
            '只返回JSON对象，结构为 {"items":[{"id":"题目ID","answer":"","rubric":"",'
            '"needs_context":true,"context_note":"","evidence_pages":[]}]}。evidence_pages仅使用所附图片的页标签。\n教师要求：'+instructions+
            '\n指定题目：'+json.dumps(targets,ensure_ascii=False))
    raw,rec=engine.call_model(config,prompt,pages)
    rec['stage']='仅补选中题的答案'
    record(rec)
    items=engine.parse_json(raw,rec).get('items')
    if not isinstance(items,list):raise ValueError('补答未返回题目列表，现有答案保持原样。')
    allowed={q['id'] for q in targets};seen=set();updates={}
    tags={p['tag'] for p in pages if p.get('tag')}
    for item in items:
        key=item.get('id') if isinstance(item,dict) else None
        if not isinstance(key,str) or key not in allowed or key in seen:
            raise ValueError('补答返回了未选中或重复的题目，现有答案保持原样。')
        seen.add(key)
        if item.get('needs_context') is True:
            note=item.get('context_note')
            if isinstance(note,str) and note.strip():updates[key]={'needs_context':True,'context_note':note.strip()}
        elif item.get('needs_context') is False:
            answer=item.get('answer');rubric=item.get('rubric')
            if isinstance(answer,str) and answer.strip() and isinstance(rubric,str) and rubric.strip():
                sources=item.get('evidence_pages')
                evidence=list(dict.fromkeys(p for p in sources if isinstance(p,str) and p in tags)) if isinstance(sources,list) else []
                updates[key]=dict(answer=answer.strip(),rubric=rubric.strip(),needs_context=False,
                                  context_note='',evidence_pages=evidence,confirmed=False)
    for q in questions:
        if config.get('_math_work') and q['id'] in updates:
            from core.math_check import flag_discrepancies
            change=updates[q['id']]
            candidate={**q,**change}
            if flag_discrepancies([candidate]):
                change.update(needs_context=True,context_note=candidate['context_note'])
        if q.get('context_status_error') and q['id'] in updates:
            change=updates[q['id']]
            note=change.get('context_note','')
            change.update(needs_context=True,context_note=(q['context_status_error']+' '+note).strip())
    return updates



def backfill_curriculum(config, questions, record, grade_band):
    if grade_band not in GRADE_BANDS:
        raise ValueError('请选择英语课标学段。')
    targets=[q for q in questions if needs_tags(q)]
    known={a['atom_key']:a['label'] for q in questions for a in question_metadata(q).get('knowledge_atoms',[])}
    updates={}
    for offset in range(0,len(targets),16):
        group=targets[offset:offset+16]
        prior={q['id']:q for q in group}
        inputs=[{k:q.get(k,'') for k in ('id','group','type','prompt','answer','rubric')} for q in group]
        prompt=TAG_PROMPT+f'本批采用 {grade_band}。只输出 {{"items":[{{"id":"原ID","curriculum_tags":{{}},"knowledge_atoms":[]}}]}}。'
        prompt+='已用过的考点：'+json.dumps(dict(list(known.items())[-100:]),ensure_ascii=False)
        prompt+='\n仅为下列小题补标签：'+json.dumps(inputs,ensure_ascii=False)
        raw,rec=engine.call_model(config,prompt,[])
        rec['stage']='补课标知识点';record(rec)
        items=engine.parse_json(raw,rec).get('items')
        if not isinstance(items,list):
            raise ValueError('模型未返回课标标签列表。')
        seen=set()
        for item in items:
            key=item.get('id') if isinstance(item,dict) else None
            if not isinstance(key,str) or key not in prior or key in seen:
                raise ValueError('模型返回了重复或未选中题号，现有题目保持原样。')
            seen.add(key)
            existing=question_metadata(prior[key])
            new=question_metadata(item)
            patch={}
            if tags:=new.get('curriculum_tags'):
                patch['curriculum_tags']={**tags,'grade_band':grade_band,**existing.get('curriculum_tags',{})}
            if 'knowledge_atoms' in new and 'knowledge_atoms' not in existing:
                patch['knowledge_atoms']=new['knowledge_atoms']
                known.update((a['atom_key'],a['label']) for a in patch['knowledge_atoms'])
            if patch:
                updates[key]=patch
    return updates


def apply_curriculum_updates(questions, updates):
    for q in questions:
        if q['id'] in updates:
            q.update(question_metadata(updates[q['id']]))
