"""Local grading for a confirmed single-letter choice, without style scoring."""
import re
import unicodedata
from core.math_grading import symbol_answer

_KIND=re.compile(r'选择|单选|判断|正误|对错|词汇匹配|字母匹配|multiple[ -]choice|^choice$|true\s*(?:/|or|and)\s*false|^tf$',re.I)
_DOUBT=re.compile(r'无法辨认|无法确认字母|看不清|辨不清|难以辨认|不确定是|还是|多个|两[个种]|两个答案|并列|(?:illegib|ambiguous|multiple|unclear)',re.I)
_FORM=re.compile(r'规范(?:答案)?字母|字母(?:写法|形态|规范|大小写)|(?:不够|不太|不)规范|大小写|字形|书写不工整|handwriting style|letter form|capitalization',re.I)
_CORRECTION=re.compile(r'(?:划掉|划去|划除|擦掉|擦去|涂掉).{0,50}(?:另|未划|最终|保留)')
_ACTIVE_MULTIPLE=re.compile(r'(?:多个|两[个种]).{0,12}(?:未划|未擦|保留|都写)|(?:未划|未擦).{0,12}(?:多个|两[个种])')
_ALTERNATIVES=re.compile(r'[a-zA-Z]\s*(?:[／/、,，]|还是|或|和|与|or)\s*[a-zA-Z](?![a-zA-Z])',re.I)


def single_letter(text):
    text=unicodedata.normalize('NFKC',text or '').strip()
    m=re.fullmatch(r'([A-Za-z])[.。．]?',text) or re.fullmatch(r'\(\s*([A-Za-z])\s*\)',text)
    return m[1].upper() if m else None


def group_single_choice(q):
    """A scenario heading alone does not imply a letter-only task."""
    key=single_letter(q.get('answer'))
    if not key or key not in 'ABCD' or q.get('type')!='情景交际':return False
    group=q.get('group') or ''
    rubric=q.get('rubric') or ''
    text=' '.join((group,rubric,q.get('prompt') or ''))
    if re.search(r'多选|多项|不定项|选出所有|请解释|并解释|写出|说明理由|也可|允许|均可|或选|多种|select all',text,re.I):
        return False
    return bool(re.search(r'选择最佳答案|选出最佳答案|单选',group)
                and re.match(rf'^\s*{key}\s*选项',rubric,re.I)
                and not re.search(rf'(?!{key})[A-D]\s*选项',rubric,re.I))


def scoring_question(q):
    """Classify for transcription and scoring without changing print layout or model tiers."""
    if group_single_choice(q):
        return {**q,'type':'情景交际（单选）'}
    return q


def choice_key(q):
    kind=q.get('type','')
    group=str(q.get('group') or '')
    if q.get('pdf_geometry_kind')=='parentheses':kind+=' '+group
    rubric=q.get('rubric') or ''
    if re.search(r'多选|不定项|多项|选出所有|选择所有|可多选|select all|multiple answers',kind+' '+group+' '+q.get('prompt','')+' '+rubric,re.I):
        return None
    key=single_letter(q.get('answer',''))
    if not key or symbol_answer(q,key):return None
    if _KIND.search(kind):return key
    open_cues=re.compile(r'也可|或可|允许|不选|非选|写出|拼写|解释|说明理由|多种|连线')
    if re.search(r'单项选择|单选题|选择题',group) and not open_cues.search(rubric):
        return key
    # Some table-completion, dialogue, phonics, or matching tasks explicitly grade a single printed option.
    # The confirmed rubric must clearly specify letter-only grading without contradicting the key.
    if re.fullmatch(rf'选\s*{key}\s*得满分[，,]错选不得分[。.]?',rubric.strip(),re.I):return key
    if (re.search(r'选对字母得满分',rubric)
            and not open_cues.search(rubric)
            and not re.search(rf'选\s*(?!{key})[A-Z]\s*得满分',rubric,re.I)):
        return key
    if (re.search(rf'(?:相同|不同|正确|错误|一致|不一致)选\s*{key}[。.]?$',rubric.strip(),re.I)
            and not open_cues.search(rubric)
            and not re.search(rf'(?:相同|不同|正确|错误|一致|不一致)选\s*(?!{key})[A-Z]',rubric,re.I)):
        return key
    if (re.search(r'匹配题|补全对话|选句填空|选词配对',kind)
            and not open_cues.search(rubric)
            and re.search(rf'选对字母|选项\s*{key}|选\s*{key}(?![A-Za-z])|{key}\s*项',rubric,re.I)
            and not re.search(rf'选\s*(?!{key})[A-Z]\s*得满分',rubric,re.I)):
        return key
    if re.search(rf'[，,；;。]\s*对应选项\s*{key}[。.]?$',rubric.strip(),re.I) and not re.search(r'也可|或可|允许|不选|非选|写出|拼写|多种',rubric):
        return key
    return None


