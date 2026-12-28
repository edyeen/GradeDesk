"""Write project snapshots atomically and recover unsigned drafts."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
import uuid
from threading import RLock

from core.image_store import AssetWriter, asset_directory, bind_image_refs, clean_assets, load_history


FIELDS = ('blank', 'context', 'questions', 'submissions', 'runs', 'records', 'notes', 'drafts')
PROJECT_VERSION = 2
_INLINE_LIMIT = 1_500_000
_HISTORY_FIELDS = ('records', 'response_cache')
_RUN_HISTORY_FIELDS = ('results', 'original_results', 'dual_review')
_STORE_LOCK = RLock()


def new_project():
    return {**{field: [] for field in FIELDS}, 'version': PROJECT_VERSION, 'notes': '', 'revision': 0}


def _read_json(path):
    with Path(path).open(encoding='utf-8-sig') as stream:
        return json.load(stream)


def _restore_history(project, path):
    relative = project.pop('history_ref', None)
    if relative is None:
        return
    details = json.loads(load_history(asset_directory(path), relative))
    if not isinstance(details, dict):
        raise ValueError('项目的批改历史格式不正确。')
    fields, run_details = details.get('project'), details.get('runs')
    runs = project.get('runs', [])
    if (not isinstance(fields, dict) or not isinstance(run_details, list) or not isinstance(runs, list)
        or set(fields) - set(_HISTORY_FIELDS) or len(run_details) != len(runs)):
        raise ValueError('批改历史和项目记录不匹配，请恢复同一份项目的资源文件夹。')
    for run, entry in zip(runs, run_details):
        if not isinstance(run, dict) or not isinstance(entry, dict) or set(entry) - set(_RUN_HISTORY_FIELDS):
            raise ValueError('项目的逐题批改历史格式不正确。')
        run.update(entry)
    project.update(fields)


def load_project(path, *, review_notice=None):
    with _STORE_LOCK:
        project = _read_json(path)
        if not isinstance(project, dict) or project.get('version') not in (1, PROJECT_VERSION):
            raise ValueError('不是支持的项目文件')
        if project['version'] == PROJECT_VERSION:
            _restore_history(project, path)
            bind_image_refs(project, asset_directory(path))
        for field in FIELDS:
            kind = str if field == 'notes' else list
            if not isinstance(project.setdefault(field, '' if kind is str else []), kind):
                raise ValueError(f'项目字段 {field} 格式不正确')
        project.setdefault('revision', 0)
        restore_review_edits(path, project, on_conflict=review_notice)
        from core.app_state import invalidate_print_jobs
        from core.layout import enforce_run_review_holds
        from core.review_position import restore_reliable_positions
        subs = project.get('submissions', ())
        for run in project.get('runs', ()):
            if isinstance(run, dict) and not run.get('comparison_only'):
                before_sigs = {
                    r.get('id'): (
                        r.get('verdict'),
                        bool(r.get('reviewed')),
                        bool(r.get('incomplete_review_hold')),
                        r.get('mark_box'),
                        bool(r.get('position_pending') or r.get('geometry_review')),
                    )
                    for r in run.get('results', ())
                    if isinstance(r, dict) and r.get('id')
                }
                if run.get('revision') == project['revision']:
                    from core.card_judge import restore_verified_cards
                    restore_verified_cards(run,project['questions'],(project.get('settings') or {}).get('paper'))
                enforce_run_review_holds(run)
                if run.get('revision') == project['revision']:
                    restore_reliable_positions(run, project['questions'], (project.get('settings') or {}).get('paper'))
                changed_faces = set()
                for r in run.get('results', ()):
                    if not isinstance(r, dict) or not r.get('id'):
                        continue
                    after_sig = (
                        r.get('verdict'),
                        bool(r.get('reviewed')),
                        bool(r.get('incomplete_review_hold')),
                        r.get('mark_box'),
                        bool(r.get('position_pending') or r.get('geometry_review')),
                    )
                    if before_sigs.get(r['id']) != after_sig and r.get('page') is not None:
                        changed_faces.add(int(r['page']))
                if changed_faces:
                    sub_idx = run.get('submission')
                    sub_bid = (
                        subs[sub_idx].get('batch_id')
                        if isinstance(sub_idx, int) and 0 <= sub_idx < len(subs) and isinstance(subs[sub_idx], dict)
                        else None
                    )
                    invalidate_print_jobs(
                        project,
                        faces=changed_faces,
                        batch_ids={sub_bid} if sub_bid else None,
                        revision=run.get('revision'),
                        reason='项目加载校验发现判分或批注状态变化，旧打印记录已过期',
                    )
        return project


def has_content(project):
    return any(project.get(key) for key in (*FIELDS, 'pending_scan'))


def project_id(project):
    if not project.get('project_id'):
        # Older copies of the same scanned project share their first batch ID.
        batches = project.get('batches', ())
        legacy = batches[0].get('id') if batches else None
        project['project_id'] = uuid.uuid5(uuid.NAMESPACE_URL, 'gradedesk:' + legacy).hex if legacy else uuid.uuid4().hex
    return project['project_id']


def _json_bytes(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8')


def _write_atomic(path, data, *, before_replace=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f'.{path.name}.', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        for delay in (0, .04, .12):
            if delay:
                time.sleep(delay)
            if before_replace is not None:
                before_replace()
            try:
                os.replace(name, path)
                break
            except PermissionError as exc:
                # OneDrive or a reader can hold a short-lived sharing lock.
                if getattr(exc, 'winerror', None) not in (32, 33) or delay == .12:
                    raise
    finally:
        Path(name).unlink(missing_ok=True)


def write_json_atomic(path, value):
    """Write ordinary local settings or the small review journal."""
    _write_atomic(Path(path), _json_bytes(value))


def _project_manifest(snapshot, assets):
    # Keep all page references in the main file. Move large grading records
    # and model logs to one compressed companion, without dropping any data.
    fields = {key: snapshot.pop(key) for key in _HISTORY_FIELDS if key in snapshot}
    runs = snapshot.get('runs', [])
    run_details = [{key: run.pop(key) for key in _RUN_HISTORY_FIELDS if key in run} for run in runs]
    history = _json_bytes({'project': fields, 'runs': run_details})
    lightweight = _json_bytes(snapshot)
    if len(lightweight) + len(history) > _INLINE_LIMIT:
        snapshot['history_ref'] = assets.write_history(history)
    else:
        snapshot.update(fields)
        for run, entry in zip(runs, run_details):
            run.update(entry)
    return _json_bytes(snapshot)


_UNSET = object()


def write_project(path, project, *, expected_base=None, expected_sidecar=_UNSET):
    """Commit a portable v2 project, then release in-memory Base64 copies."""
    target = Path(path).resolve()
    with _STORE_LOCK:
        if expected_sidecar is _UNSET:
            # 兼容未提供批注基线的旧调用方，也要防止准备资源期间发生外部写入。
            expected_sidecar = review_sidecar_signature(target)
        expected_base = check_review_save(target, expected_base, expected_sidecar=expected_sidecar)
        assets = AssetWriter(target)
        # These fields are already structured model/score records. Their page
        # images live in review_pages, so a save needn't walk every glyph box.
        opaque = {id(project[key]) for key in _HISTORY_FIELDS if key in project}
        opaque.update(id(run[key]) for run in project.get('runs', [])
                      for key in _RUN_HISTORY_FIELDS if key in run)

        def manifest_matches(base):
            # 只有实际删除旧资源时才复查，不遍历或重读仍在使用的图片。
            if base is None:
                return not target.exists()
            return _same_review_base(base, review_file_signature(target))

        def check_before_replace():
            if expected_base is None and target.exists():
                raise OSError('保存期间磁盘上的项目内容已变化，请另存为其他文件。')
            check_review_save(target, expected_base, expected_sidecar=expected_sidecar)

        try:
            snapshot = assets.snapshot(project, opaque)
            snapshot['version'] = PROJECT_VERSION
            manifest = _project_manifest(snapshot, assets)
            _write_atomic(target, manifest, before_replace=check_before_replace)
        except Exception:
            assets.discard_import(lambda: manifest_matches(expected_base))
            raise
        saved_stamp = _file_stamp(target.stat())
        saved_digest = _review_digest(target, saved_stamp)
        if saved_digest != hashlib.sha256(manifest).hexdigest():
            raise OSError('保存后磁盘上的项目内容已变化。请核对同步状态，或用「另存为」保留当前版本。')
        assets.bind_saved_pages()
        project['version'] = PROJECT_VERSION
        # The previous resources stay in place until the new manifest exists.
        saved = _base_fields(saved_stamp, saved_digest, project)
        clean_assets(assets.root, assets.keep, current=lambda: manifest_matches(saved))
        return saved


def _review_path(path):
    path=Path(path)
    return path.with_name(path.name+'.review.json')


def _file_stamp(stat):
    return stat.st_size,stat.st_mtime_ns,stat.st_ctime_ns,stat.st_ino


def _review_digest(path,stamp):
    # Windows 原地等长写入可保留整个 stamp，包括创建时间和文件编号。
    # stamp 只能辅助发现读取中的变化。每次核验都从磁盘流式计算，不跨操作复用摘要。
    is_sidecar = Path(path).name.endswith('.review.json')
    busy_msg = (
        '待合并的批注记录（.review.json）正在更新，请稍后重试。'
        if is_sidecar
        else '项目文件正在更新，请重试保存。'
    )
    with path.open('rb') as fp:
        if os.fstat(fp.fileno()).st_size!=stamp[0] or _file_stamp(path.stat())!=stamp:
            raise OSError(busy_msg)
        digest=hashlib.file_digest(fp,'sha256').hexdigest()
    if _file_stamp(path.stat())!=stamp:
        raise OSError(busy_msg)
    return digest


def review_file_signature(path,project=None):
    path=Path(path).resolve()
    stamp=_file_stamp(path.stat())
    return _base_fields(stamp, _review_digest(path,stamp), project)


def _base_fields(stamp,digest,project):
    base={'size':stamp[0],'mtime_ns':stamp[1],'sha256':digest}
    if project is not None:
        base.update(project_id=project.get('project_id'),revision=project.get('revision',0))
    return base


def _same_review_base(saved,current):
    if isinstance(saved,list):  # v1 only recorded size and time
        return saved==[current['size'],current['mtime_ns']]
    if not isinstance(saved,dict):
        return False
    return (saved.get('size')==current['size'] and bool(saved.get('sha256'))
            and saved['sha256']==current['sha256']
            and all(saved[k]==current[k] for k in ('project_id','revision') if k in saved and k in current))


def _read_review_edits(path,base,*,strict=False):
    try:
        with _review_path(path).open(encoding='utf-8') as fp:data=json.load(fp)
    except FileNotFoundError:
        return {}
    if (not isinstance(data,dict) or data.get('version') not in (1,2)
        or not _same_review_base(data.get('base'),base)):
        if strict:
            raise OSError('项目文件与待合并批注的基线不同。原批注记录已保留，请核对项目版本。')
        return {}
    return data['runs']


def review_sidecar_signature(path):
    """Return a content+stat signature for path.review.json, or None if absent."""
    sidecar = _review_path(Path(path).resolve())
    try:
        stamp = _file_stamp(sidecar.stat())
        digest = _review_digest(sidecar, stamp)
    except FileNotFoundError:
        return None
    return {'size': stamp[0], 'mtime_ns': stamp[1], 'sha256': digest}


def _same_sidecar_signature(saved, current):
    if saved is None or current is None:
        return saved is None and current is None
    return saved.get('size') == current.get('size') and bool(saved.get('sha256')) and saved['sha256'] == current.get('sha256')


def _check_sidecar(path, expected):
    if not _same_sidecar_signature(expected, review_sidecar_signature(path)):
        raise OSError('检测到其他程序更新了待合并的批注记录（.review.json）。原批注记录已保留，请先重新打开项目合并或使用「另存为」。')


def verify_review_snapshot(path, project, before, sidecar):
    """Only bind a classic editor to the versions seen before loading and any save prompt."""
    with _STORE_LOCK:
        base = review_file_signature(path, project)
        if not _same_review_base(before, base):
            raise OSError('打开期间项目文件已变化，请重新打开。')
        if not _same_sidecar_signature(sidecar, review_sidecar_signature(path)):
            raise OSError('打开期间复核记录（.review.json）已变化，请重新打开。')
        return base


def check_review_save(path, expected_base=None, *, expected_sidecar=_UNSET):
    """Check the save target and return its verified content baseline, if present."""
    if expected_sidecar is not _UNSET:
        _check_sidecar(path, expected_sidecar)
    if expected_base is None and not Path(path).exists() and not _review_path(path).exists():
        return None
    base = review_file_signature(path)
    if expected_base is not None and not _same_review_base(expected_base, base):
        raise OSError('磁盘上的项目内容已变化。请用「另存为」保存当前版本。')
    _read_review_edits(path, base, strict=True)
    return base


def _run_identity(run):
    return [run.get(k) for k in ('submission','revision','time','model','comparison_only')]


def write_review_edits(path,project,run,rows,*,expected_base=None,expected_sidecar=_UNSET):
    """Compatibility API returning only the main file signature."""
    base, _ = write_review_checkpoint(path,project,run,rows,expected_base=expected_base,
                                      expected_sidecar=expected_sidecar)
    return base


def write_review_checkpoint(path,project,run,rows,*,expected_base=None,expected_sidecar=_UNSET):
    """Commit changed results and return both baselines for the next classic edit."""
    with _STORE_LOCK:
        # 已持有内容基线时只用它准备临时文件，真正替换前必须从磁盘复核。
        # 这样每次松开鼠标只需流式读取一次旧版内嵌大图的项目。
        if isinstance(expected_base,dict) and expected_base.get('sha256'):
            base = _base_fields(_file_stamp(Path(path).stat()), expected_base['sha256'], project)
        else:
            base = review_file_signature(path,project)
        if expected_base is not None and not _same_review_base(expected_base,base):
            raise OSError('磁盘上的项目内容已变化，请先确认保存版本。')
        index=next((i for i,item in enumerate(project['runs']) if item is run),None)
        if index is None:
            raise ValueError('当前批改记录已变化，请重新选择试卷。')
        if expected_sidecar is _UNSET:
            expected_sidecar = review_sidecar_signature(path)
        else:
            _check_sidecar(path, expected_sidecar)
        runs=_read_review_edits(path,base,strict=True)
        current=runs.setdefault(str(index),{'identity':_run_identity(run),'rows':{}})
        if current['identity']!=_run_identity(run):
            raise ValueError('批改记录已变化，请先保存项目。')
        current['rows'].update({row['id']:row for row in rows})

        def check_before_replace():
            if not _same_review_base(base,review_file_signature(path,project)):
                raise OSError('原项目文件已在其他程序中更新，请先确认保存版本。')
            _check_sidecar(path, expected_sidecar)

        data = _json_bytes({'version':2,'base':base,'runs':runs})
        _write_atomic(_review_path(path), data, before_replace=check_before_replace)
        # 不重新采样可能已被其他窗口改写的文件，只认可自己的提交内容。
        return base, {'size': len(data), 'sha256': hashlib.sha256(data).hexdigest()}


def restore_review_edits(path,project,*,on_conflict=None):
    if not _review_path(path).exists():
        return
    try:
        runs=_read_review_edits(path,review_file_signature(path,project),strict=on_conflict is not None)
    except (OSError,ValueError,KeyError):
        if on_conflict is None:
            raise
        on_conflict('项目与旁边待合并的批注记录不匹配。旧批注记录仍在原位置。')
        return
    for index,change in runs.items():
        if not index.isdigit() or int(index)>=len(project['runs']):
            continue
        run=project['runs'][int(index)]
        if change['identity']!=_run_identity(run):
            continue
        rows=change['rows']
        for i,row in enumerate(run['results']):
            if row['id'] in rows:
                before = row
                after = rows[row['id']]
                if any(after.get(k) != before.get(k) for k in ('verdict', 'is_blank', 'mark_box', 'manual_mark', 'transcription')):
                    from core.app_state import invalidate_print_jobs
                    sub_idx = run.get('submission')
                    subs = project.get('submissions', ())
                    sub_bid = subs[sub_idx].get('batch_id') if isinstance(sub_idx, int) and 0 <= sub_idx < len(subs) else None
                    page = after.get('page', before.get('page'))
                    if sub_bid and page is not None:
                        invalidate_print_jobs(
                            project,
                            faces={int(page)},
                            batch_ids={sub_bid},
                            revision=run.get('revision'),
                            reason='合并外部教师批注后判分或位置已更新，需重新打印',
                        )
                run['results'][i]=after


def clear_review_edits(path):
    try:_review_path(path).unlink(missing_ok=True)
    except OSError:pass


def clear_review_edits_if_matches(path, expected_sidecar):
    """Remove path.review.json only if its exact content matches the merged baseline."""
    if expected_sidecar is None:
        return False
    try:
        with _STORE_LOCK:
            _check_sidecar(path, expected_sidecar)
            _review_path(path).unlink(missing_ok=True)
            return True
    except OSError:
        return False


def clear_merged_review_edits(path,project,expected_base=None):
    """Remove the old journal after Save As only if the new file contains it."""
    try:
        sidecar = review_sidecar_signature(path)
        if sidecar is None:
            return
        base=review_file_signature(path)
        if expected_base is not None and not _same_review_base(expected_base,base):
            return
        runs=_read_review_edits(path,base)
        if not runs:
            return
        for index,change in runs.items():
            if not index.isdigit() or int(index)>=len(project['runs']):
                return
            run=project['runs'][int(index)]
            if change['identity']!=_run_identity(run):
                return
            current={row['id']:row for row in run['results']}
            if any(current.get(key)!=row for key,row in change['rows'].items()):
                return
        if _same_review_base(base,review_file_signature(path)):
            clear_review_edits_if_matches(path,sidecar)
    except (OSError,ValueError):
        pass  # A newer or unreadable journal stays available at the old path.


def clear_draft(path, project):
    """Only clear the draft and its assets after the matching project is saved."""
    target = Path(path)
    if not target.exists() or not project.get('project_id'):
        return
    with _STORE_LOCK:
        try:
            if _review_path(target).exists():
                return
            before = review_file_signature(target)
            saved = _read_json(target)
            if (saved.get('project_id') == project['project_id']
                    and _same_review_base(before, review_file_signature(target))
                    and not _review_path(target).exists()):
                target.unlink()
                clean_assets(asset_directory(target), set(), current=lambda: not target.exists())
        except (OSError, ValueError):
            pass  # A retained draft is recoverable even if cleanup failed.
