"""Local diagnosis, archived evidence and mastery calculations."""
from collections import Counter, defaultdict
import re

from core.choices import choice_key, single_letter
from core.curriculum import TAG_CHOICES, canonical_word, normalize_atoms, normalize_tags


def _inflections(word):
    forms={word}
    if len(word)<2:
        return forms
    forms.update(word+ending for ending in ('s','es','ed','ing','er','est'))
    if word.endswith('e'):
        forms.update((word+'d',word+'r',word+'st',word[:-1]+'ing'))
    if word.endswith('y'):
        forms.update(word[:-1]+ending for ending in ('ies','ied','ier','iest'))
    if len(word)>2 and word[-1] not in 'aeiouwxy' and word[-2] in 'aeiou' and word[-3] not in 'aeiou':
        forms.update(word+word[-1]+ending for ending in ('ed','ing','er','est'))
    return forms


def _stems(word):
    bases={word,word[:-1]+'y'}
    for suffix in ('est','ing','ies','ied','ier','es','ed','er','s'):
        if word.endswith(suffix):
            base=word[:-len(suffix)]
            bases.update((base,base+'e',base+'y',base[:-1]))
    return {base for base in bases if len(base)>=2 and word in _inflections(base)}


def analyze_spelling_error(expected, actual):
    if not str(actual or '').strip():
        return '空白未写'
    expected, actual = canonical_word(expected), canonical_word(actual)
    if not expected or not actual:
        return '其他拼写错误'
    if expected==actual:
        return ''
    if _stems(expected) & _stems(actual):
        return '词形变化漏写/误写'
    if len(expected)==len(actual):
        changed=[i for i,(a,b) in enumerate(zip(expected,actual)) if a!=b]
        if len(changed)==2 and changed[1]==changed[0]+1:
            a,b=changed
            if expected[a:b+1]==actual[a:b+1][::-1]:
                return '相邻字母倒置'
        if changed and all(expected[i] in 'aeiou' and actual[i] in 'aeiou' for i in changed):
            return '元音混淆'
    shorter,longer=sorted((expected,actual),key=len)
    parts=iter(longer)
    if len(shorter)!=len(longer) and all(letter in parts for letter in shorter):
        return '漏写字母' if len(actual)<len(expected) else '多写字母'
    return '其他拼写错误'


def atom_evidence(question, row, spelling=False):
    tags=normalize_tags(question.get('curriculum_tags'))
    atoms=normalize_atoms(question.get('knowledge_atoms'))
    actual=row.get('transcription','')
    expected=row.get('expected','')
    key=choice_key(question)
    from core.marks import score
    credit=score(row)
    if not atoms and spelling and not key and (target:=canonical_word(expected)):
        atoms=[dict(atom_type='word_spelling',atom_key='word:'+re.sub("[-']", '_', target),
                    label=('拼写 '+target)[:16],target_word=target,distractor_traps={})]
    if not (tags or atoms):
        return []
    # A tagged question without a stable atom still contributes to its domain.
    out=[]
    for atom in atoms or [{}]:
        kind=atom.get('atom_type','')
        target=atom.get('target_word','')
        error=''
        if credit<1:
            if credit==.5:
                error=row.get('error_tag') or '部分得分'
            elif row.get('is_blank'):
                error='空白未写'
            elif key and (letter:=single_letter(actual)):
                error=atom.get('distractor_traps',{}).get(letter) or f'误选{letter}（正解{key}）'
            elif kind=='word_spelling' or spelling:
                error=(analyze_spelling_error(target or expected,actual) if actual.strip() else '作答未转录')
                error=error or '其他拼写错误'
            else:
                error=row.get('error_tag','')
        out.append({**{field:tags.get(field,'') for field in TAG_CHOICES},
                    'atom_type':kind,'atom_key':atom.get('atom_key',''),'atom_label':atom.get('label',''),
                    'target_word':target,'dictation_hint':atom.get('dictation_hint',''),
                    'expected':expected,'actual':actual,'is_correct':credit,'error_subtype':error})
    return out


def _assignment(row):
    return row['date'],row['assignment_id']


def _periods(rows):
    groups=defaultdict(list)
    for row in rows:
        groups[_assignment(row)].append(row)
    return sorted(groups.values(),key=lambda group:(group[0]['date'],min(r['recorded_at'] for r in group),
                                                      group[0]['assignment_id']))


def weighted_mastery(rows, field, decay=.75):
    groups=defaultdict(dict)
    for row in rows:
        if row.get(field):
            key=(row['assignment_id'],row['batch_id'],row['student_id'],row['question_id'])
            groups[row[field]][key]=row
    metrics={}
    for name,unique in groups.items():
        attempts=list(unique.values())
        periods=_periods(attempts)
        weighted=[(decay**age,group) for age,group in enumerate(reversed(periods))]
        rate=sum(w*sum(r['is_correct'] for r in g) for w,g in weighted)/sum(w*len(g) for w,g in weighted)
        core=(len(attempts)>=3 and rate<.7) or (len(periods)>=2 and
              all(any(r['is_correct']<1 for r in g) for g in periods[-2:]))
        errors=[r for r in attempts if r['is_correct']<1]
        status='核心薄弱项' if core else '已掌握' if rate>=.85 else '待观察'
        metrics[name]=dict(rate=rate,count=len(attempts),status=status,errors=len(errors),
                           students={r['student_id'] for r in errors})
    return metrics


def atom_mastery(rows):
    series=defaultdict(list)
    for row in rows:
        if row.get('atom_key'):
            series[row['student_id'],row['atom_key']].append(row)
    results=[]
    for (_,key),history in series.items():
        periods=_periods(history)
        wrong=[r for group in periods for r in group if r['is_correct']<1]
        if not wrong:
            continue
        streak=0
        for group in reversed(periods):
            if not all(r['is_correct']==1 for r in group):
                break
            streak+=1
        last=wrong[-1]
        results.append({**last,'error_count':len(wrong),'mastery_status':'mastered' if streak>=2 else 'weak',
                        'last_error_date':last['date'],'last_date':periods[-1][0]['date'],
                        'error_counts':Counter(r['error_subtype'] for r in wrong if r['error_subtype'])})
    return sorted(results,key=lambda r:(r['last_error_date'],r['recorded_at'],r['error_count']),reverse=True)


def weak_atoms(masteries, kinds=None, *, unresolved_only=True):
    grouped={}
    for row in masteries:
        if (unresolved_only and row['mastery_status']!='weak') or (kinds and row['atom_type'] not in kinds):
            continue
        key=row['atom_key']
        item=grouped.setdefault(key,{**row,'error_count':0,'students':set(),'error_counts':Counter()})
        item['error_count']+=row['error_count']
        item['students'].add(row['student_id'])
        item['error_counts'].update(row['error_counts'])
    return sorted(grouped.values(),key=lambda r:(-len(r['students']),-r['error_count'],r['atom_key']))
