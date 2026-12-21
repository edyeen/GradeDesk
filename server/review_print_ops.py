"""Milestone 3 backend operations: Step 4 (review & fast issues), Step 5 (export/print/reports), and class learning."""
from collections import Counter
from contextlib import closing
import copy
import csv
from datetime import date
from pathlib import Path
import sqlite3
import uuid

from core.batching import latest_runs, offset_for, print_plan
from core.devices import print_pdf
from core.digital import export as export_digital_pdf
from core.image_store import image_bytes
from core.layout import output_issue, review_issue
from core.learning import assignment_snapshot, trends, write_learning_csv
from core.marks import DECIDED, init_mark, mark_options, score, valid_box
from core.platform_utils import open_path
from core.print_calibration import calibration_source, inset, output_calibration, saved_calibration
from core.print_output import (
    build_print_signature,
    default_print_dir,
    print_artifact,
    print_position_confirmed,
    remember_print_pdf,
    write_face_pdf,
    write_print_probe,
)
from core.project_stats import ALL_BATCHES, project_statistics
from core.regrade import reconcile_teacher_transcription, reshape_mark_for_verdict
from core.review_fast import _reading_text, crop_boxes
from core.review_journal import db as journal_db, record as record_journal
from core.scorecard import render as render_scorecard
from core.stat_sheet import ReportOptions, write_report
from server.workflow_ops import _checkpoint


def _device_settings(session):
    base = session.project.setdefault('settings', {'paper': session.equipment['paper'][:], 'printer_offset': [0, 0], 'batch_offsets': {}})
    return {**base, **session.local_preferences.devices}


def _active_runs(session):
    """Return latest non-comparison runs matching current project revision."""
    rev = session.project.get('revision', 0)
    subs = session.project.get('submissions', [])
    runs = session.project.get('runs', [])
    by_sub = {}
    for run_idx, run in enumerate(runs):
        sub_idx = run.get('submission')
        if (run.get('revision') == rev and not run.get('comparison_only')
                and isinstance(sub_idx, int) and 0 <= sub_idx < len(subs)
                and not subs[sub_idx].get('excluded')):
            by_sub[sub_idx] = (run_idx, run)
    return [by_sub[k] for k in sorted(by_sub)]


def _enrich_row(run, row, question, original):
    init_mark(row, question)
    side = row.get('page', 1)
    aligned = bool(run.get('review_pages', {}).get(str(side)))
    crop_rect, target_box = crop_boxes(run, row, question or {}, aligned)
    return {
        'id': row['id'],
        'page': side,
        'label': (question or {}).get('label') or row['id'],
        'type': (question or {}).get('type') or '',
        'prompt': (question or {}).get('prompt') or '',
        'expected': (question or {}).get('answer') or '',
        'rubric': (question or {}).get('rubric') or '',
        'verdict': row.get('verdict') or 'needs_review',
        'is_blank': bool(row.get('is_blank', False)),
        'transcription': row.get('transcription') or '',
        'reason': row.get('reason') or '',
        'reviewed': bool(row.get('reviewed', False)),
        'issue': bool(review_issue(row)),
        'output_issue': bool(output_issue(row)),
        'position_pending': bool(row.get('position_pending', False)),
        'geometry_review': bool(row.get('geometry_review', False)),
        'geometry_note': row.get('geometry_note') or '',
        'mark_box': row.get('mark_box'),
        'check_style': row.get('check_style') or '轻快勾',
        'reading_summary': _reading_text(run, row, original),
        'crop_rect': crop_rect,
        'target_box': target_box,
        'score': score(row),
    }


def _journal_summary(session):
    try:
        with closing(journal_db(session)) as con:
            rows = con.execute("""SELECT category,count(*),sum(outcome='待核对'),sum(outcome='correct'),
                sum(outcome='incorrect'),sum(outcome='partial'),sum(outcome='未答') FROM events
                WHERE id IN (SELECT max(id) FROM events GROUP BY sample)
                GROUP BY category ORDER BY count(*) DESC LIMIT 15""").fetchall()
        labels = {'conflict': '结论冲突', 'missing': '缺少复判', 'uncertain': '识别存疑', 'agreed': '读数一致', 'resolved': '已裁决'}
        items = []
        for cat, total, pending, correct, incorrect, partial, blank in rows:
            name = str(cat)
            for a, b in labels.items():
                name = name.replace(a, b)
            items.append({
                'category': name,
                'total': int(total or 0),
                'pending': int(pending or 0),
                'correct': int(correct or 0),
                'incorrect': int(incorrect or 0),
                'partial': int(partial or 0),
                'blank': int(blank or 0),
            })
        return items
    except (sqlite3.Error, OSError):
        return []


# ───────────────────────── Step 4: Review & Fast Queue ─────────────────────────


