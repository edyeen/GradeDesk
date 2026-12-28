"""macOS ImageCaptureCore scanner bridge.

Only profiles prefixed with ``mac-ic:`` use this module. Windows WIA/TWAIN,
NAPS2 and Hanvon channels remain untouched.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from core.scan_control import check

PROFILE_PREFIX = 'mac-ic:'


def is_macos():
    return sys.platform == 'darwin'


def profile_name(name):
    return f'{PROFILE_PREFIX}{name}'


def profile_value(profile):
    return profile[len(PROFILE_PREFIX):] if isinstance(profile, str) and profile.startswith(PROFILE_PREFIX) else ''


def default_helper_path():
    """Only launch the companion built with this backend, never a saved executable."""
    if getattr(sys, 'frozen', False):
        base = Path(sys.executable).resolve().parent
    else:
        base = Path(__file__).resolve().parents[1] / 'build'
    helper = base / 'mac_scanner_helper'
    if base.is_symlink() or helper.is_symlink() or not helper.is_file() or not os.access(helper, os.X_OK):
        return ''
    return str(helper)


def run_helper(arguments, *, timeout=180, cancel=None, on_line=None):
    check(cancel)
    executable = default_helper_path()
    if not executable:
        raise RuntimeError('未找到 macOS 扫描 helper，请重新安装或运行构建脚本。')
    env = {**os.environ, 'LC_ALL': 'C', 'LANG': 'C'}
    process = subprocess.Popen(
        [executable, *arguments], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        encoding='utf-8', errors='replace', env=env,
    )
    deadline = time.monotonic() + timeout
    received = 0
    seen_lines = 0
    def dispatch(text):
        nonlocal seen_lines
        if on_line is None or not text:
            return
        if isinstance(text, bytes):
            text = text.decode('utf-8', errors='replace')
        lines = text.splitlines()
        for line in lines[seen_lines:]:
            on_line(line.strip())
        seen_lines = len(lines)
    try:
        while True:
            check(cancel)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError('扫描仪长时间没有响应，已停止本次任务。')
            try:
                stdout, stderr = process.communicate(timeout=min(0.25, remaining))
                dispatch(stderr)
                check(cancel)
                break
            except subprocess.TimeoutExpired as exc:
                # The helper logs each page on stderr. On macOS communicate()
                # keeps the accumulated bytes across successive timeouts.
                partial = exc.stderr or ''
                if arguments[0] == 'scan' and len(partial) > received:
                    received = len(partial)
                    dispatch(partial)
                    deadline = time.monotonic() + timeout
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.communicate(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()
    lines = [line.strip() for line in stdout.splitlines() if line.strip().startswith('{')]
    if not lines:
        detail = (stderr or stdout).strip().splitlines()
        raise RuntimeError(detail[-1] if detail else '扫描 helper 没有返回有效结果。')
    try:
        payload = json.loads(lines[-1])
    except ValueError as exc:
        raise RuntimeError('扫描 helper 返回了无效 JSON。') from exc
    if not isinstance(payload, dict):
        raise RuntimeError('扫描 helper 返回了无效结果。')
    if process.returncode != 0 or payload.get('ok') is not True:
        raise RuntimeError(str(payload.get('error') or '扫描失败。'))
    return payload


def detect(scanner_exe=''):
    """Return ImageCaptureCore scanner profiles without touching Windows detection."""
    if not is_macos():
        return []
    if not default_helper_path():
        return []
    payload = run_helper(['list', '--json', '--wait', '3'], timeout=20)
    result = []
    for item in payload.get('scanners', []):
        name = str(item.get('name', '')).strip()
        if not name:
            continue
        result.append((profile_name(name), str(item.get('note') or 'ImageCaptureCore 扫描仪')))
    return result


def _scan_files(directory, payload, unit, mode):
    files = payload.get('files')
    if not isinstance(files, list) or not files:
        raise RuntimeError('扫描没有产生可用页面。')
    if type(payload.get('pages')) is not int or len(files) != payload['pages']:
        raise RuntimeError('扫描页数与文件数量不一致，请核对原稿后重扫。')
    if payload.get('unit') != unit or payload.get('duplex') != mode:
        raise RuntimeError('扫描仪实际使用的进纸方式或单双面设置与请求不符。')
    if mode == 'on' and len(files) % 2:
        raise RuntimeError('双面扫描缺少正面或背面，请核对原稿后重扫。')
    if unit == 'flatbed' and len(files) != 1:
        raise RuntimeError('稿台单面扫描返回了多页，请重新扫描。')
    root = Path(directory).resolve()
    paths = []
    seen = set()
    for item in files:
        path = Path(item) if isinstance(item, str) else None
        if (not path or not path.is_absolute() or path.parent.resolve() != root or path.is_symlink()
                or path.suffix.lower() not in ('.jpg', '.jpeg') or not path.is_file()):
            raise RuntimeError('扫描页面缺失或文件位置异常，未导入本批次。')
        info = path.stat()
        identity = (info.st_dev, info.st_ino)
        if not info.st_size or info.st_nlink != 1 or identity in seen:
            raise RuntimeError('扫描页面为空或重复，未导入本批次。')
        seen.add(identity)
        paths.append(str(path))
    if {p.name for p in root.iterdir() if p.suffix.lower() in ('.jpg', '.jpeg')} != {Path(p).name for p in paths}:
        raise RuntimeError('扫描目录和页面清单不一致，请核对原稿后重扫。')
    return paths  # Preserve the order reported by ImageCaptureCore.


def scan_pages(profile, paper, duplex, progress, cancel=None, *, settings=None):
    """Scan through the macOS helper and return pages compatible with import flows."""
    check(cancel)
    name = profile_value(profile)
    if not name:
        raise ValueError('请先选择 macOS 扫描仪。')
    settings = settings or {}
    width, height = (paper or [210, 297])[:2]
    if not all(math.isfinite(float(value)) and float(value) > 0 for value in (width, height)):
        raise ValueError('扫描纸张的宽度和高度必须为正数。')
    dpi = int(settings.get('scan_dpi') or 300)
    unit = str(settings.get('scan_unit') or 'feeder')
    if unit not in ('feeder', 'flatbed') or unit == 'flatbed' and duplex:
        raise ValueError('请选择稿台单面或输稿器单双面扫描。')
    mode = 'on' if duplex else 'off'
    with tempfile.TemporaryDirectory(prefix='gradedesk_mac_scan_', ignore_cleanup_errors=True) as directory:
        progress('扫描通道 · ' + profile)
        import re
        page_re = re.compile(r'收到第 (\d+) 面')
        def on_line(line):
            match = page_re.search(line)
            if match:
                progress(f'已扫描 {match.group(1)} 面')
        payload = run_helper([
            'scan', '--json', '--output', directory, '--name', name,
            '--unit', unit, '--dpi', str(dpi), '--width', str(width), '--height', str(height),
            '--duplex', mode, '--wait', '3', '--settle', '3',
        ], timeout=300, cancel=cancel, on_line=on_line)
        check(cancel)
        files = _scan_files(directory, payload, unit, mode)
        progress('扫描完成，正在读取页面')
        from core.engine import load_pages
        pages = []
        for path in files:
            check(cancel)
            decoded = load_pages(path)
            if len(decoded) != 1:
                raise RuntimeError('扫描图片无法读取完整页面，未导入本批次。')
            pages.extend(decoded)
        check(cancel)
        notify = settings.get('_notify_pages')
        if callable(notify):
            notify(pages)
        return pages
