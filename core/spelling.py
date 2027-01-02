"""Grade closed spelling questions from literal handwriting, without autocorrection."""
import re
import unicodedata

from core.choices import choice_key
from core.marks import CHECK_VERDICTS, valid_box

_OPEN=re.compile(r'翻译|作文|写作|开放|简答|问答|造句|仿写|释义|改写|同义|translation|open.ended|essay|free.response',re.I)
_FIXED=re.compile(r'选词填空|词库填空|完形填空|单词拼写|拼写|词汇默写|单词默写|短语默写|首字母|单词填空|词形|用所给词|适当形式|比较级|最高级|spell(?:ing)?|word[ -]bank|word form|cloze',re.I)
_TASK_CUE=re.compile(r'选词填空|词库填空|用所给词|用括号内|适当形式|正确形式|首字母填空|根据首字母|按.*拼写|^\s*spell the words?\b|\b(?:from the word bank|correct form of the word)\b',re.I)
_SEMANTIC=re.compile(r'意思对即可|意思正确即可|语义正确即可|表达合理即可|同义表达.{0,5}(?:得分|给分|可接受|均可)|(?:接受|允许).{0,6}同义表达|不扣拼写|拼写不扣|拼写不作要求|忽略拼写|错拼不扣|不要求拼写|ignore spelling',re.I)
_SENSITIVE=re.compile(r'(?<!不)区分大小写|大小写必须|\bcase.sensitive',re.I)
_WORD=re.compile(r"[A-Za-z]+(?:['-][A-Za-z]+)*(?: [A-Za-z]+(?:['-][A-Za-z]+)*){0,3}")
_GLYPHS=re.compile(r"[A-Za-z '-]")
_NON_ENGLISH_ANSWER=re.compile(r'[\u3400-\u9fff\uf900-\ufaffāáǎàēéěèīíǐìōóǒòūúǔùǖǘǚǜüĀÁǍÀĒÉĚÈĪÍǏÌŌÓǑÒŪÚǓÙǕǗǙǛÜ]')


def _clean(text):
    return ' '.join(unicodedata.normalize('NFKC',text or '').replace('’',"'").split())


