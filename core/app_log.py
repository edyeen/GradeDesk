"""Privacy-safe rotating file logging and shareable diagnostics for GradeDesk."""
from __future__ import annotations

from collections import deque
from collections.abc import Iterable
from datetime import datetime
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import platform
import re
import sys
import threading
import traceback
from typing import Any

from core.version import APP_VERSION

MAX_LOG_BYTES = 2 * 1024 * 1024
BACKUP_COUNT = 4

_LOCK = threading.Lock()
_SECRET_LOCK = threading.Lock()
_CONFIGURED_LOGGERS: dict[str, Path] = {}
_RUNTIME_SECRETS: set[str] = set()
_HOOKS_INSTALLED = False

_BEARER_RE = re.compile(r'(?i)(bearer\s+)([A-Za-z0-9._~+/=-]{8,})')
_QUERY_SECRET_RE = re.compile(r'(?i)((?:[?&](?:token|api[_-]?key|access[_-]?token|key|secret)|#local)=)([^&\s"\']+)')
_HEADER_SECRET_RE = re.compile(
    r'(?i)(\b(?:authorization|x-api-key|api[_-]?key|access[_-]?token|token|secret)["\']?'
    r'\s*[:=]\s*["\']?(?:bearer\s+)?)([^\s"\',;}{&]+)'
)
_KNOWN_KEY_RE = re.compile(
    r'\b(?:sk-[A-Za-z0-9_-]{12,}|AIza[0-9A-Za-z_-]{20,}|gh[opusr]_[A-Za-z0-9]{16,}|xox[baprs]-[A-Za-z0-9-]{12,})\b'
)


def log_dir() -> Path:
    """Return the writable per-user directory for rotating application logs."""
    override = os.environ.get('GRADEDESK_LOG_DIR', '').strip()
    if override:
        return Path(override).expanduser()
    base = Path(os.environ.get('LOCALAPPDATA') or (Path.home() / '.cache'))
    return base / 'GradeDesk' / 'logs'


def register_secret(value: str | None) -> None:
    """Register a runtime secret (e.g. session token) so it is always redacted."""
    if not value or len(value) < 6:
        return
    with _SECRET_LOCK:
        _RUNTIME_SECRETS.add(value)


def _collapse_user_paths(text: str) -> str:
    replacements: list[tuple[str, str]] = []
    local_app = os.environ.get('LOCALAPPDATA', '').strip()
    if local_app:
        replacements.append((local_app, '%LOCALAPPDATA%'))
    try:
        home = str(Path.home())
        if home and len(home) > 2:
            replacements.append((home, '~'))
    except RuntimeError:
        pass
    replacements.sort(key=lambda pair: len(pair[0]), reverse=True)
    out = text
    for raw, alias in replacements:
        if raw in out:
            out = out.replace(raw, alias)
        alt = raw.replace('\\', '/')
        if alt != raw and alt in out:
            out = out.replace(alt, alias)
    return out


def redact_text(text: Any, extra_secrets: Iterable[str] = ()) -> str:
    """Scrub credentials, session tokens, and user home paths from a log string."""
    out = str(text if text is not None else '')
    if not out:
        return ''
    with _SECRET_LOCK:
        secrets_snapshot = tuple(_RUNTIME_SECRETS)
    for secret in (*secrets_snapshot, *extra_secrets):
        if secret and len(secret) >= 6 and secret in out:
            out = out.replace(secret, '[REDACTED]')
    out = _BEARER_RE.sub(r'\1[REDACTED]', out)
    out = _QUERY_SECRET_RE.sub(r'\1[REDACTED]', out)
    out = _HEADER_SECRET_RE.sub(r'\1[REDACTED]', out)
    out = _KNOWN_KEY_RE.sub('[REDACTED_KEY]', out)
    out = _collapse_user_paths(out)
    return out


def format_exception_safe(exc: BaseException, *, max_frames: int = 12) -> str:
    """Keep types and code locations. Exception messages may include student work."""
    parts: list[str] = []
    chain = traceback.TracebackException.from_exception(exc)
    depth = 0
    while chain is not None and depth < 4:
        exc_name = chain.exc_type.__name__ if chain.exc_type else 'Exception'
        frames = [
            f'{Path(frame.filename).name}:{frame.lineno} {frame.name}'
            for frame in chain.stack[-max_frames:]
        ]
        parts.append(f'{exc_name} @ {" -> ".join(frames)}' if frames else exc_name)
        chain = chain.__cause__ or chain.__context__
        depth += 1
    return ' | caused by: '.join(parts)


