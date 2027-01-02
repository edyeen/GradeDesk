"""Independent visual review and comparison records, separate from teacher grading."""
from copy import deepcopy
from hashlib import sha256
from itertools import combinations
import re
from urllib.parse import urlsplit

from core.auto_review import clear_deduction, choice_in_place_agrees
from core.auto_review import (_certain, _text as _normalized_text, review_plan, location_evidence_confirmed,
                             deduction_requires_review, final_locations_disagree)
from core.layout import review_issue
from core.marks import DECIDED, valid_box
from core.partial_credit import hold_for_score
from core.math_grading import is_math
from core.review_position import hold_disputed_readings, hold_final_position
from core.spending import SpendingStop
from core.model_response import request_failure_reason

SCOPES={'risk':'复核选择、疑点、扣分和高风险题','issues':'只审核有疑点的题','all':'审核全部可复读题'}
STATUS={'agreed':'一致','resolved':'复判解决','conflict':'两模型分歧','uncertain':'仍有疑点','missing':'未取得复判'}
VERDICTS={'correct':'正确','partial':'半对','incorrect':'错误','needs_review':'待复核'}


def endpoint_identity(config):
    from core.model_registry import safe_urlsplit
    parts=safe_urlsplit(config.get('url',''))
    if parts is None:
        return (str(config.get('url','')).strip(),config.get('model','').strip())
    host=parts.hostname or ''
    if parts.port not in (None,443):host+=f':{parts.port}'
    return (host+parts.path.rstrip('/').removesuffix('/chat/completions'),
            config.get('model','').strip())


def validate_connection(config,role):
    if config.get('vendor_enabled') is False:
        raise ValueError(role+'所选服务当前处于停用状态，请在模型中心启用该服务或切换其他厂商。')
    from core.model_registry import is_loopback_host, safe_urlsplit
    url=safe_urlsplit(config.get('url',''))
    if url is None:
        raise ValueError(role+'的 API 地址格式无效，请填写合法的 HTTPS 接口地址。')
    loopback=is_loopback_host(url.hostname)
    allowed_schemes=('https','http') if loopback else ('https',)
    if url.scheme not in allowed_schemes or not url.hostname or url.username or url.password or url.query or url.fragment:
        raise ValueError(role+'的 API 地址应是 HTTPS 接口地址，例如 https://…/v1，不能包含密钥。')
    from core.api_pool import parse_keys
    allow_keyless=bool(loopback and config.get('allow_empty_key'))
    if not config.get('model') or (not allow_keyless and not parse_keys(config.get('key'))):
        raise ValueError(role+'需要填写模型 ID 和 API Key。')


def model_info(config):
    from core.model_registry import safe_urlsplit
    endpoint,model=endpoint_identity(config)
    parts=safe_urlsplit(config.get('url',''))
    return {'model':config.get('model',''), 'provider':config.get('provider',''),
            'endpoint':parts.hostname if parts else None,
            'connection_id':sha256(f'{endpoint}\n{model}'.encode()).hexdigest()}


def shared_reviewer(grader,reviewer):
    # Requests on both connections draw from the same task budget and cache.
    # Endpoint, provider and model identity stay separate for request caching.
    from core.model_registry import opencode_session_id
    session_id = opencode_session_id(grader)
    if not session_id:
        # The primary route can be an ordinary gateway while the review route
        # uses OpenCode Go. Keep the generated ID on the task's shared config.
        session_id = opencode_session_id({**grader, 'url': reviewer.get('url', '')})
    if session_id:
        grader['_opencode_session'] = session_id
    return {**{k:v for k,v in grader.items() if k.startswith('_privacy_')},**reviewer,'max_calls':grader.get('max_calls',20),
            'token_stop':grader.get('token_stop',100000),
            '_meter':grader.setdefault('_meter',{'calls':0,'tokens':0}),
            '_cache':grader.setdefault('_cache',{}),'_cache_write':grader.get('_cache_write'),
            '_opencode_session':grader.get('_opencode_session'),
            '_legacy_cache_namespace':grader.get('_legacy_cache_namespace'),
            '_grading_mode':grader.get('_grading_mode'),'_request_lock':grader.get('_request_lock'),
            '_progress':grader.get('_progress',lambda _:None),'rewrite_second_look':False,
            '_parallel_choice_pages':grader.get('_parallel_choice_pages',False),
            '_parallel_grade_groups':grader.get('_parallel_grade_groups',False),
            **{k:grader[k] for k in ('_inflight','_request_slots','_api_pools','_relay_cooldowns','_pool_progress','_pool_key_count','_cache_namespace','grading_max_workers','parallel_limit','_cancel_event') if k in grader}}


def read_status(r):
    if not r:return '无记录'
    if r.get('model_request_failed'):return '请求失败'
    if r.get('uncertain'):return '无法识别'
    if r.get('is_blank'):return '未作答'
    return {'correct':'正确','partial':'半对','incorrect':'错误','needs_review':'待核对'}.get(r.get('verdict'),'无法识别')


def both_wrong(first,second,q):
    if not all(read_status(r)=='错误' for r in (first,second)):return None
    if any(r.get(k) for r in (first,second) for k in ('teacher_verdict','other_choice_box',
           'source_location_conflict','final_source_conflict','rejected_read','crop_suspect')):return None
    if any(r.get('revision_state') in ('ambiguous','cancelled') for r in (first,second)):return None
    if final_locations_disagree(first,second):return None
    from core.choices import has_choice_rubric
    from core.spelling import spelling_spec
    texts=[str(r.get('transcription') or '').strip() for r in (first,second)]
    norm=lambda t:''.join(t.split()).casefold()
    if any(not t or '?' in t or '？' in t for t in texts):return None
    if any(norm(t)==norm(str(q.get('answer') or '')) for t in texts):return None
    if has_choice_rubric(q) and any(re.fullmatch('[a-zA-Z]{2,}',t) for t in texts):return None
    spec=spelling_spec(q)
    if spec and spec[0]:
        if any(norm(t)==norm(a) for a in spec[0] for t in texts):return None
        if all(len(a.split())==1 for a in spec[0]) and any(len(t.split())>1 and any(a.startswith(t.split()[0]) for a in spec[0]) for t in texts):return None
    result=deepcopy(second)
    if texts[0].startswith(texts[1]+' '):result=deepcopy(first)
    for k in ('mark_box','ink_bbox','answer_bbox','final_answer_bbox'):
        if not valid_box(result.get(k)) and valid_box(first.get(k)):result[k]=first[k][:]
    result.update(score_ratio=0,score_basis='both_wrong',reason='初判和复判均明确判错，按错题计分。')
    return result


