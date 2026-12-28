# Compare scoring evidence separately from the exact OCR transcription.
import re
from copy import deepcopy
from core.choices import choice_key,choice_letters,single_letter,has_choice_rubric
from core.marks import valid_box,DECIDED
from core.spelling import adjacent_printed_word_issue,spelling_spec,spelling_similarity

def safe(row):
    return bool(row and row.get('revision_state') not in ('ambiguous','cancelled')
        and not any(row.get(k) for k in ('other_choice_box','crop_suspect','source_location_conflict',
            'final_source_conflict','tf_status','teacher_verdict','manual_mark','is_blank'))
        and not re.search('多个未划|两个未划|两个仍保留|两处作答|two uncrossed|multiple answers',row.get('note') or '',re.I))

def fallback(first,new,q):
    if not (q.get('confirmed') and not q.get('needs_context') and first.get('model_request_failed')
            and safe(first) and safe(new) and new.get('verdict') in DECIDED
            and not any(new.get(k) for k in ('model_request_failed','uncertain','position_pending',
                'geometry_review','revision_state','rejected_read'))
            and valid_box(new.get('mark_box')) and any(valid_box(new.get(k)) for k in ('answer_bbox','ink_bbox'))
            and (new.get('transcription') or '').strip()):return False
    if has_choice_rubric(q):
        letter=single_letter(new['transcription'])
        return (letter in choice_letters(q) and choice_key(q) not in ('T','F')
                and new['verdict']==('correct' if letter==choice_key(q) else 'incorrect'))
    return True

def resolve(first,new,q):
    if not (q.get('confirmed') and not q.get('needs_context') and safe(first) and safe(new)):return
    if first.get('model_request_failed'):
        if fallback(first,new,q):return dict(deepcopy(new),score_basis='independent_review')
        return
    if new.get('model_request_failed') or any(r.get('verdict') in ('correct','partial') for r in (first,new)):return
    a,b=[(r.get('transcription') or '').strip() for r in (first,new)]
    if not a or first.get('rejected_read'):return
    def wrong(row,reason):
        if not valid_box(row.get('mark_box')) or row.get('position_pending') or row.get('geometry_review'):return
        return dict(deepcopy(row),verdict='incorrect',score_ratio=0,uncertain=False,
                    reason=reason,score_basis='excluded_reference')
    both=all(r.get('verdict')=='incorrect' and not r.get('uncertain') for r in (first,new))
    if has_choice_rubric(q):
        key=choice_key(q)
        if key in ('T','F') or not both or first.get('revision_state') or new.get('revision_state'):return
        x,y=single_letter(a),single_letter(b)
        if x and y and key not in (x,y) and y in choice_letters(q):
            return wrong(new,'两次单选读数均非参考选项，采用复判的有效选项')
        return
    spec=spelling_spec(q)
    if not spec or not spec[0]:
        if (both and a and b and re.search('英译中|中译英|翻译|开放|问答|translation',q.get('type',''),re.I)
            and not first.get('revision_state') and not new.get('revision_state')
            and not any(text in re.split('[或/；;]',q.get('answer','')) for text in (a,b))):
            return wrong(new,'两次均按评分要求判错，保留复判转录')
        return
    keys=spec[0]
    def compact(s):return ''.join(s.split()).casefold()
    refs={compact(k) for k in keys}
    def usable(row,text):
        if adjacent_printed_word_issue(q,text,keys,spec[1]):return False
        if not re.fullmatch('[a-zA-Z]+(?: +[a-zA-Z]+)*',text) or compact(text) in refs:return False
        chars=row.get('literal_chars')
        if chars and (not isinstance(chars,list) or not all(isinstance(c,str) for c in chars)
                      or compact(''.join(chars))!=compact(text)):return False
        return not any(k.startswith(compact(text)) or k.endswith(compact(text)) for k in refs)
    if not usable(first,a):return
    far=spelling_similarity(a,keys)<.45
    if not b:
        if (far and first.get('verdict')=='incorrect' and not first.get('uncertain')
            and first.get('revision_state') in (None,'replaced')
            and valid_box(first.get('final_answer_bbox') or first.get('answer_bbox'))
            and (not new.get('rejected_read') or compact(new['rejected_read'].get('text','')) not in refs)):
            return wrong(first,'初判明确为其他词，复判没有取得本题有效读数')
        return
    if new.get('rejected_read'):return
    if (both and a.casefold().startswith(b.casefold()+' ') and first.get('revision_state')=='replaced'
            and valid_box(first.get('final_answer_bbox')) and valid_box(new.get('final_answer_bbox'))):
        from core.ownership import fraction
        if fraction(new['final_answer_bbox'],first['final_answer_bbox'])>.35:
            return wrong(first,'复判仅读出开头，保留初判完整词组，两遍均判错')
    if not usable(new,b):return
    if compact(a)==compact(b) and not first.get('uncertain') and not new.get('uncertain'):
        return wrong(first if len(a)>len(b) else new,'忽略空格后两次读数一致，均不符合参考拼写')
    if max(len(a.split()),len(b.split()))>max(len(k.split()) for k in keys):return
    if (far and spelling_similarity(b,keys)<.50 and new.get('verdict')=='incorrect'
        and not new.get('uncertain') and new.get('revision_state')!='in_place'):
        return wrong(new,'两次均可排除参考拼写，采用复判读数')
    if both and not first.get('revision_state') and not new.get('revision_state'):
        return wrong(new,'两次均判为拼写错误，采用复判读数')
