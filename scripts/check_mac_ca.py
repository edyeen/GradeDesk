"""Check the frozen Mac backend in a temporary profile, with no external calls."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
from threading import Timer
import time
from urllib import request

import certifi


def clean_environment(home, token):
    env = dict(os.environ, HOME=str(home), LOCALAPPDATA=str(home), PYTHONUTF8='1',
               GRADEDESK_SERVER_TOKEN=token, NO_PROXY='*')
    for key in ('SSL_CERT_FILE', 'SSL_CERT_DIR', 'SSLKEYLOGFILE', 'REQUESTS_CA_BUNDLE',
                'CURL_CA_BUNDLE', 'PYTHONPATH', 'PYTHONHOME'):
        env.pop(key, None)
    return env


def check_backend(folder, app_name):
    exe = folder / 'gradedesk-backend'
    pem = folder / '_internal' / 'certifi' / 'cacert.pem'
    if not pem.is_file() or pem.read_bytes() != Path(certifi.where()).read_bytes():
        raise RuntimeError('后端的内置证书缺失或与构建环境的 certifi 不一致。')
    with tempfile.TemporaryDirectory(prefix='GradeDesk CA ') as tmp:
        home = Path(tmp).resolve()
        args = [str(exe), '--host', '127.0.0.1', '--port', '0']
        if app_name == 'GradeDesk-CA-Test':
            expected = home / 'Library' / 'Application Support' / 'com.gradedesk.desktop.catest' / 'GradeDesk'
        else:
            expected = home / 'data'
            args.extend(['--data-dir', str(expected)])
        token = secrets.token_hex(32)
        env = clean_environment(home, token)
        client = request.build_opener(request.ProxyHandler({}))
        proc = subprocess.Popen(args, env=env, cwd=home, stdout=subprocess.PIPE,
                                text=True, encoding='utf-8')
        watchdog = Timer(60, proc.kill)
        watchdog.start()
        try:
            info = json.loads(proc.stdout.readline())
            if not info.get('ready') or info.get('host') != '127.0.0.1' or not 0 < info['port'] < 65536:
                raise RuntimeError('后端握手失败。')
            base = f"http://127.0.0.1:{info['port']}"
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                try:
                    with client.open(base + '/api/health', timeout=2) as resp:
                        if resp.status == 200:
                            break
                except OSError:
                    time.sleep(0.1)
            else:
                raise RuntimeError('后端健康检查超时。')
            req = request.Request(base + '/api/system/info', headers={'Authorization': 'Bearer ' + token})
            with client.open(req, timeout=5) as resp:
                data = json.load(resp)
            if (data.get('platform') != 'macos' or len(data.get('steps', [])) != 5
                    or data.get('model_ca_status') != '模型连接使用内置证书'
                    or Path(data['data_dir']).resolve() != expected):
                raise RuntimeError('独立后端平台、数据目录或内置证书自检未通过。')
            print('后端握手、临时数据目录和无外部配置时的内置证书加载均通过。')
        finally:
            watchdog.cancel()
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            proc.stdout.close()


if __name__ == '__main__':
    check_backend(Path(sys.argv[1]).resolve(), sys.argv[2])