class RedactingFormatter(logging.Formatter):
    """Formatter that guarantees all rendered log records pass through redact_text."""

    def __init__(self):
        super().__init__(
            fmt='%(asctime)s [%(levelname)s] %(name)s: %(message)s',
            datefmt='%Y-%m-%d %H:%M:%S',
        )

    def format(self, record: logging.LogRecord) -> str:
        saved_exc = record.exc_info
        saved_text = record.exc_text
        try:
            if saved_exc and saved_exc[1] is not None:
                record.exc_info = None
                record.exc_text = None
                rendered = super().format(record)
                return f'{redact_text(rendered)} | {format_exception_safe(saved_exc[1])}'
            return redact_text(super().format(record))
        finally:
            record.exc_info = saved_exc
            record.exc_text = saved_text


def _resolve_level(level: str | int | None) -> int:
    if isinstance(level, int):
        return level
    name = (level or os.environ.get('GRADEDESK_LOG_LEVEL') or 'INFO').strip().upper()
    return getattr(logging, name, logging.INFO)


def _install_exception_hooks(logger: logging.Logger) -> None:
    global _HOOKS_INSTALLED
    if _HOOKS_INSTALLED:
        return
    _HOOKS_INSTALLED = True

    prev_sys_hook = sys.excepthook

    def _sys_hook(exc_type, exc_value, exc_tb):
        if exc_value is not None and not issubclass(exc_type, KeyboardInterrupt):
            logger.error('未捕获主线程异常: %s', format_exception_safe(exc_value))
        prev_sys_hook(exc_type, exc_value, exc_tb)

    sys.excepthook = _sys_hook

    if hasattr(threading, 'excepthook'):
        prev_thread_hook = threading.excepthook

        def _thread_hook(args):
            if args.exc_value is not None:
                tname = getattr(args.thread, 'name', 'worker')
                logger.error('后台线程(%s)未捕获异常: %s', tname, format_exception_safe(args.exc_value))
            prev_thread_hook(args)

        threading.excepthook = _thread_hook


def configure_logging(
    component: str = 'backend',
    *,
    secret_tokens: Iterable[str] = (),
    level: str | int | None = None,
) -> logging.Logger:
    """Configure idempotent rotating file logging for the given component."""
    for tok in secret_tokens:
        register_secret(tok)

    resolved_level = _resolve_level(level)
    target_dir = log_dir()
    target_file = target_dir / f'{component}.log'

    with _LOCK:
        root_logger = logging.getLogger('gradedesk')
        uv_logger = logging.getLogger('uvicorn.error')
        root_logger.setLevel(resolved_level)
        root_logger.propagate = False

        # Both loggers must share a single open file and rotation lock, especially on Windows.
        for handler in list(root_logger.handlers):
            if getattr(handler, '_gradedesk_component', None) == component:
                if _CONFIGURED_LOGGERS.get(component) == target_file:
                    handler.setLevel(resolved_level)
                    if component == 'backend':
                        uv_logger.addHandler(handler)
                    return root_logger
                root_logger.removeHandler(handler)
                uv_logger.removeHandler(handler)
                try:
                    handler.close()
                except OSError:
                    pass

        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(
                target_file,
                maxBytes=MAX_LOG_BYTES,
                backupCount=BACKUP_COUNT,
                encoding='utf-8',
            )
            handler.setLevel(resolved_level)
            handler.setFormatter(RedactingFormatter())
            handler._gradedesk_component = component  # type: ignore[attr-defined]
            root_logger.addHandler(handler)
            _CONFIGURED_LOGGERS[component] = target_file

            if component == 'backend':
                uv_logger.addHandler(handler)
        except OSError:
            # Never prevent app startup if log directory is temporarily unwritable.
            pass

        _install_exception_hooks(root_logger)
        return root_logger


def close_logging() -> None:
    """Close and detach GradeDesk file handlers (safe for shutdown and Windows tests)."""
    with _LOCK:
        handlers = set()
        for logger_name in ('gradedesk', 'uvicorn.error'):
            lg = logging.getLogger(logger_name)
            for handler in list(lg.handlers):
                if hasattr(handler, '_gradedesk_component'):
                    lg.removeHandler(handler)
                    handlers.add(handler)
        for handler in handlers:
            try:
                handler.close()
            except OSError:
                pass
        _CONFIGURED_LOGGERS.clear()


