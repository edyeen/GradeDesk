"""Headless scanner capture pipeline shared by the local web backend."""
from __future__ import annotations

from pathlib import Path
import tempfile

from core.devices import scan
from core.engine import load_pages
from core.scan_control import check


def normalize_scan_mode(scan_mode, duplex):
    """Keep legacy profile selection, but never put duplex pages in a single-side queue."""
    if scan_mode is None or scan_mode == 'profile':
        return 'feeder_duplex' if duplex else 'profile'
    if scan_mode not in ('flatbed', 'feeder', 'feeder_duplex'):
        raise ValueError('不支持的扫描方式，请重新选择。')
    if (scan_mode == 'feeder_duplex') != duplex:
        raise ValueError('扫描方式与导入面不一致。正面或背面请分别单面扫描，双面交替导入请用输稿器双面扫描。')
    return scan_mode


def capture_scan(settings, paper, progress, duplex, cancel, *, scan_mode=None):
    """Acquire pages from the configured scanner channel without any GUI dependency."""
    mode = normalize_scan_mode(scan_mode, duplex)
    check(cancel)
    with tempfile.TemporaryDirectory(prefix='gradedesk_scan_', ignore_cleanup_errors=True) as directory:
        from core.hanvon_stack import HANVON_PROFILE, scan_stack
        from core.hanvon_webscan import DRIVER_UI, PROFILE, capture_webscan

        profile = settings.get('scanner_profile', '')
        if not profile or not profile.strip():
            raise ValueError('请先在设备设置中选择扫描仪或 NAPS2 配置。')
        live = settings.get('_naps2_live_folder')
        if live:
            if mode!='feeder' or duplex or not profile.startswith(('twain:', 'wia:')):
                raise ValueError('单面输稿器设置发生变化，已停止扫描。')
            directory = Path(live)/'driver'
            directory.mkdir()
        progress('扫描通道 · ' + profile)
        if mode == 'flatbed' and profile in (PROFILE, DRIVER_UI, HANVON_PROFILE):
            raise ValueError('汉王 HW-3125 专用通道仅支持输稿器。请改用输稿器扫描，或先在设备设置中选择带稿台的扫描仪。')
        if profile in (PROFILE, DRIVER_UI):
            return capture_webscan(settings, directory, paper, duplex, progress, cancel)
        if profile == HANVON_PROFILE or profile.startswith(('twain:', 'wia:')):
            return scan_stack(
                settings.get('scanner_exe', ''),
                directory,
                paper,
                duplex,
                progress,
                profile,
                settings.get('_notify_pages'),
                cancel=cancel,
                flatbed=mode == 'flatbed',
                **({'live':True} if live else {}),
            )
        out = Path(directory) / 'scan.pdf'
        progress('扫描仪正在工作，等待驱动返回')
        options = {'cancel': cancel} if cancel is not None else {}
        if duplex:
            options['duplex'] = True
        elif mode != 'profile':
            options['source'] = mode
        scan(settings.get('scanner_exe', ''), profile, out, paper, **options)
        check(cancel)
        progress('扫描完成，正在读取页面')
        pages = load_pages(str(out))
        check(cancel)
        return pages