def get_review_state(session):
    with session._lock:
        subs = session.project.get('submissions', [])
        batches = {b['id']: b.get('name', b['id']) for b in session.project.get('batches', [])}
        qs = {q['id']: q for q in session.project.get('questions', [])}
        sheet_nos = {}
        per_batch = Counter()
        for idx, s in enumerate(subs):
            bid = s.get('batch_id') or ''
            per_batch[bid] += 1
            sheet_nos[idx] = per_batch[bid]

        run_summaries = []
        issues = []
        for run_idx, run in _active_runs(session):
            sub_idx = run['submission']
            sub = subs[sub_idx]
            bid = sub.get('batch_id') or ''
            orig_map = {r['id']: r for r in run.get('original_results', [])}
            results = run.get('results', [])
            correct = sum(1 for r in results if r.get('verdict') == 'correct')
            partial = sum(1 for r in results if r.get('verdict') == 'partial')
            incorrect = sum(1 for r in results if r.get('verdict') == 'incorrect')
            pending = sum(1 for r in results if review_issue(r))
            total_score = sum(score(r) for r in results)
            run_summaries.append({
                'run_index': run_idx,
                'submission': sub_idx,
                'sheet_no': sheet_nos.get(sub_idx, sub_idx + 1),
                'batch_id': bid,
                'batch_name': batches.get(bid, '未分批'),
                'name': sub.get('name', f'第 {sub_idx + 1} 份'),
                'student_name': sub.get('student_name') or '',
                'mapping': list(sub.get('mapping', [1])),
                'total': len(results),
                'correct': correct,
                'partial': partial,
                'incorrect': incorrect,
                'pending': pending,
                'score': round(total_score, 2),
            })
            for row in sorted(results, key=lambda r: (r.get('page', 1), r['id'])):
                if review_issue(row):
                    enriched = _enrich_row(run, row, qs.get(row['id']), orig_map.get(row['id']))
                    issues.append({
                        'run_index': run_idx,
                        'submission': sub_idx,
                        'sheet_no': sheet_nos.get(sub_idx, sub_idx + 1),
                        'paper_name': sub.get('name', f'第 {sub_idx + 1} 份'),
                        'student_name': sub.get('student_name') or '',
                        **enriched,
                    })

        return {
            'runs': run_summaries,
            'issues': issues,
            'total_issues': len(issues),
            'marks': session.mark_options,
            'journal': _journal_summary(session),
        }


def get_review_run(session, run_index: int):
    with session._lock:
        runs = session.project.get('runs', [])
        if not (0 <= run_index < len(runs)):
            raise FileNotFoundError('找不到对应的批改记录。')
        run = runs[run_index]
        sub_idx = run['submission']
        sub = session.project['submissions'][sub_idx]
        qs = {q['id']: q for q in session.project.get('questions', [])}
        orig_map = {r['id']: r for r in run.get('original_results', [])}
        bid = sub.get('batch_id')
        sides = list(sub.get('mapping', [1]))
        offsets = {str(side): list(offset_for(session.project, bid, side)) for side in sides}
        items = [_enrich_row(run, row, qs.get(row['id']), orig_map.get(row['id'])) for row in run.get('results', [])]
        return {
            'run_index': run_index,
            'submission': sub_idx,
            'batch_id': bid or '',
            'name': sub.get('name', f'第 {sub_idx + 1} 份'),
            'student_name': sub.get('student_name') or '',
            'sides': sides,
            'offsets': offsets,
            'revision_mismatch': run.get('revision') != session.project.get('revision'),
            'items': items,
        }


