"""对可无歧义解析的纯算式做精确比对。只提示矛盾，绝不改写师生答案。"""
from fractions import Fraction
import re

from core.math_grading import is_v12_problem, transcription_key


_TOKEN = re.compile(r'\d{1,10}(?:\.\d{1,10}|/[1-9]\d{0,9})?%?|[()+×÷-]')
_TRANSLATE = str.maketrans('（）［］[]−－＋＊*％', '()()()--+××%')
_KIND = re.compile('计算|运算|简算|算式|简便|脱式|口算|速算')
_SKIP = re.compile('估算|保留|近似|约等|取整|四舍五入|精确到|精确至|最简比|余数|填空|选择|判断|应用|方程|改错|纠错|面积|体积|单位')


def _value(s):
    if s.endswith('%'):
        return Fraction(s[:-1])/100
    return Fraction(s)


def evaluate(source):
    """只支持四则、分数、小数、百分数和括号。斜线是分数线，除法用 ÷。"""
    if not isinstance(source,str) or len(source)>140:
        return None
    text=source.translate(_TRANSLATE).strip().removesuffix('=').strip()
    if re.search(r'[^0-9%+×÷/().\s-]',text):
        return None
    items=[]
    while text:
        token=_TOKEN.match(text)
        if not token or len(items)>=64:
            return None
        items.append(token[0])
        text=text[token.end():].lstrip()
    if not any(s in ('+','-','×','÷') for s in items):
        return None
    stack=list(reversed(items))

    def expr(level=0):
        atom=stack.pop()
        if atom=='(':
            value=expr()
            if stack.pop()!=')':
                raise ValueError
        elif atom in ('-','+'):
            value=expr(3)*(-1 if atom=='-' else 1)
        elif atom[0].isdigit():
            value=_value(atom)
        else:
            raise ValueError
        while stack:
            op=stack[-1]
            priority={'+':1,'-':1,'×':2,'÷':2}.get(op,0)
            if priority<=level:
                break
            stack.pop()
            rhs=expr(priority)
            if op=='+':value+=rhs
            elif op=='-':value-=rhs
            elif op=='×':value*=rhs
            else:value/=rhs
        return value

    try:
        result=expr()
    except (IndexError,ValueError,ZeroDivisionError):
        return None
    if stack or len(str(result))>45:
        return None
    return result


def _alternatives(answer):
    # 只处理完整的纯数列表。不得从解题过程、注释或有单位的答案中抽取一个数字。
    text=answer.strip().translate(_TRANSLATE)
    m=re.fullmatch(r'([^()]+)\(或([^()]+)\)',text)
    if m:
        text=m[1]+'或'+m[2]
    values=[]
    for s in re.split('[或、]', text):
        s=s.strip()
        mixed=re.fullmatch(r'(\d{1,10})又(\d{1,10})/([1-9]\d{0,9})',s,re.ASCII)
        if mixed and int(mixed[2])<int(mixed[3]):
            values.append(int(mixed[1])+Fraction(int(mixed[2]),int(mixed[3])))
        elif re.fullmatch(r'[+-]?\d{1,10}(?:\.\d{1,10}|/[1-9]\d{0,9})?%?',s,re.ASCII):
            values.append(_value(s))
        else:
            return []
    return values


_FORMULA = re.compile(
    r'(?:^|[。；，：\n,:;=])\s*(?:列式\s*)?([0-9(][0-9\s×÷+()./%-]{2,125})'
    r'\s*([=≈])\s*([+-]?[0-9]{1,10}(?:\.[0-9]{1,8})?%?)(?![0-9.+×÷/%-])')
_RESULT = re.compile(r'(?:约为?|大约|大约是|≈)?\s*([+-]?[0-9]{1,10}(?:\.[0-9]{1,8})?%?)'
                     r'\s*([a-zA-Z一-龥]{1,4}|\([a-zA-Z一-龥]{1,4}\))?[。.]?')


