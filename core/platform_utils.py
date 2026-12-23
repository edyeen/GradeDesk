"""Cross-platform helpers for macOS, Windows, and Linux."""
import ipaddress
import os
import shutil
import socket
import subprocess
import sys


def is_windows():
    return os.name == 'nt'


def is_macos():
    return not is_windows() and sys.platform == 'darwin'


def subprocess_window_kwargs():
    flag = getattr(subprocess, 'CREATE_NO_WINDOW', 0) if is_windows() else 0
    return {'creationflags': flag} if flag else {}


TOOL_DOWNLOAD_PAGES = {
    'sumatra': 'https://www.sumatrapdfreader.org/download-free-pdf-viewer',
    'naps2': 'https://www.naps2.com/download',
}


def open_path(path):
    """Open a file, folder, or URL with the OS default handler."""
    target = str(path)
    if is_windows():
        os.startfile(target)
        return
    opener = 'open' if sys.platform == 'darwin' else 'xdg-open'
    executable = shutil.which(opener)
    if not executable:
        raise OSError(f'找不到系统打开程序：{opener}')
    subprocess.Popen([executable, target])


def open_download_page(target):
    """Open the official download page for an optional local helper tool."""
    url = TOOL_DOWNLOAD_PAGES.get(target)
    if not url:
        raise ValueError('未知的下载页面')
    open_path(url)


def open_print_settings():
    """Open the operating system's printer settings panel."""
    if is_windows():
        os.startfile('ms-settings:printers')
        return
    if sys.platform == 'darwin':
        executable = shutil.which('open')
        if not executable:
            raise OSError('找不到系统 open 命令')
        subprocess.Popen([executable, 'x-apple.systempreferences:com.apple.Print-Scan-Settings.extension'])
        return
    raise OSError('当前系统暂不支持直接跳转打印设置')


def wheel_steps(event):
    """Normalize mouse wheel / trackpad deltas across Windows, macOS, and X11."""
    num = getattr(event, 'num', None)
    if num == 4:
        return 1.0
    if num == 5:
        return -1.0
    delta = getattr(event, 'delta', 0) or 0
    if not delta:
        return 0.0
    if sys.platform == 'darwin' and not (abs(delta) >= 120 and delta % 120 == 0):
        return float(delta)
    return delta / 120.0


def wheel_scroll_units(event):
    """Return integer scroll units suitable for Tk yview_scroll."""
    steps = wheel_steps(event)
    if not steps:
        return 0
    if abs(steps) >= 1:
        return -round(steps)
    return -1 if steps > 0 else 1


def scroll_canvas(canvas, event):
    units = wheel_scroll_units(event)
    if units:
        canvas.yview_scroll(units, 'units')


def bind_undo(widget, callback):
    widget.bind('<Control-z>', callback)
    if sys.platform == 'darwin':
        widget.bind('<Command-z>', callback)


def lan_ipv4():
    """Find a private non-loopback IPv4 address for local-network sharing."""
    try:
        addresses = socket.gethostbyname_ex(socket.gethostname())[2]
        for addr in addresses:
            ip = ipaddress.ip_address(addr)
            if ip.version == 4 and ip.is_private and not ip.is_loopback:
                return addr
    except OSError:
        pass
    for probe in (('192.0.2.1', 80), ('10.255.255.255', 1)):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(probe)
            addr = sock.getsockname()[0]
            ip = ipaddress.ip_address(addr)
            if ip.version == 4 and ip.is_private and not ip.is_loopback:
                return addr
        except OSError:
            continue
        finally:
            sock.close()
    raise OSError('未找到可用的局域网 IPv4 地址')