def update_review_item(session, run_index: int, question_id: str, payload: dict):
    with session._lock:
        runs = session.project.get('runs', [])
        if not (0 <= run_index < len(runs)):
            raise FileNotFoundError('找不到对应的批改记录。')
        run = runs[run_index]
        if run.get('revision') != session.project.get('revision'):
            raise ValueError('答案已变更，请重新批改后再审核。')
        row = next((r for r in run.get('results', []) if r['id'] == question_id), None)
        if row is None:
            raise FileNotFoundError(f'找不到题目复核记录：{question_id}')

        before = copy.deepcopy(row)
        q = next((item for item in session.project.get('questions', []) if item.get('id') == question_id), {})
        q_ver = int(q.get('region_version', 0))
        paper = (session.project.get('settings') or {}).get('paper') or session.equipment['paper']
        old_verdict = row.get('verdict')
        teacher_decided = False
        if 'verdict' in payload:
            verdict = str(payload['verdict'])
            if verdict not in (*DECIDED, 'needs_review'):
                raise ValueError('无效的判分状态。')
            row['verdict'] = verdict
            if verdict in DECIDED:
                teacher_decided = True
                row['teacher_verdict'] = True
                row['verdict_region_version'] = q_ver
                row.pop('auto_approved', None)
                row.pop('incomplete_review_hold', None)
                row.pop('transcription_needs_verdict', None)
                row['uncertain'] = False
                row.pop('model_request_failed', None)
                if verdict == 'partial':
                    row['score_ratio'] = 0.5
                else:
                    row.pop('score_ratio', None)
                row['reason'] = '教师已核对原卷并确认判分'
            else:
                row.pop('teacher_verdict', None)
                row.pop('verdict_region_version', None)
                row.pop('auto_approved', None)
                row.pop('score_ratio', None)
        if 'is_blank' in payload:
            row['is_blank'] = bool(payload['is_blank'])
            if row['is_blank']:
                row['verdict'] = 'incorrect'
                row['teacher_verdict'] = True
                row['verdict_region_version'] = q_ver
                row.pop('auto_approved', None)
                row.pop('incomplete_review_hold', None)
                row.pop('transcription_needs_verdict', None)
                row['uncertain'] = False
                row.pop('model_request_failed', None)
                row.pop('score_ratio', None)
                row['reason'] = '教师已核对原卷并确认判分'
                if 'transcription' not in payload:
                    row['transcription'] = ''
                    row.pop('teacher_transcription', None)
                    row.pop('transcription_region_version', None)
                teacher_decided = True
        transcription_only_edit = False
        if 'transcription' in payload:
            row['transcription'] = str(payload['transcription'])
            row['teacher_transcription'] = True
            row['transcription_region_version'] = q_ver
            if not teacher_decided:
                transcription_only_edit = True
        if 'check_style' in payload and payload['check_style']:
            row['check_style'] = str(payload['check_style'])
        position_confirmed = False
        if 'mark_box' in payload:
            box = payload['mark_box']
            if not valid_box(box):
                raise ValueError('批注坐标框格式无效。')
            row['mark_box'] = [round(float(x), 5) for x in box]
            row['manual_mark'] = True
            row['mark_region_version'] = q_ver
            row.pop('corner_target', None)
            row['position_pending'] = False
            row['geometry_review'] = False
            position_confirmed = True
        if payload.get('confirm_position'):
            if not valid_box(row.get('mark_box')):
                raise ValueError('当前题目没有有效批注位置，请在试卷上点击定位后再确认。')
            row['manual_mark'] = True
            row['mark_region_version'] = q_ver
            row.pop('corner_target', None)
            row['position_pending'] = False
            row['geometry_review'] = False
            row['teacher_position'] = True
            position_confirmed = True

        # Blank items can anchor to the printed question number or write box when missing mark_box.
        if row.get('is_blank') and not valid_box(row.get('mark_box')):
            anchor = next((b for b in (row.get('print_number_bbox'), q.get('number_bbox'), q.get('write_box')) if valid_box(b)), None)
            if anchor is not None:
                cx, cy = (anchor[0] + anchor[2]) / 2, (anchor[1] + anchor[3]) / 2
                dx = min(0.015, (anchor[2] - anchor[0]) * 0.52)
                dy = min(0.008, (anchor[3] - anchor[1]) * 0.52)
                row['mark_box'] = [max(0.003, cx - dx), max(0.003, cy - dy), min(0.997, cx + dx), min(0.997, cy + dy)]
                row['position_pending'] = False
                row['geometry_review'] = False
                init_mark(row)
                position_confirmed = True

        if teacher_decided and 'mark_box' not in payload:
            reshape_mark_for_verdict(row, old_verdict, q, paper)

        if transcription_only_edit:
            reconcile_teacher_transcription(row, q, paper)

        explicit_reviewed = payload.get('reviewed')
        if explicit_reviewed is False:
            row['reviewed'] = False
            row.pop('auto_approved', None)
        elif teacher_decided:
            if row.get('verdict') in DECIDED and valid_box(row.get('mark_box')) and not row.get('region_stale'):
                row['position_pending'] = False
                row['geometry_review'] = False
                row['reviewed'] = True
            elif row.get('verdict') in DECIDED and not valid_box(row.get('mark_box')):
                row['position_pending'] = True
                row['geometry_review'] = True
                row['reviewed'] = False
            else:
                row['reviewed'] = False
        elif not transcription_only_edit and (explicit_reviewed is True or position_confirmed):
            if row.get('verdict') in DECIDED and valid_box(row.get('mark_box')) and not review_issue(row):
                row['position_pending'] = False
                row['geometry_review'] = False
                row['reviewed'] = True
                if not row.get('teacher_verdict'):
                    row['auto_approved'] = True
            elif row.get('verdict') in DECIDED and not valid_box(row.get('mark_box')):
                row['position_pending'] = True
                row['geometry_review'] = True
                row['reviewed'] = False
                row.pop('auto_approved', None)
            else:
                row['reviewed'] = False
                row.pop('auto_approved', None)

        action = str(payload.get('action') or row.get('verdict') or 'edit')
        record_journal(session, run, [row], action=action, before=before)
        if any(row.get(k) != before.get(k) for k in ('verdict', 'is_blank', 'mark_box', 'manual_mark', 'transcription')):
            from server.workflow_ops import invalidate_print_jobs
            sub_idx = run.get('submission')
            subs = session.project.get('submissions', ())
            sub_bid = subs[sub_idx].get('batch_id') if isinstance(sub_idx, int) and 0 <= sub_idx < len(subs) else None
            if sub_bid and row.get('page') is not None:
                invalidate_print_jobs(
                    session.project,
                    faces={int(row['page'])},
                    batch_ids={sub_bid},
                    revision=run.get('revision'),
                    reason='教师复核已修改批注或判分，需重新打印',
                )
        _checkpoint(session)
        return {
            'before': before,
            'run': get_review_run(session, run_index),
            'review': get_review_state(session),
            'state': session.state_summary(),
        }


def restore_review_item(session, run_index: int, question_id: str, snapshot: dict):
    with session._lock:
        runs = session.project.get('runs', [])
        if not (0 <= run_index < len(runs)):
            raise FileNotFoundError('找不到对应的批改记录。')
        run = runs[run_index]
        row = next((r for r in run.get('results', []) if r['id'] == question_id), None)
        if row is None:
            raise FileNotFoundError(f'找不到题目复核记录：{question_id}')
        before = copy.deepcopy(row)
        row.clear()
        row.update(snapshot)
        record_journal(session, run, [row], action='undo', before=before)
        _checkpoint(session)
        return {
            'run': get_review_run(session, run_index),
            'review': get_review_state(session),
            'state': session.state_summary(),
        }