# Mask only the negated instruction, so a separate requirement still applies.
_OPTIONAL_FULL_WORD = re.compile(
    r'(?:不需要|不要求|不强制|无需|无须|不需|不用|不必|不要)(?:再|重新|重复)?'
    r'(?:(?:写出|填写|填入|写|填)?完整(?:的?单词|拼写|写出)?|写全)|'
    r"(?:no need to|do not|don't) (?:write|spell) (?:the )?(?:full|whole) words?",
    re.I,
)
_INITIAL_REQUIRED = r'首字母(?:也|同样|仍然|仍)?(?:须|需要|需|要(?!求)|必须|务必|应当|应该|应)'
_INITIAL_TARGET = r'首字母(?![之以]?后|以外|之外|开头的)'
_WRITE_INITIAL = (
    r'(?:再|重新|重复|一并|一起)?(?:写出|写上|抄写|填写|填上|填入|写|填|抄|保留|包含)'
    rf'(?:已给出?的|印刷的|所给的|给定的)?{_INITIAL_TARGET}'
)
# “不需要写出首字母”中的“要写出首字母”不能独立触发必写规则。
_OPTIONAL_INITIAL = re.compile(
    rf'(?:不需要|不要求|不强制|无需|无须|不需|不用|不必|不要|不应当|不应该|不应){_WRITE_INITIAL}'
)
# 已明确不用重写时，“首字母要大写”只描述大小写，不是必写简写。
_OPTIONAL_CASE_ONLY = re.compile(
    rf'{_INITIAL_REQUIRED}[大小]写[，,；; ]*(?:但)?(?:不需要|不用|不必|无需|无须)(?:再|重复|重新)?(?:写|填)'
)
# Preserve shorthand in saved rubrics. In question text, require a writing
# instruction so that e.g. “不允许省略标点” doesn't override a printed initial.
_RUBRIC_SHORTHAND = re.compile(
    rf'{_INITIAL_REQUIRED}|大小写必须|(?:不允许|不得|不能|禁止|不可|不许)(?:省略|省去|只写)(?=[。，；,;！!]|$)'
)
_INITIAL_FULL_ONLY = re.compile(
    r'完整(?:的)?单词|完整拼写|必须写全|请写全(?:整个)?单词|完整写出|写出完整|'
    r'(?:请|必须|务必)(?:把|将)(?:已给出的|印刷的)?首字母(?:也|一并|一起)?(?:写|填|抄)|'
    r'(?:^|[，,；;。：:\s])首字母也(?:写上|写出|填上|抄写)|'
    rf'(?:必须|务必|请|须|需要|需|要|应当|应该|应|要求){_WRITE_INITIAL}|'
    rf'{_INITIAL_REQUIRED}(?:再|重新|重复|一并|一起)?(?:写|填|抄|保留|包含)|首字母必[写填]|'
    r'首字母(?:不得|不能|不可|不允许|不许|禁止|不要|别|勿)(?:省略|省去|遗漏|漏掉|漏写|漏|缺写|缺|少写|不写|删去)|'
    r'(?:不允许|不得|不能|禁止|不可|不许|切勿|勿|不要|别)(?:省略|省去|只写|遗漏|漏掉|漏写|缺写|少写|不写|删去)'
    rf'(?:打印的|印刷的|给定的|所给的)?(?:{_INITIAL_TARGET}|后半|剩余|部分)|'
    r"\b(?:do not|don['’]t|never) (?:omit|skip|leave out) (?:the )?(?:first letter|initial)\b|"
    r'(?<![a-z])(?:full|whole) words?(?![a-z])',
    re.I,
)
_INITIAL_GAP = re.compile(r'(?<![a-zA-Z])([A-Za-z])([ \t\u00a0]*)[_＿]+')
_PLAIN_GAP = re.compile(r'[_＿]+')
_LEFT_ADJ = re.compile(r"([A-Za-z]+(?:'[A-Za-z]+)?)[ \t\u00a0]*[,.;:(\"'“‘]*[ \t\u00a0]*$")
_RIGHT_ADJ = re.compile(r"^[ \t\u00a0]*[,.;:)\"'”’]*[ \t\u00a0]*([A-Za-z]+(?:'[A-Za-z]+)?)")


def _single_blank_match(prompt):
    text = prompt or ''
    if len(_PLAIN_GAP.findall(text)) != 1:
        return None
    gap = _INITIAL_GAP.search(text)
    if gap and not (gap[2] and gap[1] in 'aAiI'):
        return gap, True
    return _PLAIN_GAP.search(text), False


def adjacent_printed_words(q):
    """Return immediately adjacent English words around a single blank in prompt."""
    prompt = (q or {}).get('prompt') or ''
    found = _single_blank_match(prompt)
    if not found:
        return '', ''
    gap, _ = found
    left_match = _LEFT_ADJ.search(prompt[:gap.start()])
    right_match = _RIGHT_ADJ.match(prompt[gap.end():])
    return (left_match[1] if left_match else ''), (right_match[1] if right_match else '')


