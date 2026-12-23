"""Check the packaged desktop backend without loading the teacher's workspace."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time
from urllib import request


# The first macOS launch may spend tens of seconds loading newly signed libraries.
STARTUP_TIMEOUT = 90


def check_backend(command: list[str], timeout_seconds: float = STARTUP_TIMEOUT) -> dict:
    with tempfile.TemporaryDirectory(prefix='gradedesk_smoke_') as tmp:
        root = Path(tmp)
        token = secrets.token_urlsafe(32)
        env = dict(os.environ, GRADEDESK_SERVER_TOKEN=token, GRADEDESK_LOG_DIR=str(root / 'logs'),
                   PYTHONUTF8='1')
        args = [*command, '--host', '127.0.0.1', '--port', '0', '--data-dir', str(root / 'data')]
        # A blocked startup or a full stderr pipe must not hang the build.
        output, errors = root / 'stdout', root / 'stderr'
        with output.open('wb') as stdout, errors.open('wb') as stderr:
            proc = subprocess.Popen(args, stdout=stdout, stderr=stderr, env=env)
        try:
            deadline = time.monotonic() + timeout_seconds
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    raise RuntimeError('后端提前退出：' + errors.read_text('utf-8', errors='replace')[-1500:])
                line, sep, _ = output.read_bytes().partition(b'\n')
                if sep:
                    break
                time.sleep(0.05)
            else:
                raise TimeoutError('等待后端启动握手超时')
            info = json.loads(line)
            if not info.get('ready') or info.get('host') != '127.0.0.1' or not 0 < info['port'] <= 65535:
                raise RuntimeError('后端启动握手信息错误')
            base = f"http://127.0.0.1:{info['port']}"
            with request.urlopen(base + '/api/health', timeout=5) as response:
                if not json.load(response).get('ok'):
                    raise RuntimeError('本机服务健康检查失败')

            origin = 'http://tauri.localhost' if sys.platform == 'win32' else 'tauri://localhost'
            url = base + '/api/system/info'
            preflight = request.Request(url, method='OPTIONS', headers={
                'Origin': origin, 'Access-Control-Request-Method': 'GET',
                'Access-Control-Request-Headers': 'authorization',
            })
            with request.urlopen(preflight, timeout=5) as response:
                if response.headers.get('Access-Control-Allow-Origin') != origin:
                    raise RuntimeError('桌面窗口预检失败')
            req = request.Request(url, headers={'Origin': origin, 'Authorization': f'Bearer {token}'})
            with request.urlopen(req, timeout=5) as response:
                if response.headers.get('Access-Control-Allow-Origin') != origin:
                    raise RuntimeError('桌面窗口无法读取本机服务响应')
                data = json.load(response)
            if len(data.get('steps', [])) != 5 or Path(data['data_dir']).resolve() != (root / 'data').resolve():
                raise RuntimeError('自检工作目录或流程步骤异常')
            return {'url': base, 'platform': data['platform']}
        finally:
            if sys.platform == 'win32' and proc.poll() is None:
                # The Windows venv launcher can own a second python process.
                # Close only this smoke test's process tree before removing its logs.
                taskkill = Path(os.environ['SystemRoot']) / 'System32' / 'taskkill.exe'
                try:
                    subprocess.run([str(taskkill), '/PID', str(proc.pid), '/T', '/F'],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   creationflags=subprocess.CREATE_NO_WINDOW, timeout=5, check=False)
                except (OSError, subprocess.TimeoutExpired):
                    pass
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


if __name__ == '__main__':
    result = check_backend([sys.argv[1]])
    print(f"Sidecar check OK: {result['url']} ({result['platform']})")