def adjust_batch_offset(session, batch_id: str, side: int, dx: float, dy: float):
    with session._lock:
        had_settings = 'settings' in session.project
        prev_settings = copy.deepcopy(session.project['settings']) if had_settings else None
        prev_dirty = session.dirty
        settings = session.project.setdefault('settings', {'paper': session.equipment['paper'][:], 'printer_offset': [0, 0], 'batch_offsets': {}})
        if batch_id:
            local_map = settings.setdefault('batch_offsets', {}).setdefault(batch_id, {})
            cur_local = local_map.get(str(side), [0.0, 0.0])
            new_local = [round(float(cur_local[0]) + float(dx), 2), round(float(cur_local[1]) + float(dy), 2)]
            local_map[str(side)] = new_local
        else:
            cur_global = settings.get('printer_offset', [0.0, 0.0])
            settings['printer_offset'] = [round(float(cur_global[0]) + float(dx), 2), round(float(cur_global[1]) + float(dy), 2)]
        total = offset_for(session.project, batch_id or None, side)
        try:
            _checkpoint(session)
        except Exception:
            if had_settings:
                session.project['settings'] = prev_settings
            else:
                session.project.pop('settings', None)
            session.dirty = prev_dirty
            raise
        return {'offset': [round(total[0], 2), round(total[1], 2)], 'state': session.state_summary()}


def review_page_image(session, run_index: int, side: int):
    with session._lock:
        runs = session.project.get('runs', [])
        if not (0 <= run_index < len(runs)):
            raise FileNotFoundError('找不到对应的批改记录。')
        run = runs[run_index]
        entry = run.get('review_pages', {}).get(str(side))
        if entry is None:
            sub = session.project['submissions'][run['submission']]
            mapping = sub.get('mapping', [])
            if side not in mapping:
                raise FileNotFoundError('该作业没有对应的页码。')
            entry = sub['pages'][mapping.index(side)]
        raw = image_bytes(entry)
        if not raw:
            raise FileNotFoundError('复核图像数据为空。')
        media_type = 'image/png' if raw.startswith(b'\x89PNG') else 'image/jpeg'
        return raw, media_type


# ───────────────────────── Step 5: Print, Export, Calibration & Reports ─────────────────────────


def _face_plan_for_batch(session, batch_id: str, side: int, *, reverse: bool = False):
    plan = print_plan(session.project, batch_id, side, reverse=reverse, require_calibration=False)
    options = mark_options(session.mark_options)
    printable = [dict(item, marks=options) for item in plan
                 if not session.project['submissions'][item['submission']].get('teacher_scored')]
    if not printable:
        raise ValueError(f'当前批次没有可输出的{"正面" if side == 1 else "背面"}作业。')
    return printable


def get_print_state(session, batch_id: str | None = None):
    with session._lock:
        batches = session.project.get('batches', [])
        chosen_id = batch_id if any(b['id'] == batch_id for b in batches) else (batches[-1]['id'] if batches else '')
        paper = session.project.setdefault('settings', {}).get('paper') or session.equipment['paper']
        dev = _device_settings(session)
        printer_name = dev.get('printer_name', '')
        printer_ready = bool(printer_name.strip() and Path(dev.get('print_exe', '')).is_file())

        faces = []
        chosen_batch = next((b for b in batches if b['id'] == chosen_id), None)
        if chosen_batch:
            side_list = [1, 2] if chosen_batch.get('duplex') else [1]
            for side in side_list:
                ready = False
                reason = ''
                count = 0
                try:
                    plan = _face_plan_for_batch(session, chosen_id, side)
                    ready = bool(plan)
                    count = len(plan)
                except ValueError as exc:
                    reason = str(exc)
                cal_src, cal_val = calibration_source(dev, side, paper)
                faces.append({
                    'side': side,
                    'label': '正面' if side == 1 else '背面',
                    'ready': ready,
                    'reason': reason,
                    'count': count,
                    'offset': list(offset_for(session.project, chosen_id, side)),
                    'calibration_source': cal_src,
                    'calibration': list(cal_val) if cal_val else None,
                })

        stats = None
        if session.project.get('questions'):
            try:
                raw_stats = project_statistics(session.project, [chosen_id] if chosen_id else None,
                                               chosen_batch['name'] if chosen_batch else ALL_BATCHES)
                stats = {
                    'name': raw_stats['name'],
                    'papers': raw_stats['papers'],
                    'complete': raw_stats['complete'],
                    'pending': raw_stats['pending'],
                    'average': round(raw_stats['average'], 2) if raw_stats['average'] is not None else None,
                    'mean_rate': raw_stats['mean_rate'],
                    'bands': raw_stats['bands'],
                    'items': [
                        {
                            'ordinal': it['ordinal'],
                            'id': it['question']['id'],
                            'label': it['question'].get('label') or it['question']['id'],
                            'type': it['question'].get('type') or '',
                            'correct': it['correct'],
                            'partial': it['partial'],
                            'wrong': it['wrong'],
                            'reviewed': it['reviewed'],
                            'pending': it['pending'],
                            'rate': it['rate'],
                        }
                        for it in raw_stats['items']
                    ],
                }
            except ValueError:
                stats = None

        jobs = [j for j in session.project.get('print_jobs', []) if not chosen_id or j.get('batch_id') == chosen_id]
        return {
            'batch_id': chosen_id,
            'batches': [{'id': b['id'], 'name': b.get('name', b['id']), 'duplex': bool(b.get('duplex')), 'classroom': b.get('classroom')} for b in batches],
            'paper': list(paper),
            'inset_mm': inset(paper[1]),
            'printer_name': printer_name,
            'printer_ready': printer_ready,
            'position_confirmed': print_position_confirmed(printer_name, paper) if printer_name else False,
            'faces': faces,
            'stats': stats,
            'jobs': jobs[-12:][::-1],
        }