def compact(row, *, default_model=None):
    if not row:return None
    keys=('read_model','choice_in_place_candidate','id','page','label','transcription','verdict','reason','is_blank','uncertain','geometry_review','position_pending','mark_box','note',
          'read_box','review_read_box','ink_bbox','answer_bbox','final_answer_bbox','source_answer_bbox','source_location_conflict',
          'final_source_conflict','inserted_text','single_choice',
          'rejected_read','crop_suspect','crop_ink_checked','model_request_failed','revision_state','other_choice_box','local_choice_confirmed',
          'spelling_checked','card_spelling_evidence','score_ratio','partial_score_hold','revision','literal_chars','possible_reading','fallback_model')
    out=dict({k:deepcopy(row[k]) for k in keys if k in row},read_status=read_status(row))
    if row.get('verdict')=='partial':
        from core.engine import has_grammar_evidence
        if has_grammar_evidence(row,row):
            out.update(meaning_correct=True,grammar_error=row['grammar_error'].strip())
    if default_model and not out.get('read_model'):
        out['read_model']=default_model
    return out


def locked_choice_conflicts(run,questions):
    """Keep saved and explicit contradictory visual evidence sticky across retries."""
    from core.choices import choice_letters,has_choice_rubric,single_letter
    byid={q['id']:q for q in questions if has_choice_rubric(q)}
    conflicts=set()
    for key,item in run.get('dual_review',{}).get('items',{}).items():
        if key not in byid:continue
        first=item.get('first') or {};second=item.get('second') or {}
        revisions={first.get('revision_state'),second.get('revision_state')}
        a,b=(single_letter(r.get('transcription')) for r in (first,second))
        if (('in_place' in revisions and not (first.get('choice_in_place_candidate') and
                 second.get('revision_state')!='in_place')) or {'cancelled','replaced'}<=revisions
            or (a and b and a!=b and not {a,b}<=set(choice_letters(byid[key])))):
            conflicts.add(key)
    return conflicts


def pending_plan(run,questions,reviewer,scope):
    rows=run['results']
    originals=run.get('original_results',())
    byid={r['id']:r for r in originals}
    old=run.get('dual_review',{})
    # Preserve teacher exclusions and the current scope, but choose the new
    # crop using first-pass evidence rather than a previous auditor's wording.
    plan=review_plan(rows,questions,prior=originals,scope=scope,independent=True,guarded=bool(run.get('grading_mode')))
    if old or any(r.get('auto_review') for r in rows):
        initial_plan=review_plan([byid.get(r['id'],r) for r in rows],questions,
                                 scope='all',independent=True)
        plan={k:initial_plan.get(k,v) for k,v in plan.items()}
    if old.get('reviewer')==model_info(reviewer):
        done={k for k,v in old.get('items',{}).items()
              if v.get('state') in ('resolved','agreed','conflict','uncertain') and not v.get('legacy_layout')
              and v.get('first') and v.get('second') and not v['second'].get('model_request_failed')}
        for row in rows:
            key=row['id'];item=old.get('items',{}).get(key,{})
            if key in plan and row.get('model_request_failed') and 'recovery' not in item:
                done.discard(key)
        plan={k:mode for k,mode in plan.items() if k not in done}
    return {k:v for k,v in plan.items() if k not in locked_choice_conflicts(run,questions)}


def _legible(row):
    return bool(row and not row.get('uncertain') and
                (row.get('is_blank') or (row.get('transcription') or '').strip()))


def _ready(row):
    if not row or row.get('verdict') not in DECIDED or review_issue(row) or not valid_box(row.get('mark_box')) or not _legible(row):
        return False
    return (row['verdict']=='incorrect' and row.get('is_blank')) or _certain(row)


def _open_response(q):
    from core.choices import has_choice_rubric
    from core.spelling import spelling_spec
    return (not is_math(q) and not has_choice_rubric(q) and spelling_spec(q) is None
            and bool(re.search(r'开放|问答|简答|翻译|造句|作文|open.ended|translation',q.get('type',''),re.I)))


def _text(row,q):
    value=_normalized_text(row,q)
    return re.sub(r'^[\W_]+|[\W_]+$','',value).strip() if _open_response(q) else value


def _uncontested(row,*,allow_crop=False):
    return bool(row and not any(row.get(k) for k in (
        'is_blank','other_choice_box','source_location_conflict','final_source_conflict','model_request_failed'))
        and (allow_crop or not row.get('crop_suspect'))
        and row.get('revision_state') not in ('ambiguous','cancelled') and not _multiple_answers(row))


def _reported_location(row):
    from core.revisions import to_page
    for field in ('final_answer_bbox','answer_bbox','ink_bbox'):
        if valid_box(row.get(field)):return row[field]
    read=row.get('review_read_box') or row.get('read_box')
    return to_page(row.get('source_answer_bbox'),read) if valid_box(read) else None


def _same_retained_region(left,right):
    from core.ownership import fraction
    a,b=(_reported_location(row) for row in (left,right))
    if not valid_box(a) or not valid_box(b):return False
    row_tolerance=max(.014,min(.020,max(a[3]-a[1],b[3]-b[1])/2))
    return (max(fraction(a,b),fraction(b,a))>=.55
            and abs((a[1]+a[3]-b[1]-b[3])/2)<=row_tolerance)


def review_locations_disagree(first,new,q):
    """Compare reported handwriting, never the fallback print position."""
    from core.ownership import fraction
    if not first or not new:return False
    if final_locations_disagree(first,new):return True
    left,right=_reported_location(first),_reported_location(new)
    if not left or not right or _same_retained_region(first,new):return False
    # A local OCR retry can tighten the box around the same single glyph.
    return not (first.get('single_choice') and new.get('local_choice_confirmed')
                and first.get('revision_state') is None and new.get('revision_state') is None
                and _text(first,q)==_text(new,q) and fraction(left,right)>0
                and not final_locations_disagree({'final_answer_bbox':left},{'final_answer_bbox':right}))


def _wrong_at_one_location(*rows):
    return (all(_uncontested(r) and _legible(r) and r.get('verdict')=='incorrect'
                and r.get('revision_state') in (None,'replaced') and not r.get('final_source_conflict') for r in rows)
            and any(_ready(r) for r in rows)
            and all(_same_retained_region(a,b) for a,b in combinations(rows,2)))


def _open_wrong(q,*rows):
    return _open_response(q) and _wrong_at_one_location(*rows)


def _wrong_with_position(*rows):
    latest=deepcopy(rows[-1])
    if _ready(latest):return latest
    anchor=next(r for r in reversed(rows) if _ready(r))
    for field in ('mark_box','answer_bbox','final_answer_bbox','ink_bbox','position_pending','geometry_review','mapping_note'):
        if field in anchor:latest[field]=deepcopy(anchor[field])
        else:latest.pop(field,None)
    return latest


def _low_wrong_pair(first,second,keys):
    from core.spelling import spelling_similarity
    if (not keys or not _wrong_at_one_location(first,second) or final_locations_disagree(first,second)
            or not any(r.get('revision_state')=='replaced' and valid_box(r.get('final_answer_bbox')) for r in (first,second))):
        return False
    for row in (first,second):
        raw=row['transcription'].strip()
        if not re.fullmatch(r'[A-Za-z]+',raw) or spelling_similarity(raw,keys)>=.50:
            return False
    return True


