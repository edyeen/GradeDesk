"""Headless scanner capture pipeline shared by the local web backend."""
from __future__ import annotations

from pathlib import Path
import tempfile

from core.devices import scan
from core.engine import load_pages


def capture_scan(settings, paper, progress, duplex, cancel, *, scan_mode=None):
    """Acquire pages from the configured scanner channel without any GUI dependency."""
    mode = scan_mode or ('feeder_duplex' if duplex else 'profile')
    with tempfile.TemporaryDirectory(prefix='gradedesk_scan_', ignore_cleanup_errors=True) as directory:
        from core.hanvon_stack import HANVON_PROFILE, scan_stack
        from core.hanvon_webscan import DRIVER_UI, PROFILE, scan_web

        progress('扫描通道 · ' + settings.get('scanner_profile', ''))
        if settings.get('scanner_profile') in (PROFILE, DRIVER_UI):
            if settings['scanner_profile'] == PROFILE:
                from core.scan_quality import enhanced_scan
                return enhanced_scan(
                    scan_web, directory, paper, duplex, progress, settings.get('_notify_pages'), cancel
                )
            return scan_web(
                directory,
                paper,
                duplex,
                progress,
                settings.get('_notify_pages'),
                driver_ui=settings['scanner_profile'] == DRIVER_UI,
                cancel=cancel,
            )
        profile = settings.get('scanner_profile', '')
        if mode != 'flatbed' and (profile == HANVON_PROFILE or profile.startswith(('twain:', 'wia:'))):
            return scan_stack(
                settings['scanner_exe'],
                directory,
                paper,
                mode=='feeder_duplex',
                progress,
                profile,
                settings.get('_notify_pages'),
                cancel=cancel,
            )
        out = Path(directory) / 'scan.pdf'
        progress('扫描仪正在工作，等待驱动返回')
        if mode == 'flatbed':
            scan(settings.get('scanner_exe', ''), settings.get('scanner_profile', ''), out, paper,
                 source='flatbed', cancel=cancel)
        elif mode == 'feeder':
            scan(settings['scanner_exe'], settings['scanner_profile'], out, paper,
                 source='feeder', cancel=cancel)
        elif mode == 'feeder_duplex':
            scan(settings['scanner_exe'], settings['scanner_profile'], out, paper,
                 duplex=True, source='duplex', cancel=cancel)
        else:
            scan(settings.get('scanner_exe', ''), settings.get('scanner_profile', ''), out, paper,
                 duplex=duplex, cancel=cancel)
        progress('扫描完成，正在读取页面')
        return load_pages(str(out))