def has_choice_rubric(q):
    return bool(choice_key(q) and q.get('confirmed') and not q.get('needs_context'))


def choice_letters(q):
    key=choice_key(q)
    configured=q.get('option_letters')
    if isinstance(configured,(list,tuple,str)) and not isinstance(configured,str):
        letters=tuple(dict.fromkeys(filter(None,map(single_letter,configured))))
        if key in letters:return letters
    return tuple('TF' if key in ('T','F') else 'ABCDE' if key=='E' else 'ABCD')


_TF_INSTRUCTION = re.compile(
    r'(?<![A-Za-z])T\s*[/／、或和]\s*F(?![A-Za-z])|true\s*(?:/|or|and)\s*false|判断|正误|对错|^tf$',
    re.I)


def is_tf_question(q, peers=None):
    """A T/F key alone is insufficient if the rest of the group uses other options."""
    if single_letter(q.get('answer')) not in ('T', 'F'):
        return False
    if symbol_answer(q,single_letter(q.get('answer'))):
        return False
    options = q.get('option_letters')
    if options and (set(map(single_letter, options)) - {None, 'T', 'F'}):
        return False
    if any(_TF_INSTRUCTION.search(str(q.get(key) or '')) for key in ('type','group','prompt','rubric')):
        return True
    group = q.get('group')
    same_group = [p for p in peers or () if group and p.get('group') == group
                  and p.get('page') == q.get('page') and p.get('id') != q.get('id')]
    return bool(same_group and all(single_letter(p.get('answer')) in ('T', 'F') for p in same_group))


def repeated_choice(q,reading):
    if not has_choice_rubric(q):return None
    if (reading.get('is_blank') or reading.get('revision_state') or reading.get('revision')
        or re.search(r'叠写|覆盖|涂改|划掉|重叠|overlap|crossed|cross.out|written.over',
                     reading.get('note') or '',re.I)):
        return None
    text=unicodedata.normalize('NFKC',reading.get('transcription') or '').strip().upper()
    if not re.fullmatch(r'[A-Z](?:[ ,，、.。]*[A-Z])+[.。]?',text):return None
    letters=set(re.findall(r'[A-Z]',text))
    if len(letters)==1:
        letter=next(iter(letters))
        if letter in choice_letters(q):return letter
    return None


def normalize_choice_reading(q,reading):
    letter=repeated_choice(q,reading)
    if not letter:return False
    reading.update(raw_transcription=reading['transcription'],transcription=letter,
                   uncertain=False,note='重复书写同一选项字母')
    return True


def choice_verdict(q,t):
    if not has_choice_rubric(q):return None
    key=choice_key(q)
    if t.get('is_blank') and not (t.get('transcription') or '').strip():return None
    raw=t.get('transcription','')
    selected=single_letter(raw) or repeated_choice(q,t)
    note=t.get('note') or ''
    if not selected:
        if not raw.strip():return None
        verdict,reason='needs_review','需要确认学生最终选择的是哪一个字母'
    elif not repeated_choice(q,t) and (_ACTIVE_MULTIPLE.search(note) or _ALTERNATIVES.search(unicodedata.normalize('NFKC',note)) or (
            t.get('uncertain') and not ((_FORM.search(note) and not _DOUBT.search(note)) or _CORRECTION.search(note)))):
        verdict,reason='needs_review','可能有多个选项或字母无法确定'
    else:
        verdict='correct' if selected==key else 'incorrect'
        reason=f'学生选 {selected}，参考选项 {key}（不区分大小写或书写风格）'
    return {'id':q['id'],'verdict':verdict,'reason':reason,'suggested_answer':q['answer']}


def recover_choice_review(q,r):
    if r.get('tf_status') or r.get('reviewed') or r.get('verdict')!='needs_review':return False
    v=choice_verdict(q,r)
    if not v or v['verdict']=='needs_review':return False
    r.update(v,uncertain=False,is_blank=False)
    return True