def _wider_correct(first,second,third,q):
    from core.spelling import spelling_spec
    if (not spelling_spec(q) or not all(_uncontested(r,allow_crop=r is first) for r in (first,second,third))
            or not all(_ready(r) and r['verdict']=='correct' for r in (second,third))
            or not _same_retained_region(second,third)):
        return False
    old=_text(first,q);correct=_text(second,q)
    if not re.fullmatch('[A-Za-z]+',correct) or not old or _text(third,q)!=correct:
        return False
    before=first.get('read_box')
    if not valid_box(before):return False
    for row in (second,third):
        after=row.get('review_read_box') or row.get('read_box')
        if (not valid_box(after) or after[0]>before[0]+.002 or after[2]<before[2]-.002
                or (after[0]>=before[0]-.003 and after[2]<=before[2]+.003)):
            return False
    if old.isalpha() and len(old)>=2 and old!=correct and correct.startswith(old):
        return first.get('revision_state')!='in_place'
    # Residuals are only safe to ignore when the independent readers located
    # the same kept word and at least one stage actually saw a prior rewrite.
    if not any(valid_box(r.get('final_answer_bbox')) for r in (second,third)):
        return False
    if not any(r.get('revision_state') in ('replaced','in_place') for r in (first,second,third)):
        return False
    return bool(re.fullmatch(r'[A-Za-z?]{1,2} *'+re.escape(correct),old))


def _same_spelling_over_line(first,second,third,q):
    from core.spelling import spelling_spec
    spec=spelling_spec(q)
    if (not spec or not spec[0] or not all(_uncontested(r) for r in (first,second,third))
            or not _ready(second) or second['verdict']!='correct' or second.get('revision_state')
            or not any(r.get('revision_state')=='in_place' for r in (first,third))
            or any(r.get('revision_state') not in ('in_place',None) for r in (first,third))):
        return False
    agreed=_text(second,q)
    return (bool(re.fullmatch('[A-Za-z]+',agreed))
            and all(_text(row,q)==agreed for row in (first,third))
            and all(not final_locations_disagree(a,b) for a,b in combinations((first,second,third),2))
            and all(_same_retained_region(second,r) or not _reported_location(r)
                    for r in (first,third)))


def _spelling_pair(first,new,q,review_model,initial_model=None):
    from core.spelling import adjacent_printed_word_issue, clear_spelling_read, spelling_similarity, spelling_spec, _clean
    spec=spelling_spec(q)
    if not spec or not spec[0] or not new or final_locations_disagree(first,new):
        return None
    if any(adjacent_printed_word_issue(q, _clean(row.get('transcription') or ''), spec[0], spec[1])
           for row in (first, new)):
        return None
    from core.evidence17 import both_exclude
    if both_exclude(first,new,q):
        return dict(new,verdict='incorrect',uncertain=False,reason='两次独立逐字读数均可排除所有参考拼写')
    if _low_wrong_pair(first,new,spec[0]):
        return _wrong_with_position(first,new)
    if not clear_spelling_read(first):
        return None
    a_raw=first.get('transcription') or ''
    b_raw=new.get('transcription') or ''
    if not all(re.search('[A-Za-z]',text) for text in (a_raw,b_raw)):
        return None
    a=spelling_similarity(a_raw,spec[0]);b=spelling_similarity(b_raw,spec[0])
    def literal(row):
        chars=row.get('literal_chars')
        return _clean(''.join(chars)) if isinstance(chars,list) and all(isinstance(c,str) for c in chars) else ''
    keys=spec[0] if spec[1] else [ref.casefold() for ref in spec[0]]
    a_text,b_text=_text(first,q),_text(new,q)
    reason=first.get('reason') or ''
    split_only=first.get('verdict')=='needs_review' and reason.startswith('读到的笔迹片段多于本题要求')
    clean_second=clear_spelling_read(new)
    verified_rewrite=(new.get('revision_state')=='replaced' and valid_box(new.get('final_answer_bbox'))
                      and not any(new.get(k) for k in ('other_choice_box','crop_suspect','source_location_conflict','model_request_failed'))
                      and b_text==_text({'transcription':literal(new)},q) and b_text==a_text.rsplit(' ',1)[-1])
    if (split_only and not first.get('uncertain') and a<1 and b<1 and new.get('verdict')=='incorrect'
            and _ready(new) and ((clean_second and a_text.count(' ')==1 and a_text.replace(' ','')==b_text)
                                 or verified_rewrite)):
        return new
    if not clean_second:return None
    strong=re.compile(r'plus|max|terra',re.I)
    stronger=strong.search(review_model or '') and not strong.search(initial_model or '')
    if stronger and _ready(new) and first.get('verdict') in ('incorrect','needs_review'):
        joined=b_text.replace(' ','')
        if (new['verdict']=='partial' and .60<=a<1 and b==1 and b_text.count(' ')==1
                and joined in keys and a_text.count(' ')<=1
                and (split_only or ' ' not in a_text)
                and spelling_similarity(a_raw,[joined])>=1-1/len(joined)):
            return new
        if (new['verdict']=='correct' and reason.startswith('整词读成「') and '逐字母读成' in reason
                and not first.get('uncertain') and b_text in keys and literal(new)==_clean(b_raw)
                and a>=1-1/len(b_text) and _text({'transcription':literal(first)},q) in keys):
            return new
    if any(len(text.split())>max(len(ref.split()) for ref in spec[0]) for text in (a_raw,b_raw)):
        return None
    if (_ready(first) and _ready(new) and first['verdict']==new['verdict']=='incorrect'
            and a<1 and b<1):
        return new
    if (_ready(first) and first['verdict']=='incorrect' and a<.45 and b<.50
            and new.get('verdict') not in ('correct','partial')):
        return first
    if (stronger and first.get('verdict') in ('incorrect','needs_review') and .60<=a<1
            and _ready(new) and new['verdict']=='correct' and b==1 and b_text in keys):
        return new
    return None


def _boundary_spelling_pair(first,second,q,initial_model,review_model):
    """Return None outside the single-word comma/period case; never infer a letter."""
    from core.spelling import clear_spelling_read, spelling_spec, spelling_verdict
    a,b=((row.get('transcription') or '').strip() for row in (first,second))
    if (a.casefold()==b.casefold() or a.strip('.,').casefold()!=b.strip('.,').casefold()
            or not all(re.fullmatch(r'[.,]?[A-Za-z]+[.,]?',s) for s in (a,b))):
        return None
    spec=spelling_spec(q)
    if not spec or len(spec[0])!=1 or not re.fullmatch('[A-Za-z]+',spec[0][0]):
        return None
    instruction=' '.join(q.get(field) or '' for field in ('type','prompt','rubric'))
    if re.search(r'拼音|音标|标点|句号|逗号|句点|\b(?:punctuation|comma|period|full stop)\b',instruction,re.I):
        return False
    from core.model_registry import canonical_model_key
    models=set()
    for row,model in ((first,initial_model),(second,review_model)):
        models.add(canonical_model_key(row.get('fallback_model') or row.get('read_model') or model))
        if (row.get('id')!=q.get('id') or row.get('verdict')!='correct' or row.get('spelling_checked') is not True
                or row.get('score_ratio',1)!=1
                or row.get('uncertain') is not False or row.get('is_blank') is not False
                or not clear_spelling_read(row) or not _ready(row)
                or any(row.get(k) for k in ('teacher_verdict','teacher_transcription','manual_mark',
                                             'rejected_read','ink_review_reason','possible_reading'))
                or spelling_verdict(q,row,spec,isolated=True)['verdict']!='correct'):
            return False
    return len(models)==2 and all(models) and _same_retained_region(first,second)


