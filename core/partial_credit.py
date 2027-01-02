"""检查半对与明确给分依据是否相符，不推断学生答中了哪些要点。"""
from decimal import Decimal
import re
import unicodedata


def teacher_rubric(q):
    # 仅剥离程序实际追加的旧版提示，不截断教师粘贴的文字或后续否定要求。
    text=str(q.get('rubric') or '')
    suffix=q.get('_grading_suffix')
    if isinstance(suffix,str) and suffix.startswith('\n学科规则（服从本题教师要求）：'):
        return text.removesuffix(suffix)
    return text


_REVOKED = r'(?:取消|废止|撤销|废除|作废|不再适用)'
_STOPPED = r'(?:撤回|停用|不再(?:执行|采用|实行|使用|有效|生效))'
_NOT_AUTHORIZED = r'(?:未|不|无)(?:经|获|有|得到)?(?:教师|老师)?(?:明确)?(?:授权|许可|允许|批准|同意|准许)'
_BINARY = r'只判对错|只给满分或零分|(?:只|仅|一律)(?:按|判|给|计)?全对(?:或|与|和|、)全错'


def blocks_partial_award(text, half, *, reference, explicit_only=False):
    """区分半对授权本身的限制、作答中的否定和独立的字迹复核条件。"""
    compact = text.replace(' ', '')
    compact = re.sub(r'分别(?=(?:为|是|计|占|:)?[0-9一二两三四五六七八九十])|不等权|(?:权重|分值)(?:不等|不一|不同)', '', compact)
    # “其他中间分”排除前一句已明确准许的半对。保留针对本题、半对本身或全部中间分的复核要求。
    if not reference and re.search(half, compact):
        compact = re.sub(r'(?<=[。;,])(?:其他|其它|其余)中间分(?:值)?(?:取值)?'
                         r'(?:请|需|须|应)?(?:交给?|由|请)?(?:老师|教师|人工)(?:核对|复核|确认|复查)'
                         r'(?=[。;!?]|$)', '', compact)
    # 仅排除独立的条件句。与给分相连的“须教师确认”仍须核对。
    compact = re.sub(r'(?:^|(?<=[。;!?]))(?:若|如|当)?(?:涂改|字迹|笔迹|书写|划改)(?:不清晰?|模糊|难辨)'
                     r'(?:时|者)?,?(?:请|交给?|由|须|需)?(?:老师|教师|人工)(?:核对|复核|确认)(?=[。;!?]|$)', '', compact)
    prohibition = rf'(?:禁止|严禁|拒绝|勿|别|不得|不许|不可|不能|不准|{_NOT_AUTHORIZED}|{_REVOKED})'
    if explicit_only:
        # 断词已有默认判法。“不得省略首字母，断词给半对”中的禁令针对省略，不针对给分。
        # 弱否定词只连接给分动作，避免把“未写首字母给半对”误当成禁止给分。
        action = (r'(?:再|自动|直接|判|给|予|出|计|评|为|按|算|得|打|接受|采用|设(?:置|立)?|'
                  r'支持|提供|认可|认定|承认|实行|允许|考虑|保留|使用)')
        before = rf'(?:(?:{prohibition}|不要|不可以)[^。,;!?]*|(?:不|无|未|没有){action}*[“‘「『"]?)'
    else:
        before = rf'(?:{prohibition}[^。;!?]*|(?:不|无|未)[^。,;!?]*)'
    # “不再使用旧教材，答对一项给半对”不应撤销后一句的授权。
    if re.search(_BINARY + '|' + before + half, compact) or re.search(_STOPPED + r'[^。,;!?]*' + half, compact):
        return True
    if re.search(half + r'(?:吗|么|呢|需|待|由|仅供|不适用|不允许|不予采用|禁止|不可|无效'
                 r'|[”’」』"]?[。;,]?(?:(?:的|此|该|上述)?(?:项|条)?(?:规定|规则|要求|办法|标准|做法|条款|政策|判法))?'
                 rf'(?:现已|已|现|现在|自?即日起)?(?:被|予以|正式)?(?:{_REVOKED}|{_STOPPED}))', compact):
        return True
    if explicit_only:
        return bool(re.search(half + r'[^。;!?]*(?:老师|教师|人工).{0,8}(?:决定|确认|核对|复核)', compact))
    # 旧项目可能把评分决定写在参考答案内，普通史实问句则不影响教师授权。
    if re.search(r'(?:老师|教师|人工).{0,8}(?:决定|确定|裁定|判断|核对|复核|确认|处理|裁决|把握)', compact):
        return True
    return ((not reference or bool(re.search(half + r'|partialcredit|评分|给分|判分|得分', compact)))
            and bool(re.search(r'是否|能否|可否|要不要|给不给|判不判|酌情|待定|另议|视情况|[?]', compact)))


