"""macOS ImageCaptureCore scanner bridge.

Only profiles prefixed with ``mac-ic:`` use this module. Windows WIA/TWAIN,
NAPS2 and Hanvon channels remain untouched.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

PROFILE_PREFIX = 'mac-ic:'
_HELPER_ENV = 'GRADEDESK_MAC_SCANNER_HELPER'


def is_macos():
    return sys.platform == 'darwin'


def profile_name(name):
    return f'{PROFILE_PREFIX}{name}'


def profile_value(profile):
    return profile[len(PROFILE_PREFIX):] if isinstance(profile, str) and profile.startswith(PROFILE_PREFIX) else ''


def default_helper_path():
    """Find the bundled helper first, then the source-tree development build."""
    configured = os.environ.get(_HELPER_ENV, '').strip()
    candidates = [Path(configured)] if configured else []
    base = Path(sys.executable).resolve().parent
    candidates.extend([
        base / 'mac_scanner_helper',
        base / 'Resources' / 'backend' / 'mac_scanner_helper',
        Path(__file__).resolve().parents[1] / 'desktop' / 'src-tauri' / 'resources' / 'backend' / 'mac_scanner_helper',
        Path(__file__).resolve().parents[1] / 'build' / 'mac_scanner_helper',
    ])
    return next((str(item) for item in candidates if item.is_file() and os.access(item, os.X_OK)), '')


def helper_path(settings=None):
    saved = (settings or {}).get('scanner_exe', '').strip()
    if saved and Path(saved).is_file() and os.access(saved, os.X_OK):
        return saved
    return default_helper_path()


def run_helper(arguments, *, timeout=180, cancel=None, helper=None):
    executable = helper or default_helper_path()
    if not executable or not Path(executable).is_file() or not os.access(executable, os.X_OK):
        raise RuntimeError('未找到 macOS 扫描 helper，请重新安装或运行构建脚本。')
    env = {**os.environ, 'LC_ALL': 'C', 'LANG': 'C'}
    process = subprocess.Popen(
        [executable, *arguments], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, env=env,
    )
    if cancel is None:
        stdout, stderr = process.communicate(timeout=timeout)
    else:
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            stdout, stderr = process.communicate()
            raise RuntimeError('扫描超时，已停止扫描任务。')
        if cancel.is_set() and process.poll() is None:
            process.terminate()
            try:
                stdout, stderr = process.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                stdout, stderr = process.communicate()
    lines = [line.strip() for line in stdout.splitlines() if line.strip().startswith('{')]
    if not lines:
        detail = (stderr or stdout).strip().splitlines()
        raise RuntimeError(detail[-1] if detail else '扫描 helper 没有返回有效结果。')
    try:
        payload = json.loads(lines[-1])
    except ValueError as exc:
        raise RuntimeError('扫描 helper 返回了无效 JSON。') from exc
    if not payload.get('ok'):
        raise RuntimeError(str(payload.get('error') or '扫描失败。'))
    return payload


def detect(scanner_exe=''):
    """Return ImageCaptureCore scanner profiles without touching Windows detection."""
    if not is_macos():
        return []
    helper = scanner_exe if scanner_exe and Path(scanner_exe).is_file() else default_helper_path()
    if not helper:
        return []
    payload = run_helper(['list', '--json', '--wait', '3'], timeout=20, helper=helper)
    result = []
    for item in payload.get('scanners', []):
        name = str(item.get('name', '')).strip()
        if not name:
            continue
        result.append((profile_name(name), str(item.get('note') or 'ImageCaptureCore 扫描仪')))
    return result


def scan_pages(profile, paper, duplex, progress, cancel=None, *, settings=None):
    """Scan through the macOS helper and return pages compatible with import flows."""
    name = profile_value(profile)
    if not name:
        raise ValueError('请先选择 macOS 扫描仪。')
    settings = settings or {}
    width, height = (paper or [210, 297])[:2]
    dpi = int(settings.get('scan_dpi') or 300)
    unit = str(settings.get('scan_unit') or 'feeder')
    if unit not in ('feeder', 'flatbed'):
        unit = 'feeder'
    mode = 'on' if duplex else 'off'
    with tempfile.TemporaryDirectory(prefix='gradedesk_mac_scan_', ignore_cleanup_errors=True) as directory:
        progress('扫描通道 · ' + profile)
        payload = run_helper([
            'scan', '--json', '--output', directory, '--name', name,
            '--unit', unit, '--dpi', str(dpi), '--width', str(width), '--height', str(height),
            '--duplex', mode, '--wait', '3', '--settle', '3',
        ], timeout=300, cancel=cancel, helper=helper_path(settings))
        files = [str(item) for item in payload.get('files', []) if Path(item).is_file()]
        if not files:
            raise RuntimeError('扫描没有产生可用页面。')
        progress('扫描完成，正在读取页面')
        from core.engine import load_pages
        pages = []
        for path in files:
            pages.extend(load_pages(path))
        notify = settings.get('_notify_pages')
        if callable(notify):
            notify(pages)
        return pages