def _merge(first,new,q,*,recovery=None,review_model=None,initial_model=None,precise=False):
    row,state=_merge_answers(first,new,q,recovery=recovery,review_model=review_model,
                             initial_model=initial_model,precise=precise)
    # 分数冲突、插入补写和精确模式都可能提前返回，落点分歧须独立保留。
    if state!='missing':hold_disputed_readings(row,first,new,recovery)
    return row,state


def _merge_answers(first,new,q,*,recovery,review_model,initial_model,precise):
    r=deepcopy(first)
    if not new:return r,'missing'
    if new.get('model_request_failed'):return r,'missing'
    if pending:=hold_for_score(q,r,new,recovery):return pending,'uncertain'
    def hold(reason,state='uncertain'):
        r.update(verdict='needs_review',reviewed=False,reason=reason)
        r.pop('auto_approved',None)
        if first.get('verdict')=='partial':
            from core.engine import grammar_half_rule
            if grammar_half_rule(q):r.pop('score_ratio',None)
        return r,state
    for vote in (first,new,recovery):
        if _unsupported_grammar_half(q,vote):
            return hold('语法半对缺少内容达标依据或本次原答错误片段，请核对。')
    if first.get('comparison_hold') or new.get('comparison_hold'):
        r.update(comparison_hold=True,uncertain=True)
        return hold('比较符号笔迹或位置证据不足，请教师核对原卷')
    revisions={row.get('revision_state') for row in (first,new)}
    if 'cancelled' in revisions and revisions!={'cancelled'}:
        return hold('两遍对原答是否已全部作废判断不一致，请检查附近补写','conflict')
    if 'inserted' in revisions:
        if (_text(first,q)!=_text(new,q) or first.get('verdict')!=new.get('verdict')):
            return hold('两遍对插入补写后的完整答案或得分判断不一致','conflict')
        if not all(_ready(row) and _uncontested(row) for row in (first,new)) or not _same_retained_region(first,new):
            return hold('插入补写的归属或位置尚未确认')
        return deepcopy(first if first.get('revision_state')=='inserted' else new),'agreed'
    if precise:
        if first.get('model_request_failed') and not recovery:return r,'missing'
        if not _legible(new) or new.get('verdict') not in DECIDED:
            return hold('复判未能确认有效作答和判分，请核对原卷')
        if (new.get('source_location_conflict') or new.get('final_source_conflict')
                or new.get('crop_suspect') or new.get('rejected_read')
                or first.get('final_source_conflict') or not location_evidence_confirmed(first,new)
                or 'ambiguous' in revisions
                or any(_multiple_answers(row) for row in (first,new))):
            return hold('两遍未能确认唯一的保留答案和位置，请核对原卷')
        if (not first.get('crop_suspect') and not first.get('source_location_conflict')
                and review_locations_disagree(first,new,q)):
            return hold('两遍定位到不同笔迹，请确认本题实际保留的作答')
        if first.get('verdict') in DECIDED and first['verdict']!=new['verdict']:
            return hold(f'初判{VERDICTS[first["verdict"]]}，复判{VERDICTS[new["verdict"]]}，请核对原卷与评分规则','conflict')
        # 复判单独报空白不能覆盖初读的问号，两段拼写也必须核对同一份转录。
        if first.get('card_spelling_evidence') or new.get('card_spelling_evidence'):
            if (first.get('card_spelling_evidence') != new.get('card_spelling_evidence')
                    or not _ready(first) or not _ready(new) or _text(first,q) != _text(new,q)):
                return hold('两遍未能一致确认本行留空或同一处单词拼写，请核对原卷')
        if new['verdict']=='correct' and not recovery:
            boundary=_boundary_spelling_pair(first,new,q,initial_model,review_model)
            if boundary is True:
                r['reason']='两遍逐字核对同一处单词均正确，仅首尾句点或逗号不同'
                return r,'agreed'
            if boundary is False:
                return hold('单词首尾标点读数不同，尚不能确认两遍拼写和位置，请核对原卷','conflict')
    # 两票都给错也不能据此把不同的数学读数当成相同答案。
    if is_math(q) and not first.get('model_request_failed') and _legible(first) and _legible(new):
        from core.choices import has_choice_rubric
        left,right=_text(first,q),_text(new,q)
        if left and right and left!=right and not has_choice_rubric(q):
            return hold('两遍数学作答读数不同，请核对原卷中的数字、符号和单位。','conflict')
    agreement=both_wrong(first,new,q)
    if agreement:return agreement,'resolved'
    if first.get('other_choice_box') or new.get('other_choice_box'):
        if (first.get('revision_state')==new.get('revision_state')=='replaced'
            and _ready(first) and _ready(new) and _text(first,q)==_text(new,q)
            and not final_locations_disagree(first,new)):
            return deepcopy(new),'agreed'
        r.update(verdict='needs_review',other_choice_box=first.get('other_choice_box') or new.get('other_choice_box'),
                 reason='检测到框内外两处作答，尚未取得一致的改写位置')
        return r,'uncertain'
    if first.get('choice_in_place_candidate') and first.get('revision_state')=='in_place':
        return (deepcopy(new),'resolved') if choice_in_place_agrees(first,new,q) else (r,'uncertain')
    from core.score_agreement import resolve
    if not recovery:
        decision=resolve(first,new,q)
        if decision:return decision,'resolved'
    if first.get('model_request_failed'):
        if not (_ready(new) and _ready(recovery)):return r,'missing'
        if any(row.get('crop_suspect') or row.get('other_choice_box') or row.get('model_request_failed')
               or _multiple_answers(row) for row in (new,recovery)):
            return r,'uncertain'
        if (new['verdict']!=recovery['verdict'] or _text(new,q)!=_text(recovery,q)
            or bool(new.get('is_blank'))!=bool(recovery.get('is_blank')) or final_locations_disagree(new,recovery)):
            r['reason']='初判请求失败，复判与独立补读结果不一致，请核对原卷'
            return r,'conflict'
        if not location_evidence_confirmed(new,recovery):return r,'uncertain'
        return deepcopy(new),'resolved'
    if (first.get('crop_suspect') and first.get('read_box')==new.get('read_box')
        and not new.get('crop_ink_checked')):
        return r,'uncertain'
    from core.spelling import spacing_agreement
    if (spacing_agreement(first,new,q) and not final_locations_disagree(first,new)
            and valid_box(first.get('mark_box'))):
        r.update(verdict='correct',score_ratio=1.0,spelling_checked=True,
                 reason='两次识别仅空格切分不同，字母与本题参考答案一致',spacing_confirmed=True)
        return r,'resolved'
    if _open_wrong(q,first,new):
        return _wrong_with_position(first,new),'resolved'
    old_text,new_text=_text(first,q),_text(new,q)
    if first.get('crop_suspect') and _ready(new) and new.get('spelling_checked') and new['verdict']=='correct':
        before,after=first.get('read_box'),new.get('read_box')
        # A wider, owned crop may recover an omitted whole word, as in the
        # oil-painting scan. Do not use this path for a competing reading.
        more_context=(valid_box(before) and valid_box(after) and
                      (after[0]<before[0]-.003 or after[2]>before[2]+.003))
        if more_context and old_text and old_text!=new_text and old_text in (' '.join(new_text.split()[:len(old_text.split())]),
                                                                             ' '.join(new_text.split()[-len(old_text.split()):])):
            return deepcopy(new),'resolved'
    winner=_spelling_pair(first,new,q,review_model,initial_model)
    if winner is not None:return deepcopy(winner),'resolved'
    both=_legible(first) and _legible(new)
    score_clash=first.get('verdict') in DECIDED and new.get('verdict') in DECIDED and first['verdict']!=new['verdict']
    text_clash=both and (bool(first.get('is_blank'))!=bool(new.get('is_blank')) or
                        (old_text and new_text and old_text!=new_text))
    if text_clash or score_clash:
        def value(item):
            return ('未作答' if item.get('is_blank') else item.get('transcription') or '未读出')
        r.update(verdict='needs_review',reviewed=False,
                 reason=f'双模型不一致：初判「{value(first)}」（{VERDICTS.get(first.get("verdict"),"待复核")}），'
                        f'复判「{value(new)}」（{VERDICTS.get(new.get("verdict"),"待复核")}）。请以原卷为准。')
        return r,'conflict'
    if final_locations_disagree(first,new):
        return r,'uncertain'
    if (_ready(first) and both and first.get('verdict')==new.get('verdict')
            and bool(first.get('is_blank'))==bool(new.get('is_blank'))
            and old_text==new_text):
        # Position is determined locally. Agreement on text and score must
        # not replace the first pass's usable position with a weaker one.
        return r,'agreed'
    if (_ready(new) and location_evidence_confirmed(first,new)
            and first.get('revision_state')!='in_place' and new.get('revision_state')!='in_place'):
        if _multiple_answers(first):
            return r,'uncertain'
        return deepcopy(new),'resolved'
    if _ready(first):
        r.update(verdict='needs_review',reviewed=False,
                 reason='审核模型未能独立确认初判，请核对原卷。审核提示：'+(new.get('reason') or new.get('note') or '笔迹或判分证据不足'))
    return r,'uncertain'