def run_export_digital(session, *, batch_id: str, path: str, annotated: bool = True, numbers: str = '', open_after: bool = False):
    with session._lock:
        project_copy = copy.deepcopy(session.project)
        paper = session.project.setdefault('settings', {}).get('paper') or session.equipment['paper']
        marks = mark_options(session.mark_options)
    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    export_digital_pdf(project_copy, batch_id, paper, target, marks=marks, annotated=annotated, numbers=numbers)
    if open_after:
        try:
            open_path(target)
        except OSError:
            pass
    return {'path': str(target)}


def run_face_pdf(session, *, batch_id: str, side: int, action: str, folder: str | None = None,
                 mode: str = 'simplex', reverse: bool = False):
    from server.session import ProjectConflictError
    if action not in ('preview', 'export', 'print'):
        raise ValueError('不支持的输出操作。')
    if action == 'print' and mode != 'simplex':
        raise ValueError('单面批注 PDF 只能以单面模式打印。如需双面套印，请使用「双面交错套印」生成正背交替 PDF。')
    with session.project_operation() as (target_project, target_gen, target_pid, _op_token):
        with session._lock:
            plan = _face_plan_for_batch(session, batch_id, side, reverse=reverse)
            paper = session.project.setdefault('settings', {}).get('paper') or session.equipment['paper']
            xy = offset_for(session.project, batch_id, side)
            dev = _device_settings(session)
            correction = saved_calibration(dev, side, paper)
            rev = session.project.get('revision', 0)
            start_sig = build_print_signature(plan, side, paper, xy, correction)

        if action == 'export':
            if not folder:
                raise ValueError('请选择导出文件夹。')
            out_dir = Path(folder).expanduser()
            output = write_face_pdf(plan, side, paper, xy, out_dir, correction)
            remember_print_pdf(side, start_sig, output)
            path, manifest, sha = output
        else:
            (path, manifest, sha), _reused = print_artifact(plan, side, paper, xy, default_print_dir(), correction)

        if action == 'preview':
            open_path(path)
            return {'path': str(path), 'manifest': manifest}

        def _current_face_matches() -> bool:
            try:
                now_plan = _face_plan_for_batch(session, batch_id, side, reverse=reverse)
                now_paper = session.project.setdefault('settings', {}).get('paper') or session.equipment['paper']
                now_xy = offset_for(session.project, batch_id, side)
                now_dev = _device_settings(session)
                now_cal = saved_calibration(now_dev, side, now_paper)
                now_rev = session.project.get('revision', 0)
                return now_rev == rev and build_print_signature(now_plan, side, now_paper, now_xy, now_cal) == start_sig
            except ValueError:
                return False

        if action == 'print':
            with session._lock:
                if not session.same_project_target(target_project, target_gen, target_pid):
                    raise ProjectConflictError('项目已切换，已阻止发送旧 PDF。', code='project_switched')
                if not _current_face_matches():
                    raise ProjectConflictError('导出期间判分、批注位置或打印参数已变化，已阻止发送旧 PDF，请重新打印。', code='print_content_stale')
            print_pdf(dev.get('print_exe', ''), dev.get('printer_name', ''), path, paper, mode='simplex')

        job_rec = {
            'id': uuid.uuid4().hex,
            'batch_id': batch_id,
            'side': side,
            'mode': 'simplex',
            'path': str(path),
            'order': manifest,
            'status': '已提交打印' if action == 'print' else '已导出未确认打印',
            'revision': rev,
            'sha256': sha,
        }
        with session._lock:
            if not session.same_project_target(target_project, target_gen, target_pid):
                raise ProjectConflictError('项目已切换，打印任务记录未写入当前项目。', code='project_switched')
            if not _current_face_matches():
                job_rec['stale'] = True
                job_rec['stale_reason'] = '导出期间判分或批注已变更，请重新导出'
            session.project.setdefault('print_jobs', []).append(job_rec)
            _checkpoint(session)
            return {'job': job_rec, 'path': str(path), 'manifest': manifest, 'print': get_print_state(session, batch_id), 'state': session.state_summary()}