def printed_initial_suffix(q, key):
    """Accept only a single explicitly printed initial in a confirmed English gap."""
    if not re.fullmatch(r'[A-Za-z]{3,}', key):
        return None
    rubric = q.get('rubric') or ''
    cues = [str(q.get(field) or '') for field in ('type', 'rubric', 'group', 'prompt')]
    if not any('首字母' in text for text in cues):
        return None
    if _RUBRIC_SHORTHAND.search(_OPTIONAL_CASE_ONLY.sub(' ', rubric)):
        return None
    if any(_INITIAL_FULL_ONLY.search(_OPTIONAL_INITIAL.sub(' ', _OPTIONAL_FULL_WORD.sub(' ', text)))
           for text in cues):
        return None
    # A standalone article or pronoun before a blank ("A ___", "I ___")
    # is not part of the answer. A second blank makes attribution ambiguous.
    prompt = q.get('prompt') or ''
    found = _single_blank_match(prompt)
    if not found:
        return None
    gap, has_initial = found
    if not has_initial:
        return None
    if (gap[1] != key[0] if _SENSITIVE.search(rubric) else gap[1].casefold() != key[0].casefold()):
        return None
    return key[1:]


def _raw_answer_keys(q):
    answer = _clean((q or {}).get('answer', ''))
    if not re.search(r'[A-Za-z]', answer) or _NON_ENGLISH_ANSWER.search(answer):
        return []
    possibilities = [re.sub(r"""^(['"])(.+)\1$""", r'\2', s.strip())
                     for s in re.split(r'\s*(?:/|；|;|、|或)\s*', answer)]
    return possibilities if all(_WORD.fullmatch(s) for s in possibilities) else []


def printed_initial_split_match(q, raw, keys, case_sensitive):
    """Recognize '<printed initial> <exact suffix>' only from original full reference answers."""
    if not raw or raw.count(' ') != 1:
        return False
    first, second = raw.split(' ')
    if len(first) != 1 or not first.isalpha() or not second.isalpha():
        return False
    base_keys = _raw_answer_keys(q)
    for ref in base_keys:
        suffix = printed_initial_suffix(q, ref)
        if not suffix:
            continue
        if case_sensitive:
            if first == ref[0] and second == suffix:
                return True
        elif first.casefold() == ref[0].casefold() and second.casefold() == suffix.casefold():
            return True
    return False


def only_single_words(keys):
    return bool(keys) and all(k.isascii() and k.isalpha() for k in keys)


def split_word_verdict(q, raw, spec):
    """只判定两段字母的拼写形式。初判须另外核对逐字转录，终审不能虚构该证据。"""
    keys, case_sensitive = spec
    if not re.fullmatch(r'[A-Za-z]+ [A-Za-z]+', raw):
        return None
    if printed_initial_split_match(q, raw, keys, case_sensitive):
        return 'correct'
    joined = raw.replace(' ', '')
    if any(joined == ref if case_sensitive else joined.casefold() == ref.casefold() for ref in keys):
        from core.engine import spelling_half_blocked
        return 'needs_review' if spelling_half_blocked(q) else 'partial'
    return None


def adjacent_printed_word_issue(q, raw, keys, case_sensitive):
    """Hold reads that duplicate or glue adjacent printed context words instead of misgrading."""
    if not q or not raw or not keys:
        return None
    left, right = adjacent_printed_words(q)
    if not left and not right:
        return None
    exact_match = (raw in keys if case_sensitive else raw.casefold() in {k.casefold() for k in keys})
    if exact_match or printed_initial_split_match(q, raw, keys, case_sensitive):
        return None
    left_cf = left.casefold()
    right_cf = right.casefold()
    adj = {w for w in (left_cf, right_cf) if w}
    key_cf = {k.casefold() for k in keys}
    raw_cf = raw.casefold()
    tokens = [tok.strip(".,;:'\"()（）") for tok in raw_cf.split()]
    tokens = [tok for tok in tokens if tok]
    if not tokens:
        return None
    max_words = max(len(k.split()) for k in keys)
    if len(tokens) == 1 and tokens[0] in adj and tokens[0] not in key_cf:
        return '读数与题干相邻印刷词相同，请核对题框与原字迹'
    if len(tokens) > max_words and ((left_cf and tokens[0] == left_cf) or (right_cf and tokens[-1] == right_cf)):
        return '读数疑似混入相邻印刷词，请核对题框与原字迹'
    compact = ''.join(tokens)
    for k in key_cf:
        if ' ' in k or len(k) < 2:
            continue
        if left_cf and compact == left_cf + k:
            return '读数疑似混入相邻印刷词，请核对题框与原字迹'
        if right_cf and compact == k + right_cf:
            return '读数疑似混入相邻印刷词，请核对题框与原字迹'
        if left_cf and right_cf and compact == left_cf + k + right_cf:
            return '读数疑似混入相邻印刷词，请核对题框与原字迹'
    return None