def _substitution_issue(text, literal):
    """只代回细则中明列的单未知数方程，不从题意猜关系或计算新答案。"""
    if re.search('估算|取整|约等|近似|舍入|保留|换算|反例|错误示范|错解|若写|不可列|不能列|≈',text):
        return
    if not re.fullmatch(r'\d{1,10}(?:\.\d{1,8})?',literal):
        return
    var=r'[xX]'
    conclusion=re.search(rf'(?:解得|解得方程|解得结果为|所以|故)\s*[:：]?\s*({var})\s*=\s*(\d{{1,10}}(?:\.\d{{1,8}})?)(?=\s*([。；;，,]|$))',text)
    if not conclusion or _value(conclusion[2])!=_value(literal):
        return
    key=conclusion[1]
    prior=text[:conclusion.start()]
    # 等式必须独立出现，不能截取连等式、错例、说明文字中的局部算式。
    for statement in re.split(r'[。；;\n]',prior):
        m=re.fullmatch(r'\s*(?:方程|列方程|可列方程|方程为|列式)\s*[:：]?\s*([0-9xX.×÷/%+\-()=或\s]{3,275})',statement)
        if not m:
            continue
        for equation in m[1].split('或'):
            if (equation.count('=')!=1 or key not in equation or key.swapcase() in equation
                    or re.search(rf'{key}\s*[\d.(]|[÷/]\s*{key}|{key}\s*{key}',equation)):
                continue
            # 数字或分数紧接变量是小学方程中的系数。代入后仍只走有长度限制的四则解析。
            src=re.sub(rf'(?<=[0-9%)])\s*{key}', '×'+key, equation)
            left,right=src.replace(key,'('+literal+')').split('=')
            a,b=(evaluate('('+s+')+0') for s in (left,right))
            if a is not None and b is not None and a!=b:
                return f'把 {key}={literal} 代入评分规则中的方程，等号两边不相等。请核对原题、方程和参考答案。'


def _problem_discrepancy(answer,rubric):
    """只核对明确给出的单一结果和评分细则中指向该结果的数值等式。"""
    if not isinstance(rubric,str) or len(rubric)>1800:
        return
    final=_RESULT.fullmatch(answer.translate(_TRANSLATE).strip())
    if not final or re.search('至少|至多|最多|最少|取整|进一|去尾|估算|有效数字|单位换算|换算成|换算为',rubric):
        return
    supplied=_value(final[1])
    text=rubric.translate(_TRANSLATE)
    if '约' not in answer and '≈' not in answer and (issue:=_substitution_issue(text,final[1])):
        return issue
    for m in _FORMULA.finditer(text):
        source,sign,literal=m.groups()
        if _value(literal)!=supplied or literal.endswith('%')!=final[1].endswith('%'):
            continue
        prefix=re.split(r'[。；;\n]',text[:m.start(1)])[-1]
        suffix=re.split(r'[。；;\n]',text[m.end(3):])[0]
        if (re.search('反例|错误|错例|误算|误用|不可|不能|不得|若写|错写|不能写',prefix)
                or re.search('判错|不得分|不正确|不给分|错误',suffix)
                or re.match(r'\s*[+×÷/%-]',suffix)):
            continue
        exact=evaluate(source)
        if exact is None:
            continue
        places=len(literal.rstrip('%').partition('.')[2])
        scale=(100 if literal.endswith('%') else 1)*(10**places)
        approximate=(sign=='≈' or re.search('约|≈',answer) or re.search('保留|近似|四舍五入|精确到|精确至',text))
        if abs(exact-supplied)*scale>(Fraction(1,2) if approximate else 0):
            return f'评分规则中的 {source.strip()} {sign} {literal} 验算不一致。请核对原题、单位和参考答案。'