_NUM = r'\d{1,4}(?:\.\d{1,4})?'
_POINT = r'分(?!钟|之|米|贝|秒|析|数|\d)'
_HALF_POINT = re.compile(rf'(?<!1)半(?={_POINT})')
_QUESTION_TOTAL = re.compile(rf'(?:本|此|该|每|这)(?:道|小)?题(?:分值|总计|共计|计|共|各占|各)?'
                             rf'(?:为|是|:|=)?({_NUM}){_POINT}')
_DEDUCTION = re.compile(rf'(?P<sum>共|总计|合计|一共|本题)?扣(?:除)?(?P<n>{_NUM}){_POINT}(?=$|[。,;])')
_SINGLE_ERROR = re.compile(rf'(?:^|[。,;])(?:(?:只有|仅有|仅|只)[^。,;]{{0,14}}(?:错误|有误|错|漏写|缺失)'
                           rf'|(?:只|仅)?(?:漏写|未写|缺少|缺)(?:单位|答句|算式)|满分{_NUM}分),$')
_TOTAL = re.compile(rf'(?:满分|总分|本题共|(?:^|[。,;(])共)(?:为|是|:)?({_NUM})(?:{_POINT}|(?=$|[。,;)]))')
_SERIES = re.compile(rf'(?:依次|分别)(?:为|是|计|占|:)?((?:{_NUM}分?[、,]){{1,15}}{_NUM}){_POINT}')
_WEIGHT = re.compile(rf'(?<![\d./⁄时])({_NUM}){_POINT}(?=$|[、,。;)])')
_UNEQUAL = re.compile(r'非等权|不等权|(?:权重|分值)(?:不等|不一|不同|有别)')
_RATIO_LIST = re.compile(rf'(?:权重|分值)(?:依次|分别)?(?:按|为|:)?({_NUM}(?:(?:[:∶比、,]{_NUM})+|(?:/{_NUM}){{2,}}))')
_QUOTE = re.compile(r'“[^”]*”|「[^」]*」|《[^》]*》|"[^"]*"|‘[^’]*’')
_LITERAL = re.compile(r'(?:教材|原文|书本|例句|原答|示例|引文|(?:材料|史料|资料|文献)[甲乙丙丁戊己A-Za-z\d]*)'
                      r'(?:原文|示例|举例|中|称|为)*(?:(?:记载|记述|写道|写到|指出|提到)[:,]|:)'
                      r'[^。;!?]*?(?=[。;!?]|$|,(?:学生|本题|实际|实得|得分|总得|应得|评分|合计))'
                      r'|(?<![第\d:])\d{1,2}(?:时|点|:)\d{1,2}分')
_DIGITS = str.maketrans('零〇一二两三四五六七八九', '001223456789')


def _points_number(match):
    """只在检查分值的副本中归一常见中文整数，年份等长串原样保留。"""
    raw = match[0]
    value = raw.translate(_DIGITS)
    if value in ('百', '1百'):
        return '100'
    if re.fullmatch(r'\d?十\d?', value):
        tens, ones = value.split('十')
        return (tens or '1') + (ones or '0')
    return value if len(value) == 1 and value.isdecimal() else raw


# 仅检查本题实际给分，不把满分、命中点数、材料中的普通分数或题规举例当作得分。
_EARNED = re.compile(
    rf'(?P<label>(?:本题|学生|最终|实际|总|实|应|共|只|独|仅)得分?|得分(?:率|比例)?|'
    rf'合计(?:得分?)?|总计(?:得分?)?|给分|评分|应给|应获|(?:^|[。,;(])(?:恰得|[得给])|'
    rf'(?:^|本题)(?={_NUM}分?/{_NUM}{_POINT}))(?:为|是|了|:|=)?'
    rf'(?P<earned>{_NUM})(?:分?[/⁄](?:满分|总分)?(?P<total>{_NUM})分?|(?P<percent>%)|{_POINT})'
    rf'(?=$|[。，,;:!?()、]|但|且|故|判|按|应|只能|不能|不宜|需)')


def _text(value):
    text = unicodedata.normalize('NFKC', str(value or ''))
    text = ''.join(_QUOTE.sub(' ', text).split())
    text = re.sub(r'(?<!不)[零〇一二两三四五六七八九十百千万]+', _points_number, text)
    text = _LITERAL.sub(' ', text)
    # “二分之一”与 ½ 一样表示比例，保留 Unicode 分数线，避免把 2 当成教师指定满分。
    return re.sub(rf'({_NUM})分之({_NUM})', r'\2⁄\1', text)


