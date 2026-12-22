"""Share device connections across projects and protect API settings per OS user."""
import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import uuid
import zlib

KEYCHAIN_SERVICE = 'GradeDesk'
_KEYCHAIN_INLINE_LIMIT = 3000


DEVICE_PAIRS = (('print_exe','printer_name'),('scanner_exe','scanner_profile'))
DEVICE_FIELDS = ('scan_dpi', 'hanvon_quality')
MODEL_FIELDS = (
    'provider','url','model','key','qwen_stream',
    'rev_provider','rev_url','rev_model','rev_key','rev_output','rev_stream','dual_enabled','dual_scope',
    'ocr_enabled','ocr_model','ocr_url','ocr_key',
    'mode_connection','mode_flash_key','mode_relay_key','mode_relay_url','legacy_grade',
    'call_limit','token_limit','timeout_seconds','max_output_tokens','parallel_limit',
)


def _read_dict(path):
    try:
        with Path(path).open(encoding='utf-8-sig') as stream:
            data=json.load(stream)
        return data if isinstance(data,dict) else {}
    except (OSError,ValueError):
        return {}


def _complete_devices(settings):
    if not isinstance(settings,dict):
        return {}
    pairs={}
    for fields in DEVICE_PAIRS:
        values=[settings.get(field) for field in fields]
        if all(isinstance(value,str) and value.strip() for value in values):
            pairs.update(zip(fields,(value.strip() for value in values)))
    # WebScan connects directly and has no paired console executable.
    if 'scanner_profile' not in pairs and settings.get('scanner_profile'):
        from core.hanvon_webscan import PROFILE, DRIVER_UI
        if settings['scanner_profile'] in (PROFILE, DRIVER_UI):
            pairs['scanner_profile'] = settings['scanner_profile']
    for field in DEVICE_FIELDS:
        value=settings.get(field)
        if isinstance(value,str) and value.strip():
            pairs[field]=value.strip()
    return pairs


def _windows_cipher(data, *, decrypt=False):
    if os.name!='nt':
        raise OSError('保存 API 密钥需要 Windows 用户加密功能。')
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_=[('size',wintypes.DWORD),('data',ctypes.POINTER(ctypes.c_ubyte))]

    buffer=(ctypes.c_ubyte*len(data)).from_buffer_copy(data)
    source=Blob(len(data),buffer)
    result=Blob()
    crypt=ctypes.WinDLL('crypt32',use_last_error=True)
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    get=crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    description=ctypes.c_void_p if decrypt else wintypes.LPCWSTR
    get.argtypes=[ctypes.POINTER(Blob),description,ctypes.POINTER(Blob),ctypes.c_void_p,
                  ctypes.c_void_p,wintypes.DWORD,ctypes.POINTER(Blob)]
    get.restype=wintypes.BOOL
    kernel.LocalFree.argtypes=[ctypes.c_void_p]
    kernel.LocalFree.restype=ctypes.c_void_p
    # CRYPTPROTECT_UI_FORBIDDEN, with the default current-user scope.
    if not get(ctypes.byref(source),None,None,None,None,1,ctypes.byref(result)):
        raise OSError('Windows 无法处理本机 API 密钥。请检查当前 Windows 账户。')
    try:
        return ctypes.string_at(result.data,result.size)
    finally:
        kernel.LocalFree(result.data)


def _keychain_account(path):
    return hashlib.sha256(str(Path(path).resolve()).encode('utf-8')).hexdigest()[:32]


class _KeychainItemNotFoundError(OSError):
    """Raised only when macOS Keychain definitively confirms the item does not exist (exit 44)."""


def _macos_keychain_write_one(account, encoded_value):
    cmd = f'add-generic-password -U -s {KEYCHAIN_SERVICE} -a {account} -w {encoded_value}\n'
    try:
        result = subprocess.run(['/usr/bin/security', '-i'], input=cmd, capture_output=True, text=True, timeout=10)
    except subprocess.TimeoutExpired as exc:
        raise OSError('macOS 钥匙串保存超时，请检查登录钥匙串是否已解锁。') from exc
    if result.returncode != 0:
        raise OSError('macOS 钥匙串无法保存本机 API 密钥。请检查登录钥匙串是否已解锁。')