def _choice_discrepancy(kind,answer,rubric):
    """只核对规则末尾明确指定的单选结论，排除举例、选项分析与正误解释。"""
    if not isinstance(rubric,str) or len(rubric)>1800 or '多选' in kind:
        return
    symbols={'√':'√','✓':'√','✔':'√','对':'√','正确':'√','×':'×','✗':'×','✘':'×','错':'×','错误':'×'}
    options=r'正确|错误|[√✓✔×✗✘对错]' if re.search('判断|正误|对错',kind) else r'[A-H]'
    literal=answer.strip().upper()
    if not re.fullmatch(options,literal):
        return
    m=re.search(r'(?:^|[，,。；;！!\n])\s*(?:故|应|故应|所以|因此|最终|正确)?'
                r'(?:填|选|选择|判为|判断为|答案(?:为|是|[:：]))\s*[“「（(]?('+options+r')[”」）)]?\s*[。.]?\s*$',rubric)
    if m and symbols.get(m[1],m[1])!=symbols.get(literal,literal):
        return f'参考答案填了“{literal}”，评分规则最后写的是“{m[1]}”。请核对。'


def _unfinished_steps(q,text,reason):
    """答题中断时只提示教师看过程。以明确的只计结果要求为先。"""
    rule=str(q.get('rubric') or '')
    if (q.get('layout_source')!='math_problem' or not isinstance(reason,str)
            or re.search('只看结果|只计结果|只判结果|不计过程|无过程分|不给过程分|未完成不得分|只按结果|只给结果分',rule)):
        return False
    lines=text.translate(_TRANSLATE).replace('＝','=').strip().splitlines()
    if len(lines)<2:
        return False
    # 中间量已得出，但判因明确说未继续计算、未回答最终问题。
    stopped=bool(re.search('未继续|没有继续|没再计算',reason)
                 and re.search('未回答|未求出|未算出|未得出|没有回答',reason)
                 and not re.search('答[:：]|错误|算错|列式不对',text+' '+reason))
    if not stopped and not (
            re.search('仅|只算|只写|只求|尚未|没有完成|未完成',reason)
            and re.search('未(?:按|再|算|求|得出|给出|完成|继续)|没有(?:算|求|得出|完成|继续)|中断',reason)
            and re.fullmatch(r'\s*(?:\d{1,6}|=|.{1,48}[+×÷=-])\s*',lines[-1])):
        return False
    for line in (lines if stopped else lines[:-1]):
        step=_FORMULA.match(line.strip())
        if step and step[2]=='=' and evaluate(step[1])==_value(step[3]):
            return True
    return False


def _missing_question(q,text):
    """只有印刷要求或教师明确要求提问时检查。允许无问号的问句和“求……”写法。"""
    prompt=str(q.get('prompt') or '')
    rule=str(q.get('rubric') or '')
    requires=re.search(r'(?:提出|自拟|自编|写出)[^。；，,？！\n]{0,16}问题(?:并|再|，|。|$|[（(])',prompt+'。'+rule)
    if (not requires or q.get('layout_source')!='math_problem'
            or re.search(r'(?:无需|不用|不必|不要求|可以不|可不|免)[^。；，,]{0,8}(?:问题|问句|提问)|'
                         r'(?:可|允许|接受|可以)(?:直接)?(?:用|采用|按|套用)(?:题中|题目|给出的)?示例|'
                         r'只(?:看|判|计|需)(?:结果|解答|列式)',rule+'。'+prompt)):
        return False
    question=re.split(r'答\s*[:：]',text,maxsplit=1)[0]
    return not re.search(r'[?？]|多少|几[%一-龥]|能否|是否|吗|如何|怎样|哪[一-龥]|'
                         r'(?:^|[\n。；;])\s*(?:求|问|问题|试求|计算)[：:一-龥]',question)