def run_duplex_pdf(session, *, batch_id: str, action: str, folder: str | None = None,
                   mode: str = 'duplexlong', reverse: bool = False):
    """Build interleaved Front1, Back1, Front2, Back2... PDF for true duplex printing."""
    from core.paper_setup import combine
    from server.session import ProjectConflictError
    if action not in ('preview', 'export', 'print'):
        raise ValueError('不支持的输出操作。')
    if mode not in ('duplexlong', 'duplexshort'):
        raise ValueError('双面打印方式须为 duplexlong（长边翻页）或 duplexshort（短边翻页）。')
    with session.project_operation() as (target_project, target_gen, target_pid, _op_token):
        with session._lock:
            batch = next((b for b in session.project.get('batches', []) if b['id'] == batch_id), None)
            if batch is None:
                raise ValueError('找不到对应的作业批次。')
            if not batch.get('duplex'):
                raise ValueError('当前批次为单面作业，请使用「正面」单面套印。')
            front_plan = _face_plan_for_batch(session, batch_id, 1, reverse=reverse)
            back_plan = _face_plan_for_batch(session, batch_id, 2, reverse=False)
            front_ids = {p['submission'] for p in front_plan}
            back_ids = {p['submission'] for p in back_plan}
            if front_ids != back_ids:
                raise ValueError('正背面可套印作业不完全一致，请先确认所有双面作业均已批改并完成疑点审核。')
            paper = session.project.setdefault('settings', {}).get('paper') or session.equipment['paper']
            xy_front = offset_for(session.project, batch_id, 1)
            xy_back = offset_for(session.project, batch_id, 2)
            dev = _device_settings(session)
            cal_front = saved_calibration(dev, 1, paper)
            cal_back = saved_calibration(dev, 2, paper)
            rev = session.project.get('revision', 0)
            start_sigs = (
                build_print_signature(front_plan, 1, paper, xy_front, cal_front),
                build_print_signature(back_plan, 2, paper, xy_back, cal_back),
            )

        out_dir = Path(folder).expanduser() if (action == 'export' and folder) else default_print_dir()
        if action == 'export' and not folder:
            raise ValueError('请选择导出文件夹。')
        out_dir.mkdir(parents=True, exist_ok=True)
        (path, manifest, sha), _ = combine(front_plan, back_plan, paper, [xy_front, xy_back], [cal_front, cal_back], out_dir, mode)

        if action == 'preview':
            open_path(path)
            return {'path': str(path), 'manifest': manifest}

        def _current_duplex_matches() -> bool:
            try:
                now_front = _face_plan_for_batch(session, batch_id, 1, reverse=reverse)
                now_back = _face_plan_for_batch(session, batch_id, 2, reverse=False)
                now_paper = session.project.setdefault('settings', {}).get('paper') or session.equipment['paper']
                now_xy_f = offset_for(session.project, batch_id, 1)
                now_xy_b = offset_for(session.project, batch_id, 2)
                now_dev = _device_settings(session)
                now_cal_f = saved_calibration(now_dev, 1, now_paper)
                now_cal_b = saved_calibration(now_dev, 2, now_paper)
                now_rev = session.project.get('revision', 0)
                return now_rev == rev and (
                    build_print_signature(now_front, 1, now_paper, now_xy_f, now_cal_f),
                    build_print_signature(now_back, 2, now_paper, now_xy_b, now_cal_b),
                ) == start_sigs
            except ValueError:
                return False

        if action == 'print':
            with session._lock:
                if not session.same_project_target(target_project, target_gen, target_pid):
                    raise ProjectConflictError('项目已切换，已阻止发送旧双面 PDF。', code='project_switched')
                if not _current_duplex_matches():
                    raise ProjectConflictError('导出期间判分、批注位置或打印参数已变化，已阻止发送旧双面 PDF，请重新打印。', code='print_content_stale')
            print_pdf(dev.get('print_exe', ''), dev.get('printer_name', ''), path, paper, mode=mode)

        job_rec = {
            'id': uuid.uuid4().hex,
            'batch_id': batch_id,
            'side': 0,
            'mode': mode,
            'path': str(path),
            'order': manifest,
            'status': '已提交打印' if action == 'print' else '已导出未确认打印',
            'revision': rev,
            'sha256': sha,
        }
        with session._lock:
            if not session.same_project_target(target_project, target_gen, target_pid):
                raise ProjectConflictError('项目已切换，双面打印任务记录未写入当前项目。', code='project_switched')
            if not _current_duplex_matches():
                job_rec['stale'] = True
                job_rec['stale_reason'] = '导出期间判分或批注已变更，请重新导出'
            session.project.setdefault('print_jobs', []).append(job_rec)
            _checkpoint(session)
            return {'job': job_rec, 'path': str(path), 'manifest': manifest, 'print': get_print_state(session, batch_id), 'state': session.state_summary()}


def confirm_print_job(session, job_id: str):
    with session._lock:
        job = next((j for j in session.project.get('print_jobs', []) if j.get('id') == job_id), None)
        if job is None:
            raise FileNotFoundError('找不到对应的打印任务记录。')
        if job.get('stale'):
            raise ValueError(f"该打印记录已过期（{job.get('stale_reason') or '判分或批注已变更'}），请重新导出或打印后再确认完成。")
        if job.get('revision') != session.project.get('revision', 0):
            raise ValueError('该打印记录属于旧修订版本，请重新导出或打印后再确认完成。')
        job_bid = job.get('batch_id')
        job_side = job.get('side')
        check_sides = (1, 2) if job_side == 0 else ((job_side,) if job_side in (1, 2) else ())
        for check_side in check_sides:
            try:
                _face_plan_for_batch(session, job_bid, check_side)
            except ValueError as exc:
                job['stale'] = True
                job['stale_reason'] = str(exc) or '当前批次仍存在待复核疑点或未完成批改'
                _checkpoint(session)
                raise ValueError(f'当前批次仍存在待复核疑点或未完成批改（{exc}），旧打印记录已标记为过期，请先完成复核并重新导出。') from exc
        job['status'] = '教师确认完成'
        _checkpoint(session)
        return {'print': get_print_state(session, job.get('batch_id')), 'state': session.state_summary()}


def generate_calibration_probe(session, *, direct_print: bool = False):
    with session._lock:
        paper = session.project.setdefault('settings', {}).get('paper') or session.equipment['paper']
        dev = _device_settings(session)
    path = write_print_probe(paper, default_print_dir())
    if direct_print:
        print_pdf(dev.get('print_exe', ''), dev.get('printer_name', ''), path, paper)
    else:
        open_path(path)
    return {'path': str(path)}


def save_calibration(session, *, side: int, shifts: list[float]):
    if side not in (1, 2):
        raise ValueError('页码面必须为 1（正面）或 2（背面）。')
    if len(shifts) != 4:
        raise ValueError('需要填写 4 项偏差值（上方 X/Y、下方 X/Y）。')
    with session._lock:
        paper = session.project.setdefault('settings', {}).get('paper') or session.equipment['paper']
        validated = output_calibration(*shifts, paper)
        dev = _device_settings(session)
        settings = session.project.setdefault('settings', {})
        settings.setdefault('print_geometry', {})[str(side)] = {
            'paper': list(paper),
            'printer': dev.get('printer_name', ''),
            'shifts': validated,
        }
        _checkpoint(session)
        return {'shifts': validated, 'print': get_print_state(session), 'state': session.state_summary()}


