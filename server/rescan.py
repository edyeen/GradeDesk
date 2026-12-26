"""One sheet at a time. Stage locally, verify both faces, then commit after comparison."""
import base64
import copy
import hashlib
import io
import uuid
from PIL import Image

from core.app_state import invalidate_print_jobs
from core.duplex_order import check_stack_order
from core.image_store import image_bytes
from core.project_store import project_id, write_project
from core.roster_matcher import pairing_locked
from core.scan_alignment import prepare_submission
from core.scan_size import scan_problem
from server import workflow_ops as wf


def _target(session, bid, index):
    p = session.project
    subs = p['submissions']
    if not 0 <= index < len(subs) or subs[index].get('batch_id') != bid:
        raise ValueError('原纸编号已变化，请重新选择。')
    s = subs[index]
    n = len(p['blank'])
    if s.get('excluded') or n not in (1, 2) or sorted(s['mapping']) != list(range(1, n+1)) or len(s['pages']) != n:
        raise ValueError('请选中有效的单面或双面原纸。')
    return s


def _stamp(session, sub, index):
    p = session.project
    # Keep old images out of the digest. A page replacement changes its object identity.
    detail = (session.project_generation, project_id(p), p['revision'], p['questions'],
              p.get('settings', {}).get('paper'), [id(x) for x in p['blank'] + sub['pages']],
              {k:v for k,v in sub.items() if k != 'pages'},
              [(id(r),r.get('results')) for r in p['runs'] if r['submission']==index])
    return hashlib.sha256(repr(detail).encode()).hexdigest()


def _thumbnail(page):
    with Image.open(io.BytesIO(image_bytes(page))) as im:
        im.thumbnail((720, 960))
        buf = io.BytesIO()
        im.convert('RGB').save(buf, format='JPEG', quality=86)
    return 'data:image/jpeg;base64,' + base64.b64encode(buf.getvalue()).decode('ascii')


def preview(session, bid, index, sheet_id, side, paths, scan_mode):
    with session._lock:
        session._ensure_no_active_project_task('单张补扫')
        sub = _target(session, bid, index)
        if not sheet_id or sheet_id != sub.get('id'):
            raise ValueError('原纸已变化，请刷新后重试。')
        session._rescan_preview = None
        p = session.project
        n = len(p['blank'])
        if side not in range(n+1) or bool(paths) == bool(scan_mode):
            raise ValueError('请选择正确的补扫面和一个来源。')
        paper = p.get('settings', {}).get('paper') or session.equipment['paper']
        stamp = _stamp(session, sub, index)
        old = [sub['pages'][sub['mapping'].index(i)] for i in range(1,n+1)]
    with session.project_operation():
        count = 1 if side else n
        pages = (wf.capture(session, paper, count == 2, scan_mode=scan_mode) if scan_mode
                 else [page for _,group in wf._student_files(paths) for page in group])
        if len(pages) != count:
            raise ValueError(f'应为 {count} 面，实际收到 {len(pages)} 面。原卷未改动。')
        if issue := scan_problem(pages):
            raise ValueError(issue)
        if side:
            pages = [pages[0] if i==side else page for i,page in enumerate(old,1)]
        elif n == 2:
            pages = check_stack_order(p['blank']+pages, lambda _:None)[2:]
        prepare_submission(p['blank'], dict(pages=pages, mapping=list(range(1,n+1))), p['questions'])
        thumbs = [_thumbnail(page) for page in pages]
        with session._lock:
            if p is not session.project or stamp != _stamp(session, _target(session,bid,index), index):
                raise ValueError('补扫期间作业已变化，请重新预览。')
            token = uuid.uuid4().hex
            session._rescan_preview = (token,bid,index,stamp,pages)
            return dict(token=token, images=thumbs)


def confirm(session, bid, index, token):
    with session._lock:
        session._ensure_no_active_project_task('确认补扫')
        staged = getattr(session, '_rescan_preview', None)
        sub = _target(session,bid,index)
        if not staged or staged[:4] != (token,bid,index,_stamp(session,sub,index)):
            raise ValueError('补扫预览已过期，请重新预览。')
        p = session.project
        # A portable, independent backup also includes previous manual marks and pairing.
        original = session.checkpoint()
        backup = original.with_name('补扫前-' + uuid.uuid4().hex[:8] + '.gradedesk.json')
        write_project(backup, copy.deepcopy(p), expected_base=None)
        new = dict(sub, pages=[staged[4][side-1] for side in sub['mapping']], paper_confirmed=True)
        for key in ('last_error','student_candidates','student_reading'):
            new.pop(key, None)
        if not pairing_locked(sub):
            for key in ('student_id','student_name','student_match_status','student_binding_locked'):
                new.pop(key,None)
        # Keep run indices stable for all other sheets, retire previous readings of this paper.
        runs = [dict(r,comparison_only=True,superseded_scan=True) if r['submission']==index else r
                for r in p['runs']]
        candidate = dict(p, submissions=list(p['submissions']), runs=runs)
        candidate['submissions'][index] = new
        for key in ('print_jobs','batch_print_frames'):
            if key in p:
                candidate[key] = copy.deepcopy(p[key])
        for frames in candidate.get('batch_print_frames',{}).get(bid,{}).values():
            frames.pop(sub['id'], None)
        invalidate_print_jobs(candidate,batch_ids={bid},reason='已单张补扫，请重批该份并重新导出')
        session.project = candidate
        try:
            session.checkpoint()
        except Exception:
            session.project = p
            raise
        # Old question undo records can refer to the retired run even if its index is unchanged.
        session.project_generation += 1
        session._question_undo = None
        session._rescan_preview = None
        return dict(batches=wf.get_batches_state(session), state=session.state_summary(), backup=str(backup))