def _weights(rule, reason):
    unequal_ratio = any(len(set(map(Decimal, re.findall(_NUM, ratio[1])))) > 1
                        for text in (rule, reason) for ratio in _RATIO_LIST.finditer(text))
    values = {Decimal(m[1]) for m in _WEIGHT.finditer(rule)
              if not re.search(r'(?:满分|总分|共|合计|(?<![点项问])得|给|扣|判)(?:为|是|:)?$',
                               rule[max(0, m.start()-5):m.start()])}
    # 理由里的“第一点得 1 分、第二点得 0 分”是学生得分，不表示两点的分值不同。
    reported = {Decimal(m[1]) for m in _WEIGHT.finditer(reason)
                if re.search(r'(?:[点项问]|理由|步骤|分值)(?:为|占|:)?$', reason[max(0, m.start()-4):m.start()])}
    # 理由可能只列出答中的几项，不能用它们的分值覆盖题规里的权重或推算总分。
    series = _SERIES.search(rule)
    weights = [Decimal(n) for n in re.findall(_NUM, series[1])] if series else []
    listed = _SERIES.search(reason)
    if listed:
        reported.update(Decimal(n) for n in re.findall(_NUM, listed[1]))
    unequal = unequal_ratio or len(values) > 1 or len(reported) > 1 or len(set(weights)) > 1
    return unequal, sum(weights) if weights else None


def _wrong_ratio(ratio):
    if type(ratio) in (float, int):
        return ratio != .5
    if not isinstance(ratio, str):
        return False
    value = re.fullmatch(rf'({_NUM})(?:[/⁄]({_NUM})|(%))?', _text(ratio))
    if not value:
        return False
    total = Decimal(value[2] or (100 if value[3] else 1))
    return total <= 0 or Decimal(value[1]) * 2 != total


_CREDIT = r'(?:部分分(?:数)?|过程分|步骤分|部分得分)'
_STEP = r'(?:列式|算式|过程|步骤|计算|结果|答案|答句|单位|第\d+问)'
_PAIR = (rf'(?:(?<!\d)2(?:个)?(?:小问|问|项|步|部分|评分点)|'
         rf'(?<![与和、及]){_STEP}[与和、及]{_STEP})')


def _unclear_problem_credit(rule, verified, totals):
    """通用判分兼容“给部分分”，数学应用题还要从本题细则核实比例。"""
    from core.engine import _ZH_AWARD
    points = [Decimal(n) for n in re.findall(rf'{_CREDIT}[(为按即占:]?({_NUM}){_POINT}', rule)]
    half_point = re.search(rf'{_ZH_AWARD}0\.5{_POINT}', rule)
    if half_point and totals and totals != {1}:
        return True
    if points:
        return len(totals) != 1 or any(n <= 0 or n * 2 not in totals for n in points)
    if half_point or re.search(rf'半对|1半{_POINT}', rule):
        return False
    if re.search(rf'(?:{_CREDIT}[(为按即占:]?|{_PAIR}各占)(?:总分的?|满分的?)?'
                 r'(?:1半|50%|1[/⁄]2)(?![\d./])', rule):
        return False
    if re.search(_PAIR + r'(?:等权|分值相同|分值相等|各占相同比例)', rule):
        return False
    if ratio := _RATIO_LIST.search(rule):
        weights = [Decimal(n) for n in re.findall(_NUM, ratio[1])]
        return not (len(weights) == 2 and weights[0] == weights[1] > 0)

    pair = re.search(rf'{_PAIR}各(?:占|得|计)?({_NUM}){_POINT}', rule)
    steps = re.findall(rf'{_STEP}(?:正确)?(?:占|得|计|:)?({_NUM}){_POINT}', rule)
    if pair:
        steps = [pair[1], pair[1]]
    elif series := _SERIES.search(rule):
        steps = re.findall(_NUM, series[1])
    weights = list(map(Decimal, steps))
    total = sum(weights)
    if not weights or min(weights) <= 0 or (totals and totals != {total}):
        return True
    # 两项等权可直接核实；多项须同时有实得一半的证据和对应的评分点。
    if len(weights) == 2 and weights[0] == weights[1]:
        return False
    return not (verified and total / 2 in weights)


