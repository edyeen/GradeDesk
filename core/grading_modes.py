"""Daily grading profiles and evidence rules shared by the desktop entry points."""
from core.marks import valid_box

MODE_LABELS={'fast':'快速批改','precise':'精确批改'}
MODE_HELP={
    'fast':'初判 → 疑点复读。判断题独立选用强模型。',
    'precise':'初判 → 全面复读 → 疑难仲裁。耗时和费用较高。另勾选数学末行核读时，每面最多增加 1 次调用。',
}
FLASH_URL='https://dashscope.aliyuncs.com/compatible-mode/v1'
RELAY_URL='https://api.lingsuan.si/v1'
OFFICIAL='百炼官方'
RELAY='百炼 + 自定义中转站'


def with_official_fallback(reviewer,qwen_key,*,model='qwen3.7-plus'):
    from core.api_pool import parse_keys
    if not parse_keys(qwen_key):return reviewer
    limit=reviewer.get('timeout_seconds',75)
    backup=dict(provider='Qwen（百炼官方后备）',url=FLASH_URL,key=qwen_key,model=model,
                stream=False,timeout_seconds=min(55,limit),max_output_tokens='自动')
    return {**reviewer,'timeout_seconds':min(22,limit),'_review_fallback':backup}


# Choices are ordered by stage. Credentials and provider URLs never come from the UI labels.
QWEN_MODELS=('qwen3.8-flash','qwen3.7-flash','qwen3.7-plus','qwen3.8-max','qwen4-max')
DEFAULT_ROUTES={'fast':('qwen3.8-flash','qwen3.7-plus'),
                'precise':('qwen3.8-flash','qwen3.7-plus','qwen3.8-max')}

AUTO_ROUTE='自动按题型分流（推荐）'

CARD_ROUTES={'快速后终审 · '+m:m for m in QWEN_MODELS[2:]}
def route_choices(mode):
    return [AUTO_ROUTE,*(CARD_ROUTES if mode=='precise' else ()),*route_options(mode)]

def group_route(config,strict,q):
    """Return a stage-local model without copying the shared request runtime."""
    if not config.get('_adaptive_stage'):
        return config['model']
    from core.choices import has_choice_rubric
    stage=config['_adaptive_stage']
    if not strict and not has_choice_rubric(q):
        return 'qwen3.7-plus' if stage=='first' else 'qwen3.8-max'
    if stage=='review':
        return 'qwen3.7-plus'
    return config['model']

def route_options(mode):
    from itertools import permutations
    default=DEFAULT_ROUTES[mode]
    def label(route):
        return ' → '.join(m.removeprefix('qwen').replace('-',' ').title() for m in route)
    return {label(route):route for route in (default,*permutations(QWEN_MODELS,len(default)))}

def connections(base,qwen_key,relay_url,relay_key,mode,*,official=False,selection=None,external=False):
    from core.dual_review import validate_connection
    from core.spending import init_request_runtime

    if mode not in MODE_LABELS:
        raise ValueError('请先选择批改模式。')
    quick_timeout=min(45,base['timeout_seconds'])
    grader={**base,'url':FLASH_URL,'provider':'Qwen3.8 Flash（百炼）','model':'qwen3.8-flash',
            'key':qwen_key,'stream':False,'max_output_tokens':'自动','_grading_mode':mode,
            'timeout_seconds':quick_timeout,'_meter':{'calls':0,'tokens':0},'_parallel_grade_groups':True}
    if official:
        reviewer={'provider':'Qwen（百炼官方）','url':FLASH_URL,'key':qwen_key,
                  'model':'qwen3.7-plus','stream':False,'timeout_seconds':min(75,base['timeout_seconds'])}
    else:
        reviewer={'provider':'OpenAI GPT（可编辑模型ID）','url':relay_url,'key':relay_key,
                  'model':'gpt-6-luna','stream':False,'timeout_seconds':min(75,base['timeout_seconds'])}
    if official:
        judge=CARD_ROUTES.get(selection) if mode=='precise' else None
        if judge:selection=AUTO_ROUTE
        options=route_options(mode)
        if selection and selection!=AUTO_ROUTE and selection not in options:raise ValueError('请重新选择千问模型组合')
        route=options.get(selection,DEFAULT_ROUTES[mode])
        grader.update(model=route[0],provider='Qwen（百炼官方）')
        reviewer.update(model=route[1])
        if not selection or selection==AUTO_ROUTE:
            grader.update(_adaptive_stage='first',tf_primary_model='qwen3.8-max',
                          tf_secondary_model='qwen3.7-plus')
            reviewer.update(_adaptive_stage='review',model='qwen3.7-plus')
        if mode=='fast' and all('flash' in m for m in route):
            grader['tf_primary_model']='qwen3.8-max'
        if 'max' in route[0]:grader['timeout_seconds']=min(100,base['timeout_seconds'])
    if not external:
        validate_connection(grader,'千问百炼')
        validate_connection(reviewer,'百炼复核' if official else 'Luna / Terra')
    from core.api_pool import concurrency, parse_keys
    key_count=len({(profile['url'].rstrip('/'),key) for profile in (grader,reviewer) for key in parse_keys(profile['key'])})
    grader.update(_pool_key_count=key_count,grading_max_workers=concurrency(key_count,base.get('parallel_limit',0)))
    if mode=='precise':
        breaker={**reviewer,'model':route[2] if official else 'gpt-6.1-terra'}
        breaker.pop('_adaptive_stage',None)
        if official and grader.get('_adaptive_stage'):
            grader['_card_judge']=True
            breaker['model']=judge or 'qwen3.8-max'
        grader['_tie_breaker']=breaker if official else with_official_fallback(breaker,qwen_key,model='qwen3.8-max')
    if not official:reviewer=with_official_fallback(reviewer,qwen_key)
    scope='issues'
    if mode=='precise':
        scope='risk' if grader.get('_adaptive_stage') else 'all'
    return init_request_runtime(grader),reviewer,scope