_INDEX = r'[一二三四五六七八九十1-9]'
_PART = rf'(?:第(?:{_INDEX}|\({_INDEX}\))小?问|\({_INDEX}\)|[①-⑩])'
_OMITTED = r'(?:(?:尚未|未|没|没有)(?:作答|回答|解答|答|做|写|完成)|漏答|漏做)'
_OMISSION = re.compile(
    rf'(?:^|[。；;，,：:])(?:但|其中|然而)?(?:学生)?(?:'
    rf'{_PART}[:：]?(?:{_OMITTED}|留空|空白)|{_OMITTED}了?{_PART}|'
    rf'(?:只|仅)(?:答|回答|作答|完成|做)了?{_PART})(?=$|[。；;，,！!])')


def _multiple_parts(q):
    for field in ('prompt', 'rubric', 'answer'):
        text = transcription_key(q.get(field)).replace(' ', '')
        if (re.search(r'[两二三四五六七八九十2-9多]个?小?问|[?？].*[?？]', text)
                or len(set(re.findall(_PART, text))) >= 2):
            return True
    return False


def _missing_part(q, reason):
    """须题面有多问且判词明说漏答。合并作答、不标小问号或省略答句都不推定漏答。"""
    reason = transcription_key(reason).replace(' ', '')
    if not _OMISSION.search(reason) or not is_v12_problem(q) or not _multiple_parts(q):
        return False
    terms = transcription_key(str(q.get('prompt') or '') + '。' + str(q.get('rubric') or '')).replace(' ', '')
    return not (re.search(r'选做|任选|选答|择一|二选一|不计分|加分题|'
                          r'(?:不必|无需|不用|不要求|(?:可|可以|允许)不)(?:做|答(?!句)|回答|作答|完成)|'
                          rf'(?:只|仅)(?:需|要求)?(?:看|判|计|做|答|回答|作答){_PART}', terms)
                or re.search('假如|如果|即使|若|误判|已在.+答|实际已(?:答|写|完成)', reason))


def _quantity(text):
    m = _RESULT.fullmatch(text.strip())
    if m and not m.start(1):  # 不比较带“约”“≈”的数值
        return _value(m[1]), (m[2] or '').strip('()')


_MEASURES = (r'(?:平方|立方)?(?:毫米|厘米|分米|千米|公里|米)|公顷|(?:mm|cm|dm|km|m)(?![a-zA-Z])',
             r'千克|公斤|毫克|克|吨|kg|mg|g', r'毫升|升|mL|L', r'小时|分钟|秒', r'元|角|分(?!钟|米|之|数)')


def _may_convert(prompt, unit):
    # 题面常省略“换算”二字，如“每段 30 厘米，4 段共多少米”。不据裸数推断单位。
    return any(re.fullmatch(group, unit)
               and any(u != unit for u in re.findall(rf'(?:\d|多少|几)\s*({group})', prompt))
               for group in _MEASURES)


def _answer_tail(q, text):
    """单问末步与答句重述同一数量时，单独验算末步。不同单位、多个数量不跨行比较。"""
    parts = re.split(r'答\s*[:：]', text)
    if len(parts) != 2 or not is_v12_problem(q) or _multiple_parts(q):
        return text, False
    work, tail = parts
    answer = re.fullmatch(r'([一-龥]{0,20})\s*([+-]?[0-9].*)', tail.strip())
    if not answer or re.search('约|至少|至多|最多|最少|超过|不足|大概|接近', answer[1]):
        return text, False
    step = _quantity(work.rpartition('=')[2])
    stated = _quantity(answer[2])
    if not step or not stated or (step[1] and stated[1] and step[1] != stated[1]):
        return text, False
    if _may_convert(str(q.get('prompt') or ''), step[1] or stated[1]):
        return text, False
    if step[0] == stated[0]:
        return work, False
    # 数值不同还要排除中间量。只提示单个等式、无其他叙述、同单位且与单一参考量对应的冲突。
    if (not answer[1] and work.count('=') == 1 and step[1] == stated[1]
            and _quantity(str(q.get('answer') or '').translate(_TRANSLATE)) in (step, stated)
            and evaluate(work.partition('=')[0]) is not None):
        return work, True
    return text, False