def half_problem(q, score):
    """核对模型的分值证据与教师授权，返回需要人工复核的理由。"""
    if not score or score.get('verdict') != 'partial':
        return ''
    reason = _text(score.get('reason'))
    rule = _text(teacher_rubric(q))
    from core.math_grading import is_math, is_v12_problem
    problem = is_v12_problem(q)
    if problem:
        # _text 已将“一半分值”转为“1半分值”。只将绝对分值“半分”按 0.5 分核算。
        # 只规范细则中的题目满分。“本题得4分”是实得分，“每题4分钟”是时间。
        # 在提取分项权重之前处理，避免把题目满分也计入分项。
        rule = _QUESTION_TOTAL.sub(r'满分\1分', _HALF_POINT.sub('0.5', rule))
        reason = _HALF_POINT.sub('0.5', reason)
    unequal, inferred = _weights(rule, reason)
    unequal = unequal or bool(_UNEQUAL.search(rule) or _UNEQUAL.search(reason))
    # 不能用模型自报的满分和得分率互相证明。
    rule_totals = {Decimal(n) for n in _TOTAL.findall(rule)}
    if not rule_totals and inferred is not None:
        rule_totals.add(inferred)
    reported_totals = {Decimal(n) for n in _TOTAL.findall(reason)}
    conflict = bool(rule_totals and reported_totals and rule_totals.isdisjoint(reported_totals))
    totals = rule_totals or reported_totals

    ratio = score.get('score_ratio')
    if _wrong_ratio(ratio):
        return f'模型给出得分比例 {ratio}，不能直接记半对，请教师核对。'
    math_task = is_math(q)
    if math_task and len(totals) == 1:
        # 只核对明确的总扣分，或说明仅有一处错误时给出的唯一扣分。不能自行累加分步扣分。
        deductions = list(_DEDUCTION.finditer(reason))
        for deduction in deductions:
            if deduction['sum'] or (len(deductions) == 1 and _SINGLE_ERROR.search(reason[:deduction.start()])):
                if Decimal(deduction['n']) * 2 != next(iter(totals)):
                    return '模型说明的扣分与半对不一致，请教师核对。'
    # 合计优先于各小项，不能把两个各得 1 分当成两次总得分。
    # 只复述“得 2 分判半对”没有说明这份作答实际得了几分。
    awards = [m for m in _EARNED.finditer(reason)
              if not (m['label'].strip('。,;(') in ('得','恰得')
                      and re.match(r',?(?:则|可|应)?(?:判|给|计)(?:为)?半对', reason[m.end():]))]
    final = [m for m in awards if m['label'].startswith(('合计', '总', '最终', '本题', '共得', '实得', '实际'))]
    verified = False
    for match in final or awards:
        if (match['total'] or match['percent']) and '分' not in match[0]:
            # “通分后，得1/2”既不能否决步骤分，也不能证明不等权的题恰得一半。
            label = match['label'].strip('。,;(')
            if (not unequal or math_task) and label in ('得', '合计', '总计'):
                continue
            if math_task and label == '学生得' and (unequal or re.match(
                    r'[,;。](?:而|但)?正确(?:结果|答案)', reason[match.end():])):
                continue
        if conflict:
            return '模型给出的满分与本题评分规则不一致，请教师核对。'
        earned = Decimal(match['earned'])
        if match['total']:
            total = Decimal(match['total'])
            # 实得 3/6 分与 3 分/6 分都指明满分 6，得分率 1/2 则只是占比。
            points = (match[0].endswith('分') or re.search(r'分[/⁄]|满分|总分', match[0])
                      or ('⁄' not in match[0] and match['label'] in ('实际得分', '本题得分', '本题得', '实得', '最终得分')))
            if totals and total not in totals and points:
                return '所报得分的满分与本题给分标准不同，请教师核对。'
        elif match['percent']:
            total = Decimal(100)
        elif len(totals) == 1 and (final or len(awards) == 1):
            total = next(iter(totals))
        else:
            continue
        if total <= 0 or earned * 2 != total:
            return f'模型给出的 {earned}/{total} 不能直接记半对，请教师核对。'
        verified = True
    if unequal and not verified:
        return '各评分点权重不同，缺少恰得总分一半的依据，请教师核对。'
    # 旧票不一定经过 apply_rubric。每张半对票都须核对授权，不能依赖理由中有数字或某个否定词。
    from core.engine import allows_partial
    if not allows_partial(q, spelling_vote=score):
        return '本题评分规则未允许半对，请教师核对。'
    if problem and _unclear_problem_credit(rule, verified, rule_totals):
        return '本题评分细则无法确认部分分恰好占总分一半，请教师核对。'
    return ''


def hold_for_score(q, row, *other_votes):
    """复判、仲裁也检查旧记录。只改副本，不让无依据的半对被相同判词投票通过。"""
    for vote in (row, *other_votes):
        if not vote:
            continue
        reason = str(vote.get('reason') or '')
        if vote.get('partial_score_hold') and vote.get('verdict') == 'needs_review':
            note = reason
        elif problem := half_problem(q, vote):
            note = problem + reason
        else:
            continue
        pending = dict(row, verdict='needs_review', reviewed=False, reason=note, partial_score_hold=True)
        pending.pop('score_ratio', None)
        pending.pop('auto_approved', None)
        return pending
