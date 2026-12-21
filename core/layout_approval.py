"""Teacher approval is tied to the actual template and answer zones, not the key."""
from hashlib import sha256
import json
from core.image_store import image_base64_hash
from core.marks import valid_box

def signature(project, questions=None):
    qs=project['questions'] if questions is None else questions
    fields=('page','id','label','write_box','number_bbox','choice_slot_box','read_region','read_padding','anchor','ink_row_y')
    pages=[image_base64_hash(p) for p in project['blank']]
    rows=[[q.get(k) for k in fields]+([q['omr_boxes']] if q.get('omr_boxes') else []) for q in qs]
    return sha256(json.dumps([pages,rows],sort_keys=True).encode()).hexdigest()

def approved(project,questions=None):
    saved=project.get('teacher_layout_approval')
    return bool(saved and saved==signature(project,questions))

def approve(project):
    qs=project['questions']
    if not qs or any(not valid_box(q.get('write_box')) for q in qs):
        raise ValueError('还有题目没有有效的书写框，请先补画。')
    from core.layout import seed_layout
    seed_layout(qs)
    for q in qs:
        q['layout_confirmed']=True
        if not q.get('native_multi_review') and not q.get('native_binding_conflict'):
            q.pop('auto_layout_note',None)
    project['teacher_layout_approval']=signature(project)
