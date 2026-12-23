"""Verified HTTPS for the model list and all model protocols."""
from functools import lru_cache
import os
from pathlib import Path
import ssl
import sys
import urllib.error
import urllib.request


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class _BundleError(ssl.SSLError):
    pass


def _load(cafile, capath):
    context = ssl.create_default_context(cafile=cafile, capath=capath)
    # urllib only negotiates HTTP/1.1 automatically when no context is supplied.
    context.set_alpn_protocols(['http/1.1'])
    return context


@lru_cache(maxsize=1)
def _mac_context(root, custom, directories):
    # OpenSSL supports a colon-separated certificate path on macOS. Never
    # search the launch directory or change the environment of other clients.
    capath = os.pathsep.join(p for p in directories.split(os.pathsep)
                             if os.path.isabs(p) and os.path.isdir(p)) or None
    if os.path.isabs(custom) and os.path.isfile(custom):
        try:
            return _load(custom, capath), '模型连接使用自定义证书文件'
        except (OSError, ValueError):
            # A stale or unreadable override may be left by a previous install.
            # Do not retry a failed server handshake with a different trust set.
            pass
    try:
        # PyInstaller --onedir places the collected certifi data under _MEIPASS.
        base = Path(root).resolve(strict=True)
        pem = (base / 'certifi' / 'cacert.pem').resolve(strict=True)
        if not pem.is_relative_to(base) or not pem.is_file():
            raise _BundleError()
        context = _load(pem, capath)
    except (OSError, ValueError, RuntimeError) as exc:
        raise _BundleError() from exc
    if capath:
        return context, '模型连接使用内置证书和自定义证书目录'
    if custom or directories:
        return context, '检测到无效的外部证书设置，模型连接使用内置证书'
    return context, '模型连接使用内置证书'


def _context():
    if sys.platform != 'darwin' or not getattr(sys, 'frozen', False):
        return None, ''
    root = getattr(sys, '_MEIPASS', '')
    if not root or not os.path.isabs(root):
        raise _BundleError()
    return _mac_context(root, os.getenv('SSL_CERT_FILE', ''), os.getenv('SSL_CERT_DIR', ''))


def model_ca_status():
    """Show the source in the model center without disclosing local paths."""
    try:
        return _context()[1]
    except _BundleError:
        return '内置证书加载失败，请重新安装完整的纸羽应用'


def model_opener(request):
    handlers = [_NoRedirect()]
    if request.type == 'https':
        context, _ = _context()
        if context is not None:
            handlers.append(urllib.request.HTTPSHandler(context=context))
    return urllib.request.build_opener(*handlers)


def tls_hint(error):
    reason = error.reason if isinstance(error, urllib.error.URLError) else error
    if isinstance(reason, _BundleError):
        return '内置证书加载失败，请重新安装完整的纸羽应用。'
    if isinstance(reason, ssl.SSLCertVerificationError):
        return '无法验证模型服务的证书。请核对电脑日期和接口地址，使用校园网或代理时请联系网络管理员。'
    if isinstance(reason, ssl.SSLError):
        return '模型服务的 TLS 安全连接失败，请核对接口地址和网络代理设置。'
    return ''