def run_stat_report(session, *, batch_id: str | None, action: str, path: str | None = None,
                    answers: bool = True, rates: bool = True, summary: bool = True, choices=False,attendance=False):
    if action not in ('preview', 'export', 'print'):
        raise ValueError('不支持的讲评卷操作。')
    options = ReportOptions(answers=answers, rates=rates, summary=summary,choices=choices,attendance=attendance)
    with session._lock:
        batches = session.project.get('batches', [])
        chosen = next((b for b in batches if b['id'] == batch_id), None) if batch_id else None
        stats = project_statistics(session.project, [chosen['id']] if chosen else None, chosen['name'] if chosen else ALL_BATCHES)
        if attendance:
            from core.project_stats import attendance_summary
            stats['attendance']=attendance_summary(session.project,session.class_register.list(include_archived=True),[chosen['id']] if chosen else None)
        templates = copy.deepcopy(session.project.get('blank', []))
        if not templates:
            raise ValueError('当前项目还没有空白试题页。')
        paper = session.project.setdefault('settings', {}).get('paper') or session.equipment['paper']
        dev = _device_settings(session)

    if action == 'export':
        if not path:
            raise ValueError('请选择讲评卷保存路径。')
        target = Path(path).expanduser()
        target.parent.mkdir(parents=True, exist_ok=True)
    else:
        folder = default_print_dir()
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f'GradeDesk_讲评卷_{uuid.uuid4().hex[:8]}.pdf'

    detail = write_report(target, templates, stats, paper, options, None, {})
    if action == 'preview':
        open_path(target)
    elif action == 'print':
        size = detail.get('paper') or paper
        print_pdf(dev.get('print_exe', ''), dev.get('printer_name', ''), target, size)
    return {'path': str(target), 'detail': detail}


def run_scorecard(session, *, title='', batch_id: str, action: str, path: str | None = None):
    if action not in ('preview', 'export', 'print'):
        raise ValueError('不支持的成绩单操作。')
    with session._lock:
        batch = next((b for b in session.project.get('batches', []) if b['id'] == batch_id), None)
        if not batch or not batch.get('classroom'):
            raise ValueError('请先为本批次关联班级。')
        room = next((c for c in session.class_register.list(include_archived=True) if c['id'] == batch['classroom']['id']), None)
        if not room:
            raise ValueError('本机找不到该班级的花名册。')
        paper = session.project.setdefault('settings', {}).get('paper') or session.equipment['paper']
        dev = _device_settings(session)
        pdf_bytes = render_scorecard(session.project, batch, room, paper, title)

    if action == 'export':
        if not path:
            raise ValueError('请选择成绩单保存路径。')
        target = Path(path).expanduser()
        target.parent.mkdir(parents=True, exist_ok=True)
    else:
        folder = default_print_dir()
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f'成绩单_{uuid.uuid4().hex[:8]}.pdf'
    target.write_bytes(pdf_bytes)
    if action == 'preview':
        open_path(target)
    elif action == 'print':
        print_pdf(dev.get('print_exe', ''), dev.get('printer_name', ''), target, paper)
    return {'path': str(target)}


def export_stats_csv(session, *, batch_id: str | None, path: str):
    with session._lock:
        batches = session.project.get('batches', [])
        chosen = next((b for b in batches if b['id'] == batch_id), None) if batch_id else None
        stats = project_statistics(session.project, [chosen['id']] if chosen else None, chosen['name'] if chosen else ALL_BATCHES)
    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open('w', encoding='utf-8-sig', newline='') as fp:
        writer = csv.writer(fp)
        writer.writerow(['序号', '题号', '题型', '正确', '半对', '错误', '已审核', '待复核', '正确率'])
        for it in stats['items']:
            q = it['question']
            rate = f'{it["rate"]:.1%}' if it['rate'] is not None else '—'
            writer.writerow([it['ordinal'], q.get('label') or q['id'], q.get('type') or '', it['correct'], it['partial'], it['wrong'], it['reviewed'], it['pending'], rate])
    return {'path': str(target)}


# ───────────────────────── Learning & Archive ─────────────────────────


def archive_batch_to_learning(session, *, batch_id: str, name: str | None = None, day: str | None = None):
    with session._lock:
        batch = next((b for b in session.project.get('batches', []) if b['id'] == batch_id), None)
        if not batch or not batch.get('classroom'):
            raise ValueError('请先为本批次选择关联班级，并核对学生名单。')
        room = next((c for c in session.class_register.list(include_archived=True) if c['id'] == batch['classroom']['id']), None)
        if not room:
            raise ValueError('找不到该班级的花名册。')
        assignment_name = (name or batch.get('name') or '课堂作业').strip()
        assignment_day = (day or date.today().isoformat()).strip()
        assignment, rows, counts = assignment_snapshot(session.project, batch, room, assignment_name, assignment_day)
        if not rows:
            raise ValueError('没有可归档的已核对且已配对学生的批改记录。')
        saved = session.class_register.archive_batch(assignment, batch_id, rows)
        return {
            'saved_rows': saved,
            'unbound': counts.get('unbound', 0),
            'pending': counts.get('pending', 0),
            'assignment': assignment,
        }