def get_logger(module_name: str) -> logging.Logger:
    """Return a child logger under the gradedesk namespace."""
    clean = module_name.removeprefix('gradedesk.').strip('.') or 'core'
    return logging.getLogger(f'gradedesk.{clean}')


def _tail_lines(path: Path, max_lines: int) -> list[str]:
    if not path.is_file():
        return []
    limit = max(1, min(1000, int(max_lines)))
    buf: deque[str] = deque(maxlen=limit)
    try:
        with path.open('r', encoding='utf-8', errors='replace') as stream:
            for line in stream:
                buf.append(redact_text(line.rstrip('\r\n')))
    except OSError:
        return []
    return list(buf)


def read_recent_logs(max_lines: int = 200) -> dict[str, Any]:
    """Return metadata for log files and redacted recent lines for UI display."""
    folder = log_dir()
    files: list[dict[str, Any]] = []
    if folder.is_dir():
        for path in sorted(folder.glob('*.log*'), key=lambda p: p.name):
            if not re.fullmatch(r'(backend|launcher)\.log(?:\.\d+)?', path.name) or not path.is_file():
                continue
            try:
                st = path.stat()
            except OSError:
                continue
            files.append({
                'name': path.name,
                'size_bytes': st.st_size,
                'updated_at': datetime.fromtimestamp(st.st_mtime).strftime('%Y-%m-%d %H:%M:%S'),
            })
    return {
        'log_dir': str(folder),
        'log_dir_display': redact_text(str(folder)),
        'files': files,
        'entries': {
            'backend': _tail_lines(folder / 'backend.log', max_lines),
            'launcher': _tail_lines(folder / 'launcher.log', max_lines),
        },
    }


def _ocr_cache_summary() -> str:
    try:
        from core.ocr_setup import find_local_models, ocr_model_dir
        found = find_local_models()
        kinds = sorted(k.split('.')[0].lower() for k in found)
        cache_dir = redact_text(str(ocr_model_dir()))
        if len(kinds) == 3:
            return f'已就绪 ({", ".join(kinds)}) @ {cache_dir}'
        if kinds:
            return f'部分就绪 ({", ".join(kinds)}) @ {cache_dir}'
        return f'未下载（首次使用离线 OCR 时按需下载至 {cache_dir}）'
    except Exception as exc:
        return f'检测失败 ({type(exc).__name__})'


def build_diagnostic_report(extra_info: dict[str, Any] | None = None, *, max_lines: int = 160) -> str:
    """Build a privacy-safe, shareable plain-text diagnostic report."""
    recent = read_recent_logs(max_lines=max_lines)
    lines = [
        '=== 纸羽 GradeDesk 脱敏运行诊断报告 ===',
        f'导出时间：{datetime.now().strftime("%Y-%m-%d %H:%M:%S")}',
        f'应用版本：{APP_VERSION}',
        f'操作系统：{platform.system()} {platform.release()} ({platform.machine()})',
        f'Python：{platform.python_version()} (frozen={bool(getattr(sys, "frozen", False))})',
        f'日志目录：{recent["log_dir_display"]}',
        f'本地 OCR 模型：{_ocr_cache_summary()}',
    ]
    if extra_info:
        for key, value in extra_info.items():
            lines.append(f'{key}：{redact_text(value)}')

    lines.append('')
    lines.append('--- 日志文件清单 ---')
    if recent['files']:
        for item in recent['files']:
            kb = item['size_bytes'] / 1024.0
            lines.append(f"  {item['name']} ({kb:.1f} KB, 更新于 {item['updated_at']})")
    else:
        lines.append('  （暂无日志文件）')

    for section, title in (('launcher', '启动器日志 (launcher.log)'), ('backend', '后端运行日志 (backend.log)')):
        lines.append('')
        lines.append(f'--- {title} 最近 {max_lines} 行 ---')
        section_lines = recent['entries'].get(section) or []
        if section_lines:
            lines.extend(section_lines)
        else:
            lines.append('  （暂无记录）')

    return '\n'.join(lines) + '\n'
