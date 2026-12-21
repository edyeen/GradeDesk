"""Unified local Web + Python launcher for GradeDesk (macOS, Windows, Linux)."""
from __future__ import annotations

import argparse
import json
import multiprocessing
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from urllib import request
import webbrowser

import uvicorn

from core.app_log import close_logging, configure_logging, format_exception_safe, get_logger
from core.platform_utils import is_macos, is_windows, subprocess_window_kwargs
from core.version import APP_VERSION
from server.app import create_app
from server.main import _bind_socket


def find_frontend_dist() -> Path:
    """Locate compiled Web panel assets (desktop/dist) in frozen or source mode."""
    candidates: list[Path] = []
    meipass = getattr(sys, '_MEIPASS', None)
    if meipass:
        candidates.append(Path(meipass) / 'desktop' / 'dist')
    exe_dir = Path(sys.executable).resolve().parent
    candidates.extend([
        exe_dir / 'desktop' / 'dist',
        exe_dir / '_internal' / 'desktop' / 'dist',
        exe_dir.parent / 'Resources' / 'desktop' / 'dist',
        Path(__file__).resolve().parent / 'desktop' / 'dist',
    ])
    for candidate in candidates:
        if (candidate / 'index.html').is_file():
            return candidate
    raise FileNotFoundError(
        '未找到已构建的 Web 面板静态资源（desktop/dist/index.html），请先在 desktop/ 目录运行 pnpm build。'
    )


def _find_app_browser() -> list[str] | None:
    """Find a Chromium/Edge binary that supports clean frameless --app=<url> windows."""
    if is_macos():
        mac_bins = (
            '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
            '/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge',
            '/Applications/Brave Browser.app/Contents/MacOS/Brave Browser',
            '/Applications/Chromium.app/Contents/MacOS/Chromium',
        )
        for path in mac_bins:
            if os.path.isfile(path) and os.access(path, os.X_OK):
                return [path]
        return None
    if is_windows():
        roots = [
            os.environ.get('PROGRAMFILES(X86)', ''),
            os.environ.get('PROGRAMFILES', ''),
            os.environ.get('LOCALAPPDATA', ''),
        ]
        rels = (
            r'Microsoft\Edge\Application\msedge.exe',
            r'Google\Chrome\Application\chrome.exe',
        )
        for root in roots:
            if not root:
                continue
            for rel in rels:
                candidate = os.path.join(root, rel)
                if os.path.isfile(candidate):
                    return [candidate]
        for exe in ('msedge', 'chrome'):
            found = shutil.which(exe)
            if found:
                return [found]
        return None
    for exe in ('google-chrome', 'microsoft-edge', 'chromium', 'chromium-browser'):
        found = shutil.which(exe)
        if found:
            return [found]
    return None


def open_web_panel(url: str, *, prefer_app_window: bool = True) -> str:
    """Open the local Web panel in a frameless app window when possible, else default browser."""
    if prefer_app_window:
        browser = _find_app_browser()
        if browser:
            try:
                subprocess.Popen(
                    [*browser, f'--app={url}', '--window-size=1340,860'],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    **subprocess_window_kwargs(),
                )
                return Path(browser[0]).name
            except OSError:
                pass
    webbrowser.open(url, new=1)
    return 'default-browser'


def _wait_ready(base_url: str, timeout: float = 12.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with request.urlopen(base_url + '/api/health', timeout=2) as resp:
                if resp.status == 200:
                    return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError('本地 Web 服务启动超时')


def _configure_stdio() -> None:
    """Ensure stdout/stderr never fail on Windows cp1252 consoles or --windowed runs."""
    for name in ('stdout', 'stderr'):
        stream = getattr(sys, name, None)
        if stream is not None and hasattr(stream, 'reconfigure'):
            try:
                stream.reconfigure(encoding='utf-8', errors='replace')
            except Exception:
                pass


def _safe_print(text: str, *, stderr: bool = False) -> None:
    stream = sys.stderr if stderr else sys.stdout
    if stream is None:
        return
    try:
        print(text, file=stream, flush=True)
    except UnicodeEncodeError:
        enc = getattr(stream, 'encoding', None) or 'ascii'
        fallback = text.encode(enc, errors='replace').decode(enc, errors='replace')
        print(fallback, file=stream, flush=True)


def run_startup_check(dist_dir: Path) -> int:
    """Self-test the local HTTP service, static Web panel, and authenticated API."""
    _configure_stdio()
    with tempfile.TemporaryDirectory(prefix='gradedesk_check_', ignore_cleanup_errors=True) as tmp:
        token = secrets.token_urlsafe(24)
        sock = _bind_socket('127.0.0.1', 0)
        host, port = sock.getsockname()[:2]
        app = create_app(data_dir=tmp, token=token, static_dir=dist_dir)
        config = uvicorn.Config(app, host=host, port=port, log_config=None, log_level='warning', access_log=False)
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, kwargs={'sockets': [sock]}, daemon=True)
        thread.start()
        try:
            base = f'http://{host}:{port}'
            _wait_ready(base, timeout=10.0)
            with request.urlopen(base + '/', timeout=3) as r:
                html = r.read().decode('utf-8', errors='replace')
                assert r.status == 200 and '<div id="root">' in html, 'Web 面板首页未就绪'
            req = request.Request(base + '/api/system/info', headers={'Authorization': f'Bearer {token}'})
            with request.urlopen(req, timeout=3) as r:
                info = json.loads(r.read().decode('utf-8'))
                assert len(info.get('steps', [])) == 5, f'系统信息异常: {info}'
            _safe_print(f"GradeDesk Web startup check OK: {base} (platform={info.get('platform')})")
            return 0
        finally:
            server.should_exit = True
            thread.join(timeout=5)
            sock.close()
            close_logging()


