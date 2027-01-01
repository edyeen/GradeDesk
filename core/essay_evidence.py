"""Check final essay decisions locally, after model review and before approval."""
import re

from core import subjects
from core.engine import allows_partial
from core.marks import DECIDED
from core.regrade import hand_checked


def essay_questions(project, questions):
    """Keep only the original task and rubric. A subject hint is not a deduction rule."""
    if not subjects.is_preset(project, '语文', '1.2'):
        return {}
    hint = subjects.hint(project)
    return {
        q['id']: dict({key:value for key,value in q.items() if key!='_grading_preset'},
                      rubric=(q.get('rubric') or '').removesuffix(hint))
        for q in questions
        if (q.get('confirmed') and not q.get('omr_boxes')
            and re.fullmatch(r'(?:语文|命题|半命题|材料|看图|话题|单元)?(?:作文|习作)题?', (q.get('type') or '').strip()))
    }


# Match explicit reading warnings only. Short writing, punctuation and the word
# “片段” alone are not evidence of a missing page. Never search the answer itself.
_WARNING = re.compile(
    r'(?:作文|原稿|正文)?(?:疑似|可能|疑有|存在)?(?:缺页|缺少(?:续页|下一页)|残篇|仅见部分正文|被截断|'
    r'续页待核(?:对)?|(?:关键处?)?字迹(?:难辨|不清|无法辨认)|涂改(?:去留|处)?(?:不清|难辨|无法辨认))'
)
_QUOTE = re.compile(r'【([^【】「」]+)】|「([^【】「」]+)」')


def _unclear(row):
    if row.get('uncertain') or row.get('crop_suspect') or row.get('revision_state') == 'ambiguous':
        return True
    for key in ('note', 'reason'):
        text = _QUOTE.sub(' ', str(row.get(key) or ''))
        if any(_WARNING.fullmatch(part.strip()) for part in re.split(r'[，。；：,;:\n！!]', text)):
            return True
    return False


def _supported(question, vote):
    """Each marked quote must come verbatim from one source in this very vote."""
    reason = vote.get('reason')
    answer = vote.get('transcription')
    if not isinstance(reason, str) or not isinstance(answer, str):
        return False
    explanation = _QUOTE.sub('', reason.removeprefix('疑点终审：'))
    if re.search(r'[【】「」]', explanation) or not re.search(r'[^\W_]', explanation):
        return False
    criteria, quotes = False, False
    for rule, quote in _QUOTE.findall(reason):
        if rule:
            if not rule.strip() or not any(rule in (question.get(k) or '') for k in ('prompt', 'rubric')):
                return False
            criteria = True
        if quote:
            if not quote.strip() or quote not in answer:
                return False
            quotes = True
    return criteria and quotes


def _hold_reason(q, row, pair):
    votes = [pair.get(key) or {} for key in ('first', 'second')]
    # dual_review.both_wrong replaces the final reason with a generic summary.
    summary = row.get('score_basis') == 'both_wrong' and row['verdict'] == 'incorrect'
    check_pair = summary or pair.get('state') == 'agreed'
    if _unclear(row) or (check_pair and any(_unclear(vote) for vote in votes)):
        return '作文材料、续页或保留字迹待核，请教师查看原卷。'
    text = str(row.get('transcription') or '').strip()
    if row.get('is_blank') and not text:
        return None
    if q.get('needs_context'):
        return '作文题目所需材料不全，请教师核对评分依据。'
    if not text or row.get('is_blank'):
        return '作文转录与作答状态不符，请教师核对原卷。'
    if row['verdict'] == 'correct':
        return None
    if row['verdict'] == 'partial' and not allows_partial(q):
        return '本题未明确授权作文半对，请教师确认评分要求。'
    if not summary and not _supported(q, row):
        return '作文扣分缺少可核对的【本题要求】、「保留原文」或说明，请教师核对。'
    if check_pair:
        # A matching verdict cannot substitute for the second reader's own evidence.
        for vote in votes:
            if (vote.get('id') != row['id'] or vote.get('verdict') != row['verdict'] or vote.get('is_blank')
                    or vote.get('model_request_failed')
                    or str(vote.get('transcription') or '').strip() != text or not _supported(q, vote)):
                return '作文两次判分的转录或引文依据不足，请教师核对两次记录。'
    return None


def hold_unsupported_essays(run, essays, touched, *, replayed=False):
    """Only downgrade fresh model decisions. Leave original readings and audit votes intact."""
    if not essays or not touched:
        return 0
    pairs = (run.get('dual_review') or {}).get('items') or {}
    ties = (run.get('precision_review') or {}).get('items') or {}
    held = resolved = 0
    for i, row in enumerate(run.get('results', ())):
        key = row.get('id')
        if (key not in essays or key not in touched or row.get('verdict') not in DECIDED
                or row.get('teacher_verdict') or row.get('manual_mark') or row.get('model_request_failed')):
            continue
        # Local score replay and card adjudication can set reviewed=True without a teacher.
        if not replayed and hand_checked(row) and not (row.get('card_judge') or {}).get('accepted'):
            continue
        pair = pairs.get(key) or {}
        reason = _hold_reason(essays[key], row, pair)
        if not reason:
            continue
        pending = dict(row, verdict='needs_review', reviewed=False, is_blank=False, reason=reason)
        for field in ('score_ratio', 'score_basis', 'auto_approved'):
            pending.pop(field, None)
        if row.get('auto_review') == 'resolved':
            pending['auto_review'] = 'unresolved'
        run['results'][i] = pending
        held += 1
        if (pair.get('state') == 'resolved' or (ties.get(key) or {}).get('state') == 'resolved'
                or row.get('auto_review') == 'resolved'):
            resolved += 1
    summary = run.get('auto_review_summary')
    if resolved and not replayed and summary:
        summary['resolved'] = max(0, summary.get('resolved', 0) - resolved)
    return held