def pending_ties(run,questions,breaker):
    old=run.get('precision_review',{})
    completed={qid for qid,item in old.get('items',{}).items()
               if item.get('state')!='missing' and item.get('third') and not item['third'].get('model_request_failed')
               and not item.get('legacy_layout')} if old.get('model')==model_info(breaker) else set()
    byid={q['id']:q for q in questions}
    audits=run.get('dual_review',{}).get('items',{})
    held=locked_choice_conflicts(run,questions)
    return {r['id']:'arbiter' for r in run['results'] if r['id'] not in completed|held
            and not byid.get(r['id'],{}).get('omr_boxes')
            and not r.get('comparison_hold') and not r.get('partial_score_hold')
            and review_issue(r) and not any(r.get(k) for k in ('tf_status','revision_expert','glyph_expert','reviewed','teacher_verdict','manual_mark'))
            and valid_box(byid.get(r['id'],{}).get('write_box'))
            and audits.get(r['id'],{}).get('state') in ('conflict','uncertain')
            and not audits[r['id']].get('recovery')
            and (not r.get('other_choice_box') or any((audits[r['id']].get(role) or {}).get('revision_state')=='replaced'
                                                     for role in ('first','second')))}


def _unsupported_grammar_half(q,vote):
    if not vote or vote.get('verdict')!='partial' or vote.get('teacher_verdict'):
        return False
    from core.engine import grammar_half_rule,has_grammar_evidence,allows_partial
    return grammar_half_rule(q) and (not q.get('confirmed') or q.get('needs_context')
                                     or not allows_partial(q) or not has_grammar_evidence(vote,vote))


def reconcile_tie(current,first,second,third,q,*,arbiter_model=None,initial_model=None):
    """Confirm agreement with additional complete, attributable image evidence."""
    row,state=_reconcile_answers(current,first,second,third,q,arbiter_model=arbiter_model,initial_model=initial_model)
    # 仲裁可能用第三次读数替换整行。判分达成一致后仍需教师选择补写位置。
    if state=='resolved' and current.get('final_source_conflict'):
        hold_final_position(row)
    return row,state