def choice_profile(grader,reviewer,questions):
    from core.choices import has_choice_rubric
    if (grader.get('_grading_mode') and reviewer and reviewer.get('url')==FLASH_URL
        and grader.get('url')==FLASH_URL and questions and all(has_choice_rubric(q) for q in questions)):
        return {**grader,'_parallel_choice_pages':True}
    return grader


def ink_near_crop_edge(q,evidence,box,width,height):
    ink=evidence.get('ink_bbox')
    core=q.get('write_box')
    fraction=evidence.get('ink_core_fraction')
    if not all(valid_box(b) for b in (ink,core,box)) or fraction is None or fraction>=.95:
        return False
    if core[0]<=ink[0]<=ink[2]<=core[2] and core[1]<=ink[1]<=ink[3]<=core[3]:
        return False
    x,y,u,v=box
    mx=max(4/width,.01*(u-x));my=max(4/height,.01*(v-y))
    return min(ink[0]-x,u-ink[2])<mx or min(ink[1]-y,v-ink[3])<my


def crop_with_guard(scan,ref,q,peers,evidence,box,*,wide=False,edge_ink=False):
    """Expand around connected added ink only, with bounded neighbor overlap."""
    import cv2
    import numpy as np
    from core.ownership import anchor,center

    if ref is None or ref.shape!=scan.shape or not valid_box(box):return box,False
    h,w=scan.shape[:2]
    x,y,u,v=box
    slot=anchor(q)
    if not valid_box(slot):return box,False
    extend=.085 if edge_ink else .052 if wide else .033
    cap_left,cap_right=max(0,x-extend),min(1,u+extend)
    _,row_y=center(slot)
    for peer in peers:
        if peer['id']==q['id']:continue
        other=anchor(peer)
        if not valid_box(other) or abs(center(other)[1]-row_y)>.015:continue
        if other[2]<=slot[0]:
            left_limit=(other[2]+slot[0])/2 if edge_ink else other[2]-.004
            cap_left=max(cap_left,min(x,left_limit))
        if other[0]>=slot[2]:
            right_limit=(slot[2]+other[0])/2 if edge_ink else other[0]+.004
            cap_right=min(cap_right,max(u,right_limit))
    ax,az=int(cap_left*w),min(w,int(cap_right*w+.999))
    ay,bz=int(y*h),min(h,int(v*h+.999))
    source=scan[ay:bz,ax:az].min(axis=2)
    background=ref[ay:bz,ax:az].min(axis=2)
    if min(source.shape,default=0)<5:return box,False
    # A larger print mask distinguishes residual print at the crop boundary
    # from a real second word outside the initially assigned handwriting.
    radius=max(2,round(w*.003))
    print_mask=cv2.erode(background,np.ones((2*radius+1,2*radius+1),np.uint8))
    background=cv2.erode(background,np.ones((3,3),np.uint8))
    diff=((background.astype('int16')-source.astype('int16')>24)&(source<212)).astype('uint8')
    # Join small breaks in a single word, but avoid selection based on an
    # isolated neighbor stroke or the exposed outline of a printed rule.
    diff=cv2.morphologyEx(diff,cv2.MORPH_CLOSE,np.ones((2,3),np.uint8))
    _,_,stats,_=cv2.connectedComponentsWithStats(diff,connectivity=8)
    a,b=int(x*w)-ax,int(u*w+.999)-ax
    left,right=a,b
    edge=3 if edge_ink else max(3,round(w*.004))
    pad=max(3,round(w*.0045))
    near=max(edge,round(w*.018))
    own=evidence.get(q['id'],{})
    owned=own.get('ink_bbox') if own.get('ink_state')=='ink' else None
    for l,t,d,s,count in stats[1:]:
        if edge_ink and valid_box(owned):
            # A missing word tail must share the current handwriting row.
            top,bottom=(ay+t)/h,(ay+t+s)/h
            if max(0,min(bottom,owned[3])-max(top,owned[1]))<min(bottom-top,owned[3]-owned[1])*.50:
                continue
        if valid_box(owned):
            # Ignore unrelated print residuals and handwriting on other lines.
            if ((ax+l+d)/w<owned[0]-.018 or (ax+l)/w>owned[2]+.018 or
                (ay+t+s)/h<owned[1]-.003 or (ay+t)/h>owned[3]+.003):
                region=source[t:t+s,l:l+d]
                novel=(print_mask[t:t+s,l:l+d].astype('int16')-region>35)&(region<200)
                if novel.sum()<max(10,count*.30):continue
        r=l+d
        if s<6 or count<15 or d>6*s or t>=max(0,len(source)-6):continue
        if l<=a+edge and r>a-near:
            left=min(left,l-pad)
        if r>=b-edge and l<b+near:
            right=max(right,r+pad)
    if edge_ink and left>=a and right<=b:return box,False
    expanded=[min(x,(ax+max(0,left))/w),y,max(u,(ax+min(source.shape[1],right))/w),v]
    return expanded,edge_ink or ink_near_crop_edge(q,own,expanded,w,h)