def spelling_spec(q):
    """Decide from the grading task, not just from a short reference answer."""
    from core.math_grading import is_math
    if q.get('_grading_preset')=='语文 v1.2' or is_math(q):
        return None
    if not q.get('confirmed') or q.get('needs_context') or choice_key(q):
        return None
    kind=q.get('type','')
    rubric=q.get('rubric','')
    if _OPEN.search(kind) or _SEMANTIC.search(rubric):
        return None
    table=q.get('answer_slot') and q.get('slot_name') in ('比较级','最高级')
    if not (table or _FIXED.search(kind) or _TASK_CUE.search(q.get('prompt','')) or _FIXED.search(rubric)):
        return None
    answer=_clean(q.get('answer',''))
    # Never route Chinese word-bank /默写 or toned Hanyu Pinyin items into the ASCII-only English letter checker.
    if not re.search(r'[A-Za-z]',answer) or _NON_ENGLISH_ANSWER.search(answer):
        return None
    possibilities=[re.sub(r"""^(['"])(.+)\1$""",r'\2',s.strip())
                   for s in re.split(r'\s*(?:/|；|;|、|或)\s*',answer)]
    # A long answer or an unparsed explanation is not a safe exact key.
    keys=possibilities if all(_WORD.fullmatch(s) for s in possibilities) else []
    if not keys and not (_FIXED.search(kind) or table):return None
    sensitive = bool(_SENSITIVE.search(rubric))
    seen = {k if sensitive else k.casefold() for k in keys}
    for key in list(keys):
        suffix = printed_initial_suffix(q, key)
        if suffix:
            token = suffix if sensitive else suffix.casefold()
            if token not in seen:
                keys.append(suffix)
                seen.add(token)
    return keys, sensitive


def merge_spelling_results(run,checked,paper):
    """Update only the requested questions in the teacher's existing run."""
    import copy
    from core.geometry import check_box
    from core.marks import padded
    from core.layout import output_issue
    from core.revisions import merge_rechecked_answer

    byid={r['id']:r for r in checked['results']}
    rows=copy.deepcopy(run['results'])
    for old in rows:
        new=byid.get(old['id'])
        if not new:continue
        if new.get('revision_state'):
            previous=next((o for o in run.get('original_results',[]) if o['id']==old['id']),None)
            merge_rechecked_answer(old,new,previous,move_teacher=False)
            continue
        if old.get('revision_state'):continue
        previous=old['verdict']
        if (old.get('teacher_verdict') or
            (old.get('reviewed') and any(original.get('id')==old['id'] and
             (original.get('verdict')!=previous or original.get('transcription')!=old.get('transcription'))
             for original in run.get('original_results',[])))):
            continue
        preserve=not output_issue(old) and new['verdict']==previous and (
            _clean(old.get('transcription',''))==_clean(new.get('transcription',''))) and (
            bool(old.get('is_blank'))==bool(new.get('is_blank')))
        for key in ('transcription','literal_chars','reason','verdict','uncertain','note','spelling_checked','suggested_answer','score_ratio'):
            old.pop(key,None)
            if key in new:old[key]=copy.deepcopy(new[key])
        if preserve:continue
        old['reviewed']=False
        blank_changed=bool(old.get('is_blank'))!=bool(new.get('is_blank'))
        old['is_blank']=new.get('is_blank',False)
        b=old.get('mark_box')
        if not valid_box(b) or blank_changed:
            for key in ('mark_box','position_pending','geometry_review','geometry_note','print_number_bbox',
                        'candidate_bbox','candidate_source','ink_bbox','answer_bbox','mapping_note'):
                old.pop(key,None)
                if key in new:old[key]=copy.deepcopy(new[key])
        elif previous!=new['verdict'] and not old['is_blank']:
            cx,cy=(b[0]+b[2])/2,(b[1]+b[3])/2
            if new['verdict'] in CHECK_VERDICTS:
                size=min(old.get('check_mm') or 6,2*paper[0]*min(cx,1-cx),2*paper[1]*min(cy,1-cy)/.72)
                old['mark_box']=check_box((cx,cy),paper,size)
            elif valid_box(old.get('ink_bbox')):
                old['mark_box']=padded(old['ink_bbox'],.004,.003)
        if new['verdict']=='incorrect' and previous in CHECK_VERDICTS and not old['is_blank'] and not valid_box(old.get('ink_bbox')):
            old['geometry_review']=True
    return rows