def _reconcile_answers(current,first,second,third,q,*,arbiter_model,initial_model):
    if not third or third.get('model_request_failed'):return current,'missing'
    if pending:=hold_for_score(q,current,first,second,third):return pending,'uncertain'
    if _unsupported_grammar_half(q,third):return current,'uncertain'
    if third.get('source_location_conflict') or third.get('final_source_conflict'):
        return current,'uncertain'
    if any(row and row.get('revision_state')=='cancelled' for row in (first,second,third)):
        if not all(row and row.get('revision_state')=='cancelled' and row.get('is_blank')
                   and not row.get('uncertain') and not row.get('model_request_failed')
                   and not (row.get('transcription') or '').strip() for row in (first,second,third)):
            return current,'uncertain'
    if any(row and row.get('other_choice_box') for row in (current,first,second,third)):
        if third.get('revision_state')!='replaced' or not valid_box(third.get('final_answer_bbox')):
            return current,'uncertain'
        if not any(r and r.get('revision_state')=='replaced' and _text(r,q)==_text(third,q)
                   and valid_box(r.get('final_answer_bbox')) and not final_locations_disagree(r,third)
                   for r in (first,second)):return current,'uncertain'
    if _same_spelling_over_line(first,second,third,q):
        return deepcopy(second),'resolved'
    if _open_wrong(q,first,second,third):
        return _wrong_with_position(first,second,third),'resolved'
    # All three passes independently judged incorrect, and Pass 1 + Pass 3 both agreed blank/cancelled.
    if (first and second and third.get('verdict')=='incorrect' and third.get('is_blank')
            and first.get('verdict')=='incorrect' and first.get('is_blank')
            and second.get('verdict')=='incorrect'
            and not any(r.get('other_choice_box') or r.get('model_request_failed') for r in (first,second,third))):
        settled=deepcopy(third)
        for k in ('position_pending','geometry_review'):settled[k]=False
        if settled.get('revision_state')=='replaced':settled.pop('revision_state',None)
        if not valid_box(settled.get('mark_box')):
            anchor=next((r.get('mark_box') for r in (first,second,current) if valid_box(r.get('mark_box'))),None)
            if valid_box(anchor):settled['mark_box']=deepcopy(anchor)
        if valid_box(settled.get('mark_box')):
            settled['reason']=settled.get('reason') or '三轮均判错（初读与仲裁均确认未作答）'
            return settled,'resolved'
    if not _ready(third) or not _text(third,q) or third.get('crop_suspect'):
        return current,'uncertain'
    # If earlier readers located any ink, the reader supporting this verdict
    # must also support its location. Do not use the other reader's box.
    located=any(_reported_location(r) for r in (first,second) if r)
    def supports_position(prior):
        return bool(prior and (not located or _reported_location(prior))
                    and not review_locations_disagree(prior,third,q))

    if _wider_correct(first,second,third,q):
        return deepcopy(third),'resolved'
    from core.spelling import spelling_spec
    spec=spelling_spec(q)
    if (spec and _low_wrong_pair(first,second,spec[0]) and _low_wrong_pair(second,third,spec[0])):
        return deepcopy(third),'resolved'
    if (supports_position(first) and third['verdict'] in ('correct','partial')
            and _spelling_pair(first,third,q,third.get('fallback_model') or arbiter_model,initial_model) is third):
        return {**third,'reason':third.get('reason','')+'（精确复核确认字符）'},'resolved'
    if (first and first.get('verdict') in ('incorrect','needs_review') and supports_position(second)
            and _spelling_pair(second,third,q,None) is third):
        from core.spelling import clear_spelling_read
        if clear_spelling_read(first) and not final_locations_disagree(second,third):
            return {**third,'reason':third.get('reason','')+'（复判与精确仲裁均判错）'},'resolved'
    for prior in (first,second):
        if not prior or not _legible(prior) or prior.get('crop_suspect') or prior.get('model_request_failed'):continue
        if _unsupported_grammar_half(q,prior):continue
        if first and first.get('crop_suspect') and first.get('read_box')==third.get('read_box'):continue
        if (prior.get('verdict')!=third['verdict'] or _text(prior,q)!=_text(third,q)
                or not supports_position(prior) or not location_evidence_confirmed(prior,third)):continue
        # Two readings from the same family may corroborate a credit award;
        # an automatic deduction also needs the independent first reader.
        if third['verdict']=='incorrect' and prior is not first:
            first_wrong=(first and not any(first.get(k) for k in ('other_choice_box','model_request_failed'))
                         and first.get('verdict')=='incorrect'
                         and (first.get('is_blank') or (
                              _legible(first) and not final_locations_disagree(first,third)
                              and (_same_retained_region(first,third) or not _reported_location(first)))))
            if not first_wrong:
                return {**current,'verdict':'needs_review','reviewed':False,
                        'reason':'复核与精确仲裁均判错，因与初读不同请教师终审。'},'uncertain'
            return {**third,'reason':third['reason']+'（三轮均判错，复核与仲裁读法一致）'},'resolved'
        return {**third,'reason':third['reason']+'（精确复核取得一致读法）'},'resolved'
    return current,'uncertain'


def precision_verify(grader,breaker,run,questions,templates,submission,paper,record,progress,*,
                     prepared,paper_frames,evidence_cache):
    from core.model_registry import canonical_model_key
    from core.pipeline import grade_template,review_read_floor
    plan=pending_ties(run,questions,breaker)
    items=run.get('dual_review',{}).get('items',{})
    breaker_key=canonical_model_key(breaker.get('model',''))
    def reader(key,role,default):
        read=items[key].get(role) or {}
        return canonical_model_key(read.get('fallback_model') or read.get('read_model') or default)
    reviewer=(run.get('dual_review',{}).get('reviewer') or {}).get('model')
    readers={key:{reader(key,'first',grader.get('model')),reader(key,'second',reviewer)} for key in plan}
    plan={key:mode for key,mode in plan.items() if breaker_key and breaker_key not in readers[key]}
    if not plan:return run
    old=run.get('precision_review',{})
    info=model_info(breaker)
    details=deepcopy(old.get('items',{})) if old.get('model')==info else {}
    progress(f'{breaker["model"]} 正在查看 {len(plan)} 道仍有分歧的题')
    tie_error=None
    try:
        checked=grade_template(shared_reviewer(grader,breaker),questions,templates,submission,paper,
            lambda rec:record({**rec,'model_role':'review','stage':'精确复核'}),progress,
            only_ids=set(plan),review_modes=plan,prepared=prepared,paper_frames=paper_frames,evidence_cache=evidence_cache,review_floor=review_read_floor(run))
    except (ValueError,OSError,SpendingStop) as exc:
        tie_error=request_failure_reason('仲裁',exc)
        checked={'results':[]}
    byid={q['id']:q for q in questions}; third={r['id']:r for r in checked['results']}
    if not tie_error:
        tie_error=next((r['reason'] for r in third.values() if r.get('model_request_failed') and r.get('reason')),None)
    audits=run['dual_review']['items']; rows=[]; fixed=0
    for current in run['results']:
        key=current['id']
        if key in plan:
            item=audits[key]
            answer=third.get(key) or {}
            actual=canonical_model_key(answer.get('fallback_model') or answer.get('read_model') or breaker_key)
            if actual in readers[key] and not answer.get('model_request_failed'):
                current={**current,'verdict':'needs_review','reviewed':False,
                         'reason':'实际仲裁模型与初判或复判相同，请教师核对'}
                state='uncertain'
            else:
                current,state=reconcile_tie(current,item['first'],item['second'],third.get(key),byid[key],
                                            arbiter_model=breaker.get('model'),initial_model=item['first'].get('read_model') or grader.get('model'))
            if state=='missing':
                reason=answer.get('reason') or tie_error or '请核对调用记录'
                if '仲裁' not in reason:reason='仲裁未完成。'+reason
                current={**current,'verdict':'needs_review','reviewed':False,'is_blank':False,'reason':reason}
                current.pop('score_ratio',None)
                current.pop('auto_approved',None)
            details[key]={'state':state,'third':compact(third.get(key),default_model=breaker.get('model'))}
            fixed+=state=='resolved'
        rows.append(current)
    counts=dict(run['auto_review_summary']);counts['attempted']+=len(plan);counts['resolved']+=fixed
    counts['remaining']=sum(bool(review_issue(r)) for r in rows)
    counts['unavailable']=sum(v['state']=='missing' for v in details.values())+counts.get('unavailable',0)
    if tie_error and 'error' not in counts:
        counts['error']=tie_error
    prec_meta={'model':info,'items':details}
    if tie_error:
        prec_meta['error']=tie_error
    return dict(run,results=rows,precision_review=prec_meta,auto_review_summary=counts)