def written_issue(q,row):
    """仅提示转录与判分的矛盾。绝不据计算结果替换原笔迹或直接给分。"""
    if (q.get('_grading_preset')!='数学 v1.2' or row.get('teacher_verdict')
            or row.get('is_blank') or row.get('model_request_failed') or row.get('revision_state')
            or row.get('verdict') not in ('correct','incorrect')):
        return
    text=row.get('transcription')
    if not isinstance(text,str) or not text or len(text)>1000:
        return
    if row['verdict']=='incorrect' and _unfinished_steps(q,text,row.get('reason')):
        return '有算对的步骤，可能还没答完。请按本题要求核对是否给过程分。'
    if row['verdict']=='correct' and _missing_question(q,text):
        return '题目要求先提问，转录里只确认了解答。请核对是否已提问，或可直接解答示例。'
    if row['verdict']=='correct' and _missing_part(q,row.get('reason')):
        return '判分理由指明有小问漏答，却判为全对。请逐问核对实际作答和给分依据。'
    kind=str(q.get('type') or '')
    if (row['verdict']=='incorrect' and re.search('开放|自拟|提出.{0,3}问题',kind+str(q.get('prompt') or ''))
            and re.match(r'\s*[=＝]\s*[一二三四五六七八九十][一-龥]',text)
            and re.search('[？?]',text) and '答' in text):
        return '自拟问题的开头疑似把手写汉字拆成了等号和数字，请核对问句与答句。'
    if (row['verdict']!='correct' or q.get('layout_source') not in ('math_problem','math_expression')
            or re.search('近似|约等|保留|精确|估算|取整|四舍五入|余数|舍去|换算|进一|去尾|只看结果',
                         str(q.get('prompt') or '')+str(q.get('rubric') or ''))):
        return
    work, conflict = _answer_tail(q, text.translate(_TRANSLATE).replace('＝','='))
    chain=work.strip().rsplit('=',2)
    if len(chain)<2 or not _RESULT.fullmatch(chain[-1].strip()):
        return
    lhs=chain[-2].strip()
    if not re.search('[+×÷-]',lhs) or re.search(r'[/]\s*\d+\s*/',lhs):
        return
    if _problem_discrepancy(chain[-1],lhs+'='+chain[-1]):
        return '末步等式验算与写下的结果不一致，但批改判对。请核对原式和末行笔迹。'
    if conflict:
        return '末步结果和答句中的数值不同，但批改判对。请核对末步与答句。'


def flag_discrepancies(items):
    count=0
    for q in items:
        if (q.get('confirmed') or q.get('needs_context') or q.get('answer_slot') or
                q.get('omr_boxes') or q.get('layout_source')=='manual'):
            continue
        kind=str(q.get('type') or '')+' '+str(q.get('group') or '')
        answer=q.get('answer')
        if not isinstance(answer,str) or len(answer)>160:
            continue
        if re.search('选择|单选|判断|正误|对错',kind):
            note=_choice_discrepancy(kind,answer,q.get('rubric'))
            if not note:
                continue
        elif re.search('应用题|解决问题|解答题',kind):
            note=_problem_discrepancy(answer,q.get('rubric'))
            if not note:
                continue
        elif _KIND.search(kind) and not _SKIP.search(kind+' '+str(q.get('rubric') or '')):
            exact=evaluate(q.get('prompt'))
            if exact is None:
                continue
            options=_alternatives(answer)
            if not options or all(v==exact for v in options):
                continue
            note=f'按识别到的算式验算得 {exact}，与参考答案不一致。请对照原题核对分数、括号和答案。'
        else:
            continue
        if note not in str(q.get('context_note') or ''):
            q['context_note']=' '.join(filter(None,[str(q.get('context_note') or ''),note]))
        q['needs_context']=True
        count+=1
    return count