def _macos_keychain_read_raw(account):
    try:
        result = subprocess.run(
            ['/usr/bin/security', 'find-generic-password', '-s', KEYCHAIN_SERVICE, '-a', account, '-w'],
            capture_output=True, text=True, timeout=10,
        )
    except subprocess.TimeoutExpired as exc:
        raise OSError('macOS 钥匙串读取超时，请检查登录钥匙串是否已解锁。') from exc
    if result.returncode != 0:
        stderr_lower = (result.stderr or '').lower()
        if result.returncode == 44 or 'could not be found' in stderr_lower:
            raise _KeychainItemNotFoundError('macOS 钥匙串中未找到本机 API 密钥记录。')
        raise OSError('macOS 钥匙串无法读取本机 API 密钥。')
    return result.stdout.strip()


def _macos_keychain_delete_one(account) -> bool:
    try:
        res = subprocess.run(
            ['/usr/bin/security', 'delete-generic-password', '-s', KEYCHAIN_SERVICE, '-a', account],
            capture_output=True, text=True, timeout=10,
        )
        stderr_lower = (res.stderr or '').lower()
        return res.returncode in (0, 44) or 'could not be found' in stderr_lower
    except subprocess.TimeoutExpired:
        return False


def _parse_chunk_accounts(raw_header: bytes, account: str) -> list[str]:
    if raw_header.startswith(b'GDCHUNK2:'):
        parts = raw_header.decode('ascii').split(':')
        if len(parts) != 3:
            raise ValueError('钥匙串分块头格式损坏')
        gen, count = parts[1], int(parts[2])
        return [f'{account}:g{gen}:{idx}' for idx in range(count)]
    if raw_header.startswith(b'GDCHUNK:'):
        count = int(raw_header.split(b':', 1)[1].decode('ascii'))
        return [f'{account}:{idx}' for idx in range(count)]
    return []


def _probe_master_chunk_accounts(account: str) -> tuple[str, list[str]]:
    """Return ('ok', chunks), ('missing', []), or ('unknown', []) when readback itself failed/timed out."""
    try:
        head = base64.b64decode(_macos_keychain_read_raw(account), validate=True)
        return 'ok', _parse_chunk_accounts(head, account)
    except _KeychainItemNotFoundError:
        return 'missing', []
    except Exception:
        return 'unknown', []


def _existing_chunk_accounts(account: str) -> list[str]:
    _, chunks = _probe_master_chunk_accounts(account)
    return chunks


def _macos_keychain_store(
    account,
    data,
    *,
    extra_old_chunks=(),
    had_prior_account=False,
    on_pending_state=None,
) -> tuple[list[str], list[str]]:
    """Commit the profile and return active chunks separately from failed deletions."""
    old_chunks = list(dict.fromkeys([*_existing_chunk_accounts(account), *(extra_old_chunks or ())]))
    payload = base64.b64encode(data).decode('ascii')
    if len(payload) > _KEYCHAIN_INLINE_LIMIT:
        payload = base64.b64encode(b'GDZ1' + zlib.compress(data, level=9)).decode('ascii')

    if len(payload) <= _KEYCHAIN_INLINE_LIMIT:
        # Pre-register master account BEFORE writing so even an interrupted first-time save is discoverable & cleanable.
        if callable(on_pending_state):
            on_pending_state(account, old_chunks)
        try:
            _macos_keychain_write_one(account, payload)
        except Exception:
            try:
                live_val = _macos_keychain_read_raw(account)
            except _KeychainItemNotFoundError:
                if callable(on_pending_state) and not had_prior_account:
                    on_pending_state(None, old_chunks)
                raise
            except Exception:
                # Double timeout (write + readback): keep pre-registered models_keychain so restart/clear_models works.
                raise
            if live_val != payload:
                raise
            # Master account actually committed payload before subprocess timed out!
        uncleaned_old = [stale for stale in old_chunks if not _macos_keychain_delete_one(stale)]
        return [], uncleaned_old

    gen = uuid.uuid4().hex[:8]
    while f'{account}:g{gen}:0' in old_chunks:
        gen = uuid.uuid4().hex[:8]
    chunks = [payload[i:i + _KEYCHAIN_INLINE_LIMIT] for i in range(0, len(payload), _KEYCHAIN_INLINE_LIMIT)]
    new_chunk_accounts = [f'{account}:g{gen}:{idx}' for idx in range(len(chunks))]
    # Pre-register all new chunk names BEFORE writing chunk 0 so early timeouts never leave untracked orphans.
    if callable(on_pending_state):
        on_pending_state(
            account if had_prior_account else None,
            list(dict.fromkeys([*old_chunks, *new_chunk_accounts])),
        )
    attempted_chunks: list[str] = []
    master_write_attempted = False
    try:
        for acct, chunk in zip(new_chunk_accounts, chunks):
            attempted_chunks.append(acct)
            _macos_keychain_write_one(acct, chunk)
            if _macos_keychain_read_raw(acct) != chunk:
                raise OSError('macOS 钥匙串分块写入校验未通过。')
        if callable(on_pending_state):
            on_pending_state(account, list(dict.fromkeys([*old_chunks, *new_chunk_accounts])))
        header = base64.b64encode(f'GDCHUNK2:{gen}:{len(chunks)}'.encode('ascii')).decode('ascii')
        master_write_attempted = True
        _macos_keychain_write_one(account, header)
    except Exception:
        if not master_write_attempted:
            # Failure occurred before master pointer was touched; delete every attempted chunk (including the timed-out one).
            uncleaned = [acct for acct in attempted_chunks if not _macos_keychain_delete_one(acct)]
            if callable(on_pending_state):
                on_pending_state(
                    account if had_prior_account else None,
                    list(dict.fromkeys([*old_chunks, *uncleaned])),
                )
            raise
        # Master write was attempted. Probe live master pointer before touching ANY chunk:
        probe_state, live_chunks = _probe_master_chunk_accounts(account)
        live_set = set(live_chunks)
        if probe_state == 'ok' and live_set == set(new_chunk_accounts):
            pass  # Master committed before timeout
        elif probe_state in ('ok', 'missing'):
            uncleaned = [
                acct for acct in attempted_chunks
                if acct not in live_set and not _macos_keychain_delete_one(acct)
            ]
            if callable(on_pending_state):
                keep_acct = account if (had_prior_account or probe_state == 'ok') else None
                on_pending_state(keep_acct, list(dict.fromkeys([*old_chunks, *uncleaned])))
            raise
        else:
            # Indeterminate state (e.g. consecutive write + readback timeout): keep all chunks tracked & intact.
            raise

    uncleaned_old = [
        stale for stale in old_chunks
        if stale not in new_chunk_accounts and not _macos_keychain_delete_one(stale)
    ]
    return new_chunk_accounts, uncleaned_old