_COMPETITION=re.compile(
    r'划[掉去]|涂改|擦[掉去]|残片|残留|多(?:个|处|答)|两(?:个|处|种)|邻题|上一题|下一题|裁图|截断|相邻印刷词|印刷词|'
    r'multiple|(?:two|another) (?:words?|answers?)|crossed|fragment',re.I)


def clear_spelling_read(row):
    if not row or any(row.get(k) for k in (
        'is_blank','revision','revision_state','other_choice_box','crop_suspect',
        'source_location_conflict','model_request_failed','final_source_conflict')):
        return False
    reason=row.get('reason') or ''
    if reason.startswith('读到的笔迹片段多于本题要求，请确认是否含旧答案残片'):
        reason=''  # Old generic rule is not visual evidence of a second answer.
    return not _COMPETITION.search(' '.join((str(row.get('note') or ''),reason,str(row.get('mapping_note') or ''))))


def spacing_agreement(first,second,q):
    """Only forgive segmentation when both readings independently match this key."""
    spec=spelling_spec(q)
    if not spec:return False
    keys,sensitive=spec
    def letters(value):
        words=_clean(value)
        if not re.fullmatch(r'[A-Za-z]+(?: [A-Za-z]+)*',words):return ''
        compact=words.replace(' ','')
        return compact if sensitive else compact.casefold()
    readings=set()
    for row in (first,second):
        if (not clear_spelling_read(row) or row.get('uncertain') or row.get('rejected_read')
                or row.get('geometry_review') or row.get('position_pending')):return False
        raw=row.get('transcription','')
        if not letters(raw):return False
        readings.add(_clean(raw))
        chars=row.get('literal_chars')
        if chars is not None:
            if not isinstance(chars,list) or not all(isinstance(c,str) for c in chars):return False
            readings.add(_clean(''.join(chars)))
    if len(readings)<2 and not (any(' ' in k for k in keys) and
            all(r.get('reason','').startswith('字母完整，但词组间隔') for r in (first,second))):return False
    values={letters(s) for s in readings}
    if len(values)!=1:return False
    matched=[key for key in keys if letters(key) in values]
    # 两遍在同一单词的不同位置断开，不能靠删除空格把两个半对升级为全对。
    if only_single_words(matched) and any(' ' in s and split_word_verdict(q,s,spec)!='correct' for s in readings):
        return False
    return bool(matched)

def spelling_similarity(raw,keys):
    """Best normalized Levenshtein similarity to an acceptable reference."""
    raw=_clean(raw).replace(' ','').casefold()
    if not raw:return None
    def compare(ref):
        ref=ref.replace(' ','').casefold()
        previous=list(range(len(ref)+1))
        for i,a in enumerate(raw,1):
            row=[i]
            for j,b in enumerate(ref,1):
                row.append(min(previous[j]+1,row[-1]+1,previous[j-1]+(a!=b)))
            previous=row
        return 1-previous[-1]/max(len(raw),len(ref),1)
    return max((compare(ref) for ref in keys),default=None)