def _multiple_answers(row):
    return bool(re.search(r'多个未划|两个未划|两个仍保留|两处作答|two uncrossed|multiple answers',row.get('note') or '',re.I))


def verify(grader,reviewer,initial,questions,templates,submission,paper,record,progress,*,
           prepared=None,paper_frames=None,scope='issues',evidence_cache=None):
    from core.pipeline import grade_template,review_read_floor
    plan=pending_plan(initial,questions,reviewer,scope)
    # Keep older evidence when resuming or expanding a check with the same model.
    prior=initial.get('dual_review',{})
    details=deepcopy(prior.get('items',{})) if prior.get('reviewer')==model_info(reviewer) else {}
    replies={};error=None;logs=[]
    audit=shared_reviewer(grader,reviewer)
    def second_log(rec):
        item={**rec,'model_role':'review'}
        logs.append(item);record(item)
    if plan:
        progress(f'审核模型 {reviewer["model"]}：独立重读并复判 {len(plan)} 题')
        try:
            result=grade_template(audit,questions,templates,submission,paper,second_log,progress,
                                  only_ids=set(plan),review_modes=plan,prepared=prepared,paper_frames=paper_frames,
                                  rewrite_ids={qid for qid,mode in plan.items() if mode=='rewrite'},
                                  evidence_cache=evidence_cache,review_floor=review_read_floor(initial))
            replies={r['id']:r for r in result['results']}
        except (ValueError,OSError,SpendingStop) as exc:error=request_failure_reason('复判',exc)
    byid={q['id']:q for q in questions};rows=[];resolved=0
    original={r['id']:r for r in initial.get('original_results',())}
    failed_ids={r['id'] for r in initial['results'] if r.get('model_request_failed')
                or original.get(r['id'],{}).get('model_request_failed')}
    from core.score_agreement import fallback
    is_precise=(grader.get('_grading_mode')=='precise' or initial.get('grading_mode')=='precise')
    recovery_plan={key:plan[key] for key,new in replies.items()
                   if key in failed_ids and (is_precise or not fallback(original.get(key,{}),new,byid[key])) and _ready(new) and not any(new.get(k) for k in ('other_choice_box','crop_suspect','revision_state'))
                   and _text(new,byid[key])}
    recovery={}
    if recovery_plan:
        progress(f'首轮请求未完成，独立补读 {len(recovery_plan)} 题')
        try:
            recovered=grade_template({**shared_reviewer(grader,grader),'_recover_initial_read':True},
                                     questions,templates,submission,paper,second_log,progress,
                                     only_ids=set(recovery_plan),review_modes=recovery_plan,
                                     rewrite_ids={k for k,v in recovery_plan.items() if v=='rewrite'},
                                     prepared=prepared,paper_frames=paper_frames,evidence_cache=evidence_cache,
                                     review_floor=review_read_floor(initial))
            recovery={r['id']:r for r in recovered['results']}
        except (ValueError,OSError,SpendingStop) as exc:error=request_failure_reason('补读',exc)
    for first in initial['results']:
        qid=first['id']
        if qid not in plan:
            rows.append(deepcopy(first));continue
        base=original.get(qid,first) if qid in prior.get('items',{}) or first.get('auto_review') else first
        second=replies.get(qid)
        read_model=(second or {}).get('fallback_model') or (second or {}).get('read_model') or reviewer.get('model')
        merged,state=_merge(base,second,byid[qid],recovery=recovery.get(qid),precise=is_precise,
                            review_model=read_model,initial_model=base.get('read_model') or grader.get('model'))
        if merged.get('spacing_confirmed') or merged.get('score_basis'):
            from core.layout import place_mark
            place_mark(merged,byid[qid],paper)
        if state=='missing':
            merged=deepcopy(first)
            failed_read=next((r for r in (second,recovery.get(qid)) if r and r.get('model_request_failed')),None)
            if (failed_read or (error and (is_precise or grader.get('_grading_mode')))) and not first.get('teacher_verdict'):
                reason=(failed_read or {}).get('reason') or error or '独立复判请求未完成，请核对调用记录'
                merged.update(verdict='needs_review',reviewed=False,is_blank=False,reason=reason)
                merged.pop('score_ratio',None)
            elif first.get('revision_state')=='inserted':
                merged.update(verdict='needs_review',reviewed=False,reason='插入补写未完成复读，请核对完整原答')
            elif first.get('other_choice_box'):
                merged.update(verdict='needs_review',reviewed=False,reason='框内外疑似有两处作答，复判未完成')
            elif first.get('revision_state')=='cancelled':
                merged.update(verdict='needs_review',reviewed=False,reason='划掉的答案尚未完成扩大范围复核，请确认是否另写了新答案')
            elif deduction_requires_review(first,byid[qid]) or (initial.get('grading_mode') and first['verdict']=='incorrect' and not first.get('is_blank') and not clear_deduction(first)):
                merged.update(verdict='needs_review',reviewed=False,reason='拟扣分的作答未完成复读，请核对原字迹后判分')
            elif is_precise and not first.get('teacher_verdict'):
                merged.update(verdict='needs_review',reviewed=False,reason='精确模式独立复判未完成，请教师复核或继续批改')
            if merged.get('verdict')=='needs_review':merged.pop('auto_approved',None)
        details[qid]={
            'state':state,
            'first':compact(base,default_model=base.get('read_model') or grader.get('model')),
            'second':compact(second,default_model=read_model),
        }
        if qid in recovery_plan:
            details[qid]['recovery']=compact(recovery.get(qid),default_model=grader.get('model'))
        rows.append(merged);resolved+=state=='resolved'
    summary=dict(attempted=len(plan),resolved=resolved,remaining=sum(bool(review_issue(r)) for r in rows),
                 compared=sum(v['second'] is not None for v in details.values()),
                 conflicts=sum(v['state']=='conflict' for v in details.values()),
                 unavailable=sum(v['state']=='missing' for v in details.values()))
    if not error and summary['unavailable']:
        error=next((r['reason'] for r in replies.values() if r.get('model_request_failed') and r.get('reason')),None)
    if error:summary['error']=error
    if plan:
        progress(f'双模型复判：收到 {len(replies)}/{len(plan)} 题，{summary["conflicts"]} 题存在分歧')
    info=initial.get('grading_connection') or model_info(grader)
    if initial.get('model') and not initial.get('grading_connection'):
        info={'model':initial['model'],'provider':initial.get('provider','')}
    usage=collect_usage(logs)['review']
    if prior.get('reviewer')==model_info(reviewer):
        usage={k:v+prior.get('review_usage',{}).get(k,0) for k,v in usage.items()}
    result=dict(initial,results=rows,auto_review_summary=summary,grading_connection=info,
                dual_review={'scope':scope,'reviewer':model_info(reviewer),'items':details,'error':error,'review_usage':usage},
                auto_review_model=reviewer['model'],auto_review_provider=reviewer.get('provider'))
    if breaker:=grader.get('_tie_breaker'):
        return precision_verify(grader,breaker,result,questions,templates,submission,paper,record,progress,
                                prepared=prepared,paper_frames=paper_frames,evidence_cache=evidence_cache)
    return result