def _macos_keychain_load(account):
    raw_b64 = _macos_keychain_read_raw(account)
    try:
        raw = base64.b64decode(raw_b64, validate=True)
        chunk_accounts = _parse_chunk_accounts(raw, account)
        if chunk_accounts:
            joined = ''.join(_macos_keychain_read_raw(acct) for acct in chunk_accounts)
            raw = base64.b64decode(joined, validate=True)
        if raw.startswith(b'GDZ1'):
            return zlib.decompress(raw[4:])
        return raw
    except zlib.error as exc:
        raise ValueError('macOS 钥匙串中的模型配置解压失败，请重新保存配置。') from exc


def _macos_keychain_delete(account, *, extra_chunks=()) -> tuple[bool, bool, list[str]]:
    targets = list(dict.fromkeys([*_existing_chunk_accounts(account), *(extra_chunks or ())]))
    uncleaned_chunks = [acct for acct in targets if not _macos_keychain_delete_one(acct)]
    master_deleted = _macos_keychain_delete_one(account)
    return bool(master_deleted and not uncleaned_chunks), bool(master_deleted), uncleaned_chunks


class LocalPreferences:
    def __init__(self,path):
        self.path=Path(path)
        data=_read_dict(path)
        self.devices=_complete_devices(data.get('devices'))
        if 'printer_name' not in self.devices and data.get('pdf_printer'):
            self.devices['printer_name']=data['pdf_printer']

    def printer_bridge(self):
        import shutil
        if os.name!='nt':
            return self.devices.get('print_exe') or shutil.which('lp') or ''
        paths=[Path(self.devices.get('print_exe',''))]
        paths.extend(Path(os.environ[k])/'SumatraPDF/SumatraPDF.exe'
                     for k in ('LOCALAPPDATA','ProgramFiles','ProgramFiles(x86)') if k in os.environ)
        return next((str(p) for p in paths if p.is_file()),'')


    def _update(self,**changes):
        from core.project_store import write_json_atomic
        write_json_atomic(self.path,{**_read_dict(self.path),**changes})

    def grade_routes(self):
        value=_read_dict(self.path).get('grade_routes',{})
        return value if isinstance(value,dict) else {}

    def save_grade_routes(self,routes):
        self._update(grade_routes=routes)

    def save_devices(self,settings):
        stored=_complete_devices(_read_dict(self.path).get('devices'))
        devices={**self.devices,**stored,**_complete_devices(settings)}
        if devices!=stored:
            self._update(devices=devices)
        self.devices=devices

    def inherit_devices(self,settings):
        """An older project can fill an unset connection without changing a saved one."""
        available=_complete_devices(settings)
        inherited={}
        for exe,name in DEVICE_PAIRS:
            if name not in self.devices and exe not in self.devices and exe in available and Path(available[exe]).is_file():
                inherited.update({exe:available[exe],name:available[name]})
        if inherited:
            self.save_devices(inherited)
        return bool(inherited)

    def inherit_recent_devices(self,index):
        if all(pair[0] in self.devices for pair in DEVICE_PAIRS):
            return
        from core.app_state import read_recent_projects
        for entry in read_recent_projects(index):
            project=_read_dict(entry['path'])
            if project.get('version') in (1,2):
                self.inherit_devices(project.get('settings'))
            if all(pair[0] in self.devices for pair in DEVICE_PAIRS):
                break

    def marks(self):
        from core.marks import mark_options
        return mark_options(_read_dict(self.path).get('marks'))

    def save_marks(self,options):
        from core.marks import mark_options
        self._update(marks=mark_options(options))

    def equipment(self):
        value=_read_dict(self.path).get('equipment')
        if not isinstance(value,dict) or not isinstance(value.get('items'),list):return None
        return value

    def save_equipment(self,items,paper):
        self._update(equipment=dict(items=list(items),paper=list(paper)))

    def working_class_id(self):
        value=_read_dict(self.path).get('working_class_id')
        return value if isinstance(value,str) else None

    def set_working_class_id(self,class_id):
        if self.working_class_id()!=class_id:
            self._update(working_class_id=class_id)

    def save_models(self,profile):
        data=json.dumps(profile,ensure_ascii=False,separators=(',',':')).encode()
        if os.name=='nt':
            sealed=base64.b64encode(_windows_cipher(data)).decode('ascii')
            self._update(models_dpapi=sealed)
            return
        if sys.platform=='darwin':
            from core.project_store import write_json_atomic
            account=_keychain_account(self.path)
            cur_stored=_read_dict(self.path)
            had_prior=cur_stored.get('models_keychain') is not None
            prev_chunks=cur_stored.get('models_keychain_chunks') or []
            if not isinstance(prev_chunks,list):
                prev_chunks=[]

            def _sync_pending(acct_val, chunks_val):
                snap=_read_dict(self.path)
                if acct_val is None:
                    snap.pop('models_keychain',None)
                else:
                    snap['models_keychain']=acct_val
                if chunks_val:
                    snap['models_keychain_chunks']=list(chunks_val)
                else:
                    snap.pop('models_keychain_chunks',None)
                write_json_atomic(self.path,snap)

            active_chunks, pending_chunks = _macos_keychain_store(
                account,
                data,
                extra_old_chunks=prev_chunks,
                had_prior_account=had_prior,
                on_pending_state=_sync_pending,
            )
            snap=_read_dict(self.path)
            snap.pop('models_keychain_pending_master',None)
            if pending_chunks:
                snap['models_keychain_clear_pending'] = True
                snap['models_keychain_pending_count'] = len(pending_chunks)
            else:
                snap.pop('models_keychain_clear_pending', None)
                snap.pop('models_keychain_pending_count', None)
            snap['models_keychain']=account
            if active_chunks or pending_chunks:
                snap['models_keychain_chunks'] = active_chunks + pending_chunks
            else:
                snap.pop('models_keychain_chunks',None)
            write_json_atomic(self.path,snap)
            return
        raise OSError('保存 API 密钥需要 Windows 用户加密或 macOS 钥匙串功能。')

    def load_models(self):
        stored=_read_dict(self.path)
        if os.name!='nt' and sys.platform=='darwin':
            account=stored.get('models_keychain')
            if account is not None:
                try:
                    value=json.loads(_macos_keychain_load(str(account)))
                    if isinstance(value,dict):
                        return value
                except (OSError,TypeError,ValueError,zlib.error,subprocess.SubprocessError):
                    pass
                raise ValueError('无法解锁本机 API 设置。请在当前 macOS 账户重新保存。')
            if stored.get('models_dpapi') is not None:
                raise ValueError('无法解锁本机 API 设置。请在当前 macOS 账户重新保存。')
            return {}
        sealed=stored.get('models_dpapi')
        if sealed is None:
            return {}
        try:
            value=json.loads(_windows_cipher(base64.b64decode(sealed,validate=True),decrypt=True))
            if isinstance(value,dict):
                return value
        except (OSError,TypeError,ValueError):
            pass
        raise ValueError('无法解锁本机 API 设置。请在当前 Windows 账户重新保存。')

    def pending_cleanup_warning(self) -> str | None:
        stored = _read_dict(self.path)
        if not stored.get('models_keychain_clear_pending'):
            return None
        rem = stored.get('models_keychain_pending_count')
        if not isinstance(rem, int):
            rem = len(stored.get('models_keychain_chunks') or []) + bool(stored.get('models_keychain_pending_master'))
        return f'钥匙串仍有 {max(1, rem)} 项旧记录未清理。已保留追踪记录，下次保存或清除配置时会重试。'

    def clear_models(self, *, strict: bool = False) -> dict:
        stored=_read_dict(self.path)
        account=stored.pop('models_keychain',None)
        pending_master=stored.pop('models_keychain_pending_master',None)
        stored.pop('models_keychain_clear_pending',None)
        stored.pop('models_keychain_pending_count', None)
        extra_chunks=stored.pop('models_keychain_chunks',None)
        if not isinstance(extra_chunks,list):
            extra_chunks=[]
        stored.pop('models_dpapi',None)
        all_deleted=True
        master_deleted=True
        uncleaned_chunks:list[str]=[]
        if os.name!='nt' and sys.platform=='darwin':
            target_account=str(account or pending_master or _keychain_account(self.path))
            try:
                all_deleted,master_deleted,uncleaned_chunks=_macos_keychain_delete(target_account,extra_chunks=extra_chunks)
            except (OSError,subprocess.SubprocessError):
                uncleaned_chunks=list(extra_chunks)
                master_deleted=False
                all_deleted=False
            if uncleaned_chunks:
                stored['models_keychain_chunks']=uncleaned_chunks
                stored['models_keychain_clear_pending']=True
            if not master_deleted and (account or pending_master):
                stored['models_keychain_pending_master']=target_account
                stored['models_keychain_clear_pending']=True
        from core.project_store import write_json_atomic
        if self.path.exists() or not all_deleted:
            write_json_atomic(self.path,stored)
        rem_total=len(uncleaned_chunks)+(0 if master_deleted else 1)
        warning=(
            None
            if all_deleted
            else f'部分本机钥匙串记录清除未完成（剩余 {max(1, rem_total)} 项），已保留待清理追踪记录，可稍后再次清除或重新保存。'
        )
        if strict and not all_deleted:
            raise OSError(warning)
        return {
            'cleared':all_deleted,
            'remaining_chunks':len(uncleaned_chunks),
            'master_deleted':master_deleted,
            'warning':warning,
        }