def spelling_verdict(q,t,spec,isolated):
    keys,case_sensitive=spec
    raw=_clean(t.get('transcription',''))
    chars=t.get('literal_chars')
    if only_single_words(keys):
        punctuation='.,;:\'"'
        raw=raw.strip(punctuation).strip()
        if isinstance(chars,list) and all(isinstance(c,str) and len(c)==1 for c in chars):
            start,end=0,len(chars)
            while start<end and (chars[start].replace('’',"'") in punctuation or chars[start].isspace()):start+=1
            while start<end and (chars[end-1].replace('’',"'") in punctuation or chars[end-1].isspace()):end-=1
            chars=chars[start:end]
        t={**t,'transcription':raw,'literal_chars':chars}
    printed_issue = adjacent_printed_word_issue(q, raw, keys, case_sensitive)
    if printed_issue:
        return dict(id=q['id'], verdict='needs_review', reason=printed_issue,
                    suggested_answer=q['answer'], spelling_checked=True)
    valid_chars = (isinstance(chars, list) and bool(chars) and len(chars) <= 100
                   and all(isinstance(c, str) and _GLYPHS.fullmatch(c.replace('’', "'")) for c in chars)
                   and _clean(''.join(chars)) == raw)
    split = split_word_verdict(q, raw, spec) if not t.get('uncertain') and isolated and clear_spelling_read(t) else None
    if split == 'correct' and valid_chars:
        return dict(id=q['id'], verdict='correct', reason='印刷首字母与手写后半词核对一致',
                    suggested_answer=q['answer'], spelling_checked=True)
    if split == 'needs_review':
        return dict(id=q['id'], verdict='needs_review', partial_score_hold=True,
                    reason='单词内部断开，本题限制半对，请教师核对。',
                    suggested_answer=q['answer'], spelling_checked=True)
    if split == 'partial' and (chars is None or (isinstance(chars,list) and all(isinstance(c,str) for c in chars)
                                                and _clean(''.join(chars))==raw)):
        return dict(id=q['id'],verdict='partial',score_ratio=.5,
                    reason='单词内部断开，书写不规范，按半对扣一半',
                    suggested_answer=q['answer'],spelling_checked=True)
    if keys and len(raw.split())>max(len(key.split()) for key in keys):
        verdict,reason='needs_review','读到的笔迹片段多于本题要求，请确认是否含旧答案残片或另一处作答'
    elif t.get('uncertain') and isolated and certainly_wrong(t,keys,case_sensitive):
        verdict,reason='incorrect','虽有个别笔迹不清，但已读清的部分排除了本题所有参考拼写'
    elif t.get('uncertain') or (not raw and not t.get('is_blank')):
        verdict,reason='needs_review','有字母无法辨认或有多个未划掉的答案，请看原字迹'
    elif t.get('is_blank') and not raw and not chars:
        verdict,reason='incorrect','本题未作答'
    elif not isolated:
        verdict,reason='needs_review','未能单独截取这一题的手写，请核对原字迹'
    elif (not isinstance(chars,list) or not chars or len(chars)>100 or
          not all(isinstance(c,str) and _GLYPHS.fullmatch(c.replace('’',"'")) for c in chars)):
        verdict,reason='needs_review','模型没有给出可靠的逐字母结果，请核对原字迹'
    elif _clean(''.join(chars))!=raw:
        verdict,reason='needs_review',f'整词读成「{raw}」，逐字母读成「{_clean("".join(chars))}」，请核对原字迹'
    elif not keys or not _WORD.fullmatch(raw):
        verdict,reason='needs_review','参考答案或手写格式无法逐字核对，请核对原字迹'
    else:
        match=raw in keys if case_sensitive else raw.casefold() in [s.casefold() for s in keys]
        if not match and any(' ' in ref and ref.replace(' ','').casefold()==raw.replace(' ','').casefold() for ref in keys):
            return dict(id=q['id'],verdict='needs_review',reason='字母完整，但词组间隔不明确，请核对原图',
                        suggested_answer=q['answer'],spelling_checked=True)
        verdict='correct' if match else 'incorrect'
        reason='逐字母核对一致' if match else f'实际写的是「{raw}」，拼写与可接受答案不符'
    return dict(id=q['id'],verdict=verdict,reason=reason,suggested_answer=q['answer'],
                spelling_checked=True)