def main(argv: list[str] | None = None) -> int:
    multiprocessing.freeze_support()
    _configure_stdio()
    parser = argparse.ArgumentParser(description='纸羽 GradeDesk 本地 Web 工作台启动器')
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=0)
    parser.add_argument('--data-dir', default=None)
    parser.add_argument('--token', default=None)
    parser.add_argument('--no-browser', action='store_true', help='仅启动本地服务，不自动打开浏览器')
    parser.add_argument('--browser-tab', action='store_true', help='使用系统默认浏览器标签页打开')
    parser.add_argument('--startup-check', action='store_true', help='执行本地服务与 Web 面板自检后退出')
    args = parser.parse_args(argv)

    token = args.token or os.environ.get('GRADEDESK_SERVER_TOKEN') or secrets.token_urlsafe(32)
    configure_logging('backend', secret_tokens=(token,))
    log = get_logger('launcher')

    try:
        dist_dir = find_frontend_dist()
    except FileNotFoundError as exc:
        log.error('启动失败: %s', format_exception_safe(exc))
        _safe_print(str(exc), stderr=True)
        return 1

    if args.startup_check:
        try:
            return run_startup_check(dist_dir)
        except Exception as exc:
            log.error('启动自检失败: %s', format_exception_safe(exc))
            _safe_print(f'启动自检失败：{exc}', stderr=True)
            return 1

    sock = _bind_socket(args.host, args.port)
    actual_host, actual_port = sock.getsockname()[:2]
    base_url = f'http://{actual_host}:{actual_port}'
    launch_url = f'{base_url}/#local={token}'

    server_ref: dict[str, uvicorn.Server | None] = {'server': None}

    def request_shutdown():
        srv = server_ref.get('server')
        if srv is not None:
            log.info('收到 Web 面板退出指令，准备停止本地服务')
            srv.should_exit = True

    app = create_app(
        data_dir=args.data_dir,
        token=token,
        static_dir=dist_dir,
        on_shutdown_request=request_shutdown,
    )
    config = uvicorn.Config(app, host=actual_host, port=actual_port, log_config=None, log_level='warning', access_log=False)
    server = uvicorn.Server(config)
    server_ref['server'] = server

    log.info(
        '纸羽 Web 工作台启动 version=%s listen=%s:%s frozen=%s',
        APP_VERSION,
        actual_host,
        actual_port,
        bool(getattr(sys, 'frozen', False)),
    )

    if not args.no_browser:
        def _open_when_ready():
            try:
                _wait_ready(base_url, timeout=12.0)
                mode = open_web_panel(launch_url, prefer_app_window=not args.browser_tab)
                log.info('已打开 Web 工作台界面 mode=%s', mode)
            except Exception as exc:
                log.error('自动打开浏览器失败: %s', format_exception_safe(exc))

        threading.Thread(target=_open_when_ready, name='gradedesk-open-browser', daemon=True).start()
    else:
        _safe_print(json.dumps({'ready': True, 'host': actual_host, 'port': actual_port, 'url': base_url}))

    try:
        server.run(sockets=[sock])
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        log.error('本地 Web 服务异常退出: %s', format_exception_safe(exc))
        return 1
    finally:
        sock.close()
        log.info('纸羽 Web 工作台已退出')
        close_logging()
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