def capture_models(app):
    fields={key:getattr(app,key).get() for key in MODEL_FIELDS}
    # Keep the last edit of the selected provider as well as inactive profiles.
    providers={**app.connections,fields['provider']:(fields['url'],fields['model'],fields['key'])}
    reviewers={**app.review_connections,
               fields['rev_provider']:tuple(fields[k] for k in ('rev_url','rev_model','rev_key','rev_output','rev_stream'))}
    return dict(fields=fields,providers=providers,reviewers=reviewers)


def apply_models(app,profile,provider_names):
    fields=profile.get('fields')
    if isinstance(fields,dict):
        for key in MODEL_FIELDS:
            variable=getattr(app,key)
            value=fields.get(key)
            if key=='call_limit' and value=='500' and 'parallel_limit' not in fields:value='自动'
            if key=='mode_connection' and value=='百炼官方 · 单 Key':
                from core.grading_modes import OFFICIAL
                value=OFFICIAL
            if type(value) is not type(variable.get()):
                continue
            if key in ('provider','rev_provider') and value not in provider_names:
                continue
            variable.set(value)
    for section,attribute,kinds in (('providers','connections',(str,str,str)),
                                    ('reviewers','review_connections',(str,str,str,str,bool))):
        choices=profile.get(section)
        if isinstance(choices,dict):
            setattr(app,attribute,{name:tuple(values) for name,values in choices.items()
                                  if name in provider_names and isinstance(values,(list,tuple))
                                  and tuple(map(type,values))==kinds})
    app.lastprovider=app.provider.get()
    app.last_review_provider=app.rev_provider.get()