def collect_usage(records):
    def total():
        return dict(requests=0,cached=0,tokens=0,unknown=0,seconds=0.)
    stats={'grading':total(),'review':total()}
    for record in records:
        group=stats['review' if record.get('model_role')=='review' else 'grading']
        if (attempt:=record.get('fallback_attempt')) is not None:
            group['requests']+=1
            tokens=(attempt.get('usage') or {}).get('total_tokens')
            if tokens is None:group['unknown']+=1
            else:group['tokens']+=tokens
            group['seconds']+=attempt.get('seconds') or 0
        if record.get('cached'):group['cached']+=1;continue
        group['requests']+=1
        used=(record.get('usage') or {}).get('total_tokens')
        if used is None:group['unknown']+=1
        else:group['tokens']+=used
        group['seconds']+=record.get('seconds') or 0
    return stats


def combination_label(run):
    first=run.get('grading_connection') or {'model':run.get('model',''), 'provider':run.get('provider','')}
    review=run.get('dual_review',{}).get('reviewer')
    def label(info):
        return f'{info.get("model","")} [{info.get("endpoint") or info.get("provider") or "未记录接口"}]'
    text=label(first)+(' → '+label(review) if review else ' → 原模型自动复读')
    arbiter=(run.get('precision_review') or {}).get('model')
    return text+(' → '+label(arbiter)+'（疑难项）' if arbiter else '')


def comparison_text(project,view='测试组合',only_issues=True):
    """Compare like-for-like sample sets and score only against explicit teacher decisions."""
    from collections import Counter
    subs=project['submissions'];rev=project['revision']
    formal={}
    for run in project['runs']:
        if run['revision']==rev and not run.get('comparison_only'):formal[run['submission']]=run
    gold={(i,r['id']):r for i,run in formal.items() for r in run['results']
          if r.get('teacher_verdict') and r.get('reviewed') and r.get('verdict') in DECIDED}
    groups={}
    for n,run in enumerate(project['runs']):
        if run['revision']!=rev:continue
        trial=run.get('comparison_only',False)
        if (view=='测试组合' and not trial) or (view=='正式批改' and trial):continue
        key=run.get('comparison_group') if trial else None
        if key is None:key=('formal',n)
        groups.setdefault(key,[]).append(run)

    def describe(r):
        if not r:return '未取得复判'
        transcription='未作答' if r.get('is_blank') else (r.get('transcription') or '未读出')
        return f'「{transcription}」→ {VERDICTS.get(r.get("verdict"),"待复核")}'

    def expense(u):
        if u is None:return '无独立统计'
        unknown=f'，{u["unknown"]} 次未返回用量' if u['unknown'] else ''
        return f'{u["requests"]} 请求 / {u["tokens"]} token / {u["seconds"]:.1f} 秒 / {u["cached"]} 缓存{unknown}'

    text=['先选同一批固定样卷，用相同审核范围比较。模型一致不代表答案正确；只有人工逐题判对/错的题才计入人工对照。',
          '调用耗时为接口等待秒数之和；缓存不算新请求。未报告的 token 不估算，费用以服务商账单为准。']
    if not groups:text.append('暂无该类结果。回第3步多选样卷，点「测试双模型组合」。')
    for runs in reversed(list(groups.values())):
        first=runs[0];spec=first.get('dual_review',{});name=combination_label(first)
        stats=Counter();totals={};shown=[];issues=0;refs=Counter()
        for run in runs:
            i=run['submission'];dual=run.get('dual_review',{});items=dual.get('items',{})
            seed={r['id']:r for r in run.get('original_results',run['results'])}
            current={r['id']:r for r in run['results']}
            for role,usage in [('初判',run.get('dual_first_usage')),('复判',dual.get('review_usage'))]:
                if usage is None:continue
                totals.setdefault(role,Counter()).update(usage)
            out=[]
            for qid,r in current.items():
                check=items.get(qid,{})
                a=check.get('first') or seed.get(qid,r);b=check.get('second')
                stats[check.get('state','skipped')]+=1
                if (truth:=gold.get((i,qid))) is not None:
                    result='needs_review' if review_issue(r) else r.get('verdict')
                    refs['组合数']+=1
                    refs['组合留审']+=result=='needs_review'
                    refs['组合同']+=result==truth['verdict']
                    for role,model in [('初判',a),('复判',b)]:
                        if model is not None:
                            refs[role+'数']+=1;refs[role+'同']+=model.get('verdict')==truth['verdict']
                issue=(check.get('state') in ('conflict','uncertain','missing') or review_issue(r)
                       or (truth is not None and any(m and m.get('verdict')!=truth['verdict'] for m in (a,b))))
                issues+=bool(issue)
                if only_issues and not issue:continue
                label=r.get('label',qid)
                line=f'  {label}｜初判 {describe(a)}'
                if dual:line+=f' ｜复判 {describe(b) if check else "未抽到"}'+(f' ｜{STATUS[check["state"]]}' if check else '')
                if truth is not None:line+=' ｜人工 '+describe(truth)
                out.append(line)
            if dual.get('error'):out.insert(0,'  复判未完成：'+dual['error'])
            if out:shown.extend([subs[i]['name'],*out])
        planned=first.get('comparison_samples') or [r['submission'] for r in runs]
        text.extend(['',f'{first.get("time","")}｜{name}｜{SCOPES.get(spec.get("scope"),"原有流程")}',
                     f'样卷完成 {len(runs)}/{len(planned)} 份、{sum(stats.values())} 题；实际复判 {sum(stats[k] for k in ("agreed","resolved","conflict","uncertain"))} 题',
                     f'一致 {stats["agreed"]}｜解决疑点 {stats["resolved"]}｜分歧 {stats["conflict"]}｜仍有疑点 {stats["uncertain"]}｜未完成 {stats["missing"]}｜未选中 {stats["skipped"]}',
                     '用量：初判 '+expense(totals.get('初判'))+'；复判 '+expense(totals.get('复判')),
                     '与人工判分相同：'+('初判 '+f'{refs["初判同"]}/{refs["初判数"]}；复判 {refs["复判同"]}/{refs["复判数"] or "无复判样本"}；'
                      f'组合处理后 {refs["组合同"]}/{refs["组合数"]}（其中 {refs["组合留审"]} 题仍待审）'
                      if refs and first.get('comparison_only') else '没有独立测试对照'),
                     '选择的样卷：'+'、'.join(subs[i]['name'] for i in planned)])
        if issues==0 and only_issues:text.append('没有待列出的异常题。取消「只列异常和分歧题」可看全部。')
        text.extend(shown)
    return text