def certainly_wrong(t,keys,case_sensitive):
    """Only reject where every allowed spelling is excluded by known text."""
    import re
    raw=_clean(t.get('transcription',''))
    chars=t.get('literal_chars')
    note=t.get('note') or ''
    if (not keys or t.get('is_blank') or t.get('revision') or
            re.search(r'划[掉去]|涂改|擦[掉去]|多个|两(?:个|种)|邻题|上一题|下一题|裁图|不确定.*(?:题|位置)|multiple|crossed|another answer',note,re.I)
            or not isinstance(chars,list) or not chars or len(chars)>100 or
            not all(isinstance(c,str) and (c=='?' or _GLYPHS.fullmatch(c)) for c in chars)):
        return False
    literal=_clean(''.join(chars))
    if literal.casefold()!=raw.casefold() or sum(c.isalpha() for c in literal)<3:return False
    alt=t.get('possible_reading')
    patterns=[literal]
    if isinstance(alt,str) and _WORD.fullmatch(_clean(alt)):patterns.append(_clean(alt))
    # If the model marked uncertainty but did not identify its location, give
    # one edit of leeway per spelling. One doubtful letter cannot fail it.
    def possible(s,k):
        if not case_sensitive:s,k=s.casefold(),k.casefold()
        if '?' in s:return bool(re.fullmatch(''.join('.' if c=='?' else re.escape(c) for c in s),k))
        if abs(len(s)-len(k))>1:return False
        if len(s)==len(k):return sum(a!=b for a,b in zip(s,k))<=1
        if len(s)<len(k):s,k=k,s
        return any(s[:i]+s[i+1:]==k for i in range(len(s)))
    return all(not possible(s,k) for s in patterns for k in keys)


def spelling_window(q,evidence):
    """Use the answer space only; never request a word bank as a hint."""
    box=q.get('write_box')
    if not valid_box(box):return None
    ink=evidence.get('ink_bbox')
    if (evidence.get('ink_state')=='ink' or evidence.get('ink_review_reason')=='minor_overlap') and valid_box(ink):
        return [max(0,ink[0]-.008),max(0,ink[1]-.006),
                min(1,ink[2]+.008),min(1,ink[3]+.006)]
    x,y,u,v=box
    return [max(0,x-.012),max(0,y-.007),min(1,u+.014),min(1,v+.007)]


READ_LITERAL=('严格拼写：相应小图里只逐个抄手写字符，不做完形填空。'
              '不要根据题意、印刷词或词典补字、换字或重排；不是单词的拼法也照抄。'
              '先在 literal_chars 数组中逐个列出所见字符（词间空格是一个字符），'
              '再把数组原样拼接为 transcription。'
              '某字符看不清时用「?」占位并设 uncertain=true；没有手写时数组为空。'
              '若字形确有另一种读法，另填 possible_reading，不能用正确拼写猜读法。'
              '只读最终未划去的作答；如果有两个未划去的答案，标 uncertain=true。'
              '不抄印刷文字、下划线、教师批注。'
              '每题返回 id、literal_chars、transcription、uncertain（布尔值）、'
              'is_blank（布尔值，确定未写才为 true）、answer_bbox（手写紧框或 null）、note。'
              '只返回一个 JSON 对象，items 为逐题结果数组。')