def get_class_learning(session, class_id: str, student_id: str | None = None):
    with session._lock:
        records = session.class_register.learning_records(class_id, student_id or None)
        trend_rows = [
            {
                'date': day,
                'assignment': name,
                'tag': tag,
                'wrong': wrong,
                'total': n,
                'rate': rate,
                'change': change,
            }
            for day, name, tag, wrong, n, rate, change in trends(records)
        ]
        tag_counts = Counter(r['error_tag'] for r in records if r['reviewed'] and r['verdict'] == 'incorrect' and r.get('error_tag'))
        wrong_items = [
            {
                'date': r['date'],
                'assignment_name': r['assignment_name'],
                'student_name': r['student_name'],
                'question_type': r['question_type'],
                'prompt': r['prompt'],
                'expected': r['expected'],
                'transcription': r['transcription'],
                'verdict': r['verdict'],
                'error_tag': r['error_tag'],
            }
            for r in records
            if r['reviewed'] and r['verdict'] in ('incorrect', 'partial')
        ][:120]
        return {
            'total_records': len(records),
            'wrong_count': sum(1 for r in records if r['reviewed'] and r['verdict'] == 'incorrect'),
            'partial_count': sum(1 for r in records if r['reviewed'] and r['verdict'] == 'partial'),
            'tag_counts': dict(tag_counts),
            'trends': trend_rows,
            'wrong_items': wrong_items,
        }


def export_learning_csv(session, *, class_id: str, student_id: str | None, path: str, scope: str = '当前选择'):
    with session._lock:
        records = session.class_register.learning_records(class_id, student_id or None)
    if not records:
        raise ValueError('当前范围没有可导出的学情记录。')
    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    write_learning_csv(target, records, scope=scope)
    return {'path': str(target)}


def paper_setup(session,action,side,path,batch_id):
    from core.paper_setup import make_sheet,read_calibration,profile
    from core.engine import load_pages
    from core.print_reframe import batch_frame,batch_sheets,update_print_frames
    if side not in (1,2):
        raise ValueError('请选择正面或背面。')
    with session._lock:
        project=session.project
        paper=project['settings'].get('paper') or session.equipment['paper']
        dev=_device_settings(session)
        if action=='sheet':
            open_path(make_sheet(paper))
            return {'message':'已打开五点校准纸，请按实际大小打印。'}
        if action=='measure' and path:
            values=read_calibration(load_pages(path),paper)
            profile(dev,0,paper,values)
            project['settings'].setdefault('print_geometry',{}).pop(str(side),None)
            message='已保存本机校准，上下偏差（毫米） '+str(values[:4])
        elif action in ('match','reset') and batch_id:
            frame=batch_frame(project,batch_id,side,paper) if action=='match' else None
            update_print_frames(project,batch_id,side,list(batch_sheets(project,batch_id,side)),frame)
            message=('本面已恢复模板比例' if not frame else
                     f"本面已匹配实扫纸面，横向 {frame['matrix'][0][0]:.1%}，纵向 {frame['matrix'][1][1]:.1%}。请先试印一张。")
        else:
            raise ValueError('请选择校准文件或作业批次。')
        _checkpoint(session)
        return {'message':message,'print':get_print_state(session,batch_id or None),'state':session.state_summary()}


def device_sheet(session, action, size, printer, path=None, measured=False, shifts=None):
    from core.equipment import paper_mm
    from core.paper_setup import make_sheet, read_calibration_detail, profile, ruler_mm
    from core.engine import load_pages
    from server.workflow_ops import capture
    paper = paper_mm(size)
    with session._lock:
        dev = dict(session.local_preferences.devices, printer_name=printer.strip())
    current = profile(dev,0,paper)
    result = dict(length=ruler_mm(paper), calibrated=current is not None, shifts=current)
    if action == 'status':
        return result
    if action == 'clear':
        with session._lock:
            profile(dev,0,paper,None)
        return dict(length=ruler_mm(paper), calibrated=False, shifts=None)
    if action == 'manual':
        if not isinstance(shifts,(list,tuple)) or len(shifts) != 4:
            raise ValueError('请输入上、下两处的横纵偏移（共 4 个毫米数）。')
        values = output_calibration(*shifts,paper)
        with session._lock:
            profile(dev,0,paper,values)
        return dict(length=ruler_mm(paper), calibrated=True, shifts=values, source='manual')
    if action in ('print','export'):
        if action == 'export':
            if not path or Path(path).suffix.lower() != '.pdf':
                raise ValueError('请选择 PDF 保存路径。')
            Path(path).write_bytes(make_sheet(paper).read_bytes())
        else:
            print_pdf(session.local_preferences.printer_bridge(),printer.strip(),make_sheet(paper),paper,mode='simplex')
        return result
    if action not in ('scan','import') or not measured:
        raise ValueError('请先确认测试纸横纵两条线的长度。')
    if action == 'import' and not path:
        raise ValueError('请选择扫描或拍摄后的校准纸。')
    if action == 'import' and path.lower().endswith('.pdf'):
        import fitz
        with fitz.open(path) as pdf:
            if any('GradeDesk   TOP' in page.get_text() and not page.get_images() for page in pdf):
                raise ValueError('这是未扫描的测试纸。请先打印并扫描或拍照，再导入。')
    pages = capture(session,paper,False) if action == 'scan' else load_pages(path)
    values, info = read_calibration_detail(pages,paper)
    with session._lock:
        if dev.get('scanner_profile') != session.local_preferences.devices.get('scanner_profile'):
            raise ValueError('扫描设备已变更，请重新校准。')
        profile(dev,0,paper,values)
    return dict(result,calibrated=True,shifts=values,source=info.get('source'),rotated=info.get('rotated',0))
