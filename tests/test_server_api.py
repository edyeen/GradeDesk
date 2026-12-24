import base64
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from urllib import error as urlerror, request as urlrequest

from PIL import Image
import uvicorn

from core import local_preferences as _local_preferences_mod
from server.app import create_app


def _http_json(base_url, path, *, method='GET', token=None, body=None):
    headers = {}
    if token:
        headers['Authorization'] = f'Bearer {token}'
    data = None
    if body is not None:
        headers['Content-Type'] = 'application/json'
        data = json.dumps(body, ensure_ascii=False).encode('utf-8')
    req = urlrequest.Request(base_url + path, data=data, headers=headers, method=method)
    try:
        with urlrequest.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode('utf-8'))
    except urlerror.HTTPError as exc:
        payload = exc.read().decode('utf-8')
        return exc.code, json.loads(payload) if payload else {}


class LocalBackendTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data_dir = Path(self.tmp.name) / 'data'
        self.token = 'test-secret-token-123'
        self.app = create_app(data_dir=self.data_dir, token=self.token)

        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(('127.0.0.1', 0))
        self.sock.listen(32)
        port = self.sock.getsockname()[1]
        self.base_url = f'http://127.0.0.1:{port}'

        config = uvicorn.Config(self.app, host='127.0.0.1', port=port, log_level='error', access_log=False)
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, kwargs={'sockets': [self.sock]}, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_server)

        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                status, data = _http_json(self.base_url, '/api/health')
                if status == 200 and data.get('ok'):
                    break
            except OSError:
                time.sleep(0.05)
        else:
            self.fail('Local backend failed to start')

    def _stop_server(self):
        try:
            self.app.state.session.local_preferences.clear_models()
        except Exception:
            pass
        self.server.should_exit = True
        self.thread.join(timeout=5)
        self.sock.close()

    def test_auth_guard_and_system_info(self):
        status, _ = _http_json(self.base_url, '/api/system/info')
        self.assertEqual(status, 401)
        status, _ = _http_json(self.base_url, '/api/system/info', token='wrong')
        self.assertEqual(status, 401)
        status, info = _http_json(self.base_url, '/api/system/info', token=self.token)
        self.assertEqual(status, 200)
        self.assertEqual(len(info['steps']), 5)
        self.assertIn('A4 · 210 × 297 mm', info['papers'])

    def test_open_download_page_endpoint_only_allows_official_tools(self):
        from unittest.mock import patch
        with patch('core.platform_utils.open_path') as opened:
            for target, url in (
                ('sumatra', 'https://www.sumatrapdfreader.org/download-free-pdf-viewer'),
                ('naps2', 'https://www.naps2.com/download'),
            ):
                status, _ = _http_json(self.base_url, '/api/system/open-download',
                                       method='POST', token=self.token, body={'target': target})
                self.assertEqual(status, 200)
                opened.assert_called_with(url)
            status, _ = _http_json(self.base_url, '/api/system/open-download',
                                   method='POST', token=self.token, body={'target': 'https://example.com'})
            self.assertEqual(status, 400)
            self.assertEqual(opened.call_count, 2)

    def test_equipment_settings_keep_custom_sumatra_path(self):
        from unittest.mock import patch
        exe = Path(self.tmp.name) / 'SumatraPDF.exe'
        exe.touch()
        with patch('server.session.sys') as fake_sys:
            fake_sys.platform = 'win32'
            status, saved = _http_json(
                self.base_url, '/api/settings/equipment', method='PUT', token=self.token,
                body={'items': ['computer', 'printer'], 'paper': [210, 297],
                      'devices': {'printer_name': 'Office printer', 'print_exe': str(exe)}},
            )
        self.assertEqual(status, 200)
        self.assertEqual(saved['devices']['print_exe'], str(exe))
        self.assertEqual(saved['devices']['printer_name'], 'Office printer')

    def test_classes_roster_and_working_class(self):
        status, created = _http_json(self.base_url, '/api/classes', method='POST', token=self.token, body={'name': '五年级1班'})
        self.assertEqual(status, 200)
        cid = created['id']

        csv_path = Path(self.tmp.name) / 'roster.csv'
        csv_path.write_text('学号,姓名\n01,张三\n02,李四\n', encoding='utf-8-sig')
        status, imported = _http_json(
            self.base_url, f'/api/classes/{cid}/import-roster',
            method='POST', token=self.token, body={'path': str(csv_path)},
        )
        self.assertEqual(status, 200)
        self.assertEqual(imported['count'], 2)
        self.assertEqual([s['name'] for s in imported['students']], ['张三', '李四'])
        self.assertEqual(imported['source_columns'], ['B'])

        from openpyxl import Workbook
        xlsx_path = Path(self.tmp.name) / 'side_by_side_rosters.xlsx'
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = '五年级1班'
        for row in ([None, '姓名', None, None, None, None, '姓名'],
                    [None, '示例甲', None, None, None, None, '示例乙'],
                    [None, '示例丙', None, None, None, None, '示例甲']):
            sheet.append(row)
        workbook.save(xlsx_path)
        workbook.close()
        status, preview = _http_json(
            self.base_url, f'/api/classes/{cid}/preview-roster',
            method='POST', token=self.token, body={'path': str(xlsx_path)},
        )
        self.assertEqual(status, 200)
        self.assertEqual(preview['sheets'][0]['source_columns'], ['B', 'G'])
        self.assertEqual(preview['sheets'][0]['count'], 3)
        self.assertEqual(preview['sheets'][0]['duplicates_removed'], 1)
        status, merged = _http_json(
            self.base_url, f'/api/classes/{cid}/import-roster',
            method='POST', token=self.token,
            body={'path': str(xlsx_path), 'sheet_name': '五年级1班'},
        )
        self.assertEqual(status, 200)
        self.assertEqual(merged['count'], 3)
        self.assertEqual(merged['duplicates_removed'], 1)
        self.assertEqual({s['name'] for s in merged['students']}, {'示例甲', '示例乙', '示例丙'})

        status, saved = _http_json(
            self.base_url, f'/api/classes/{cid}/students',
            method='PUT', token=self.token,
            body={'students': [{'id': '', 'number': '', 'name': '未编号学生'}]},
        )
        self.assertEqual(status, 200)
        self.assertEqual([s['name'] for s in saved['students']], ['未编号学生'])
        status, listed = _http_json(self.base_url, '/api/classes', token=self.token)
        self.assertEqual(status, 200)
        current = next(item for item in listed['items'] if item['id'] == cid)
        self.assertEqual([s['name'] for s in current['students']], ['未编号学生'])

        status, renamed = _http_json(self.base_url, f'/api/classes/{cid}', method='PATCH', token=self.token, body={'name': '五年级一班'})
        self.assertEqual(status, 200)
        self.assertEqual(renamed['classes'][0]['name'], '五年级一班')

        status, state = _http_json(
            self.base_url, '/api/projects/working-class',
            method='POST', token=self.token, body={'class_id': cid},
        )
        self.assertEqual(status, 200)
        self.assertEqual(state['working_class_id'], cid)

    def test_project_lifecycle_and_media_stream(self):
        buf = io.BytesIO()
        Image.new('RGB', (60, 80), (240, 248, 255)).save(buf, format='PNG')
        png_bytes = buf.getvalue()
        self.app.state.session.project['blank'].append({
            'name': '试卷正面',
            'image': base64.b64encode(png_bytes).decode('ascii'),
        })

        save_target = Path(self.tmp.name) / 'demo.gradedesk.json'
        status, saved = _http_json(
            self.base_url, '/api/projects/save',
            method='POST', token=self.token, body={'path': str(save_target)},
        )
        self.assertEqual(status, 200)
        self.assertEqual(saved['project']['name'], 'demo')
        self.assertEqual(saved['project']['counts']['blank_pages'], 1)

        status, recent = _http_json(self.base_url, '/api/projects/recent', token=self.token)
        self.assertEqual(status, 200)
        self.assertTrue(any(item['name'] == 'demo' for item in recent['items']))

        status, fresh = _http_json(self.base_url, '/api/projects/new', method='POST', token=self.token)
        self.assertEqual(status, 200)
        self.assertEqual(fresh['project']['counts']['blank_pages'], 0)

        status, reopened = _http_json(
            self.base_url, '/api/projects/open',
            method='POST', token=self.token, body={'path': str(save_target)},
        )
        self.assertEqual(status, 200)
        self.assertEqual(reopened['project']['counts']['blank_pages'], 1)

        # Verify media endpoint requires token and streams valid PNG
        req_unauth = urlrequest.Request(self.base_url + '/api/media/blank/0')
        with self.assertRaises(urlerror.HTTPError) as ctx:
            urlrequest.urlopen(req_unauth, timeout=5)
        self.assertEqual(ctx.exception.code, 401)

        with urlrequest.urlopen(f'{self.base_url}/api/media/blank/0?token={self.token}', timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers.get_content_type(), 'image/png')
            self.assertTrue(resp.read().startswith(b'\x89PNG'))

    def test_equipment_marks_and_models_settings(self):
        status, equip = _http_json(
            self.base_url, '/api/settings/equipment',
            method='PUT', token=self.token,
            body={'items': ['computer', 'printer'], 'paper': [195, 270]},
        )
        self.assertEqual(status, 200)
        self.assertEqual(equip['equipment']['paper'], [195, 270])

        status, marks = _http_json(
            self.base_url, '/api/settings/marks',
            method='PUT', token=self.token,
            body={'wrong': 'cross', 'hide_correct': True, 'check_pct': 110},
        )
        self.assertEqual(status, 200)
        self.assertEqual(marks['wrong'], 'cross')
        self.assertTrue(marks['hide_correct'])
        self.assertEqual(marks['check_pct'], 110)

        if os.name == 'nt' or sys.platform == 'darwin':
            status, models = _http_json(
                self.base_url, '/api/settings/models',
                method='PUT', token=self.token,
                body={'fields': {'mode_connection': '百炼官方', 'mode_flash_key': 'sk-test-local-only'}},
            )
            self.assertEqual(status, 200)
            self.assertTrue(models['configured'])
            self.assertEqual(models['fields']['mode_flash_key'], 'sk-test-local-only')

    def test_task_manager_and_sse_stream(self):
        tasks = self.app.state.tasks
        snap = tasks.submit('demo', lambda report, cancel: (report('处理中', 0.5), {'count': 3})[1])
        req = urlrequest.Request(
            f"{self.base_url}/api/tasks/{snap['id']}/events",
            headers={'Authorization': f'Bearer {self.token}'},
        )
        events = []
        with urlrequest.urlopen(req, timeout=5) as resp:
            for raw in resp:
                line = raw.decode('utf-8').strip()
                if line.startswith('data:'):
                    events.append(json.loads(line[5:].strip()))
        self.assertTrue(events)
        self.assertEqual(events[-1]['status'], 'done')
        self.assertEqual(events[-1]['result'], {'count': 3})

    def test_cli_handshake_emits_ready_json(self):
        proc = subprocess.Popen(
            [sys.executable, '-m', 'server.main', '--port', '0', '--data-dir', str(self.data_dir), '--token', 'cli-tok'],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            cwd=str(Path(__file__).resolve().parent.parent),
        )
        try:
            line = proc.stdout.readline().strip()
            info = json.loads(line)
            self.assertTrue(info['ready'])
            self.assertGreater(info['port'], 0)
            base = f"http://{info['host']}:{info['port']}"
            deadline = time.monotonic() + 5
            ok = False
            while time.monotonic() < deadline:
                try:
                    status, data = _http_json(base, '/api/health')
                    if status == 200 and data.get('ok'):
                        ok = True
                        break
                except OSError:
                    time.sleep(0.05)
            self.assertTrue(ok)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            if proc.stdout:
                proc.stdout.close()
            if proc.stderr:
                proc.stderr.close()

    def test_step1_step2_step3_full_workflow_and_mocked_grading(self):
        import fitz
        from unittest.mock import patch

        # 1. Create a 2-page blank PDF and a 4-page duplex student PDF
        blank_pdf = Path(self.tmp.name) / 'blank_duplex.pdf'
        with fitz.open() as doc:
            for label in ('Front Blank', 'Back Blank'):
                pg = doc.new_page(width=595, height=842)
                pg.insert_text((72, 72), label)
            doc.save(blank_pdf)

        student_pdf = Path(self.tmp.name) / 'students_duplex.pdf'
        with fitz.open() as doc:
            for label in ('S1 Front', 'S1 Back', 'S2 Front', 'S2 Back'):
                pg = doc.new_page(width=595, height=842)
                pg.insert_text((72, 72), label)
            doc.save(student_pdf)

        # Step 1: import blank PDF, rotate page 0, set options
        status, res = _http_json(
            self.base_url, '/api/setup/import', method='POST', token=self.token,
            body={'kind': 'blank', 'paths': [str(blank_pdf)], 'teacher_reference': True},
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(res['setup']['blank']), 2)
        self.assertTrue(res['setup']['teacher_answers'])

        status, rot = _http_json(
            self.base_url, '/api/setup/pages/blank/0/rotate', method='POST', token=self.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(rot['setup']['blank']), 2)

        status, opts = _http_json(
            self.base_url, '/api/setup/options', method='PUT', token=self.token,
            body={'instructions': '严格按拼写判分', 'paper': [210, 297]},
        )
        self.assertEqual(status, 200)
        self.assertEqual(opts['setup']['instructions'], '严格按拼写判分')

        # Step 2: add two questions, adjust write_box, bulk confirm, approve layout
        for qid, page, ans in (('Q1', 1, 'apple'), ('Q2', 2, 'banana')):
            status, added = _http_json(
                self.base_url, '/api/questions', method='POST', token=self.token,
                body={
                    'id': qid, 'page': page, 'label': qid, 'type': '填空',
                    'prompt': f'Write {ans}', 'answer': ans, 'rubric': f'拼写为 {ans} 得满分',
                    'write_box': [0.2, 0.2, 0.5, 0.26],
                },
            )
            self.assertEqual(status, 200)
        self.assertEqual(len(added['questions']['items']), 2)

        status, updated = _http_json(
            self.base_url, '/api/questions/Q1', method='PUT', token=self.token,
            body={'write_box': [0.22, 0.21, 0.55, 0.27], 'number_bbox': [0.15, 0.21, 0.20, 0.26]},
        )
        self.assertEqual(status, 200)
        q1 = next(q for q in updated['questions']['items'] if q['id'] == 'Q1')
        self.assertEqual(q1['write_box'], [0.22, 0.21, 0.55, 0.27])

        status, bulk = _http_json(
            self.base_url, '/api/questions/bulk-confirm', method='POST', token=self.token, body={},
        )
        self.assertEqual(status, 200)
        self.assertEqual(bulk['confirmed'], 2)

        status, approved = _http_json(
            self.base_url, '/api/questions/approve-layout', method='POST', token=self.token,
        )
        self.assertEqual(status, 200)
        self.assertTrue(approved['questions']['layout_approved'])

        # Step 3: create class with 2 students, import duplex student PDF, commit batch, pair students
        status, cls = _http_json(self.base_url, '/api/classes', method='POST', token=self.token, body={'name': '六年级1班'})
        cid = cls['id']
        status, stu_res = _http_json(
            self.base_url, f'/api/classes/{cid}/students', method='PUT', token=self.token,
            body={'students': [{'number': '01', 'name': '王小明'}, {'number': '02', 'name': '李小红'}]},
        )
        self.assertEqual(status, 200)
        s1_id, s2_id = stu_res['students'][0]['id'], stu_res['students'][1]['id']

        status, pend = _http_json(
            self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
            body={'side': 'duplex', 'paths': [str(student_pdf)]},
        )
        self.assertEqual(status, 200)
        self.assertEqual(pend['batches']['pending']['front_count'], 2)
        self.assertEqual(pend['batches']['pending']['back_count'], 2)

        status, committed = _http_json(
            self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
            body={'name': 'Unit1听写', 'class_id': cid},
        )
        self.assertEqual(status, 200)
        bid = committed['batch_id']
        self.assertEqual(committed['count'], 2)

        # Verify submission image streaming works
        with urlrequest.urlopen(f'{self.base_url}/api/media/submission/0/0?token={self.token}', timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertTrue(resp.headers.get_content_type().startswith('image/'))

        # Save manual pairing
        status, paired = _http_json(
            self.base_url, f'/api/batches/{bid}/pairing', method='POST', token=self.token,
            body={'assignments': {'0': s1_id}, 'absent_student_ids': [s2_id]},
        )
        self.assertEqual(status, 200)
        sub0 = paired['batches']['batches'][0]['submissions'][0]
        self.assertEqual(sub0['student_name'], '王小明')

        # Run mocked grading task via SSE
        fake_conn = ({'provider': 'mock', 'url': 'https://mock.local/v1', 'model': 'mock-flash', 'key': 'k',
                      '_grading_mode': 'fast', 'timeout_seconds': 60, 'max_calls': 50, '_auto_max_calls': False,
                      'parallel_limit': 1, '_meter': {'calls': 0, 'tokens': 0}}, None, 'issues')
        fake_grade_result = {
            'results': [
                {'id': 'Q1', 'page': 1, 'verdict': 'correct', 'reviewed': False, 'mark_box': [0.22, 0.21, 0.28, 0.25], 'transcription': 'apple'},
                {'id': 'Q2', 'page': 2, 'verdict': 'incorrect', 'reviewed': False, 'mark_box': [0.2, 0.2, 0.3, 0.26], 'transcription': 'banan'},
            ],
            'auto_review_summary': {'attempted': 1, 'resolved': 1, 'remaining': 0},
        }
        with patch('server.workflow_ops._build_grade_connections', return_value=fake_conn), \
             patch('server.workflow_ops.grade_with_review', return_value=fake_grade_result):
            status, task_snap = _http_json(
                self.base_url, f'/api/batches/{bid}/grade', method='POST', token=self.token,
                body={'mode': 'fast', 'submission_index': 0},
            )
            self.assertEqual(status, 200)
            events = []
            with urlrequest.urlopen(f"{self.base_url}/api/tasks/{task_snap['id']}/events?token={self.token}", timeout=5) as resp:
                for raw in resp:
                    line = raw.decode('utf-8').strip()
                    if line.startswith('data:'):
                        events.append(json.loads(line[5:].strip()))
            self.assertEqual(events[-1]['status'], 'done')
            self.assertEqual(events[-1]['result']['completed'], 1)

        status, after = _http_json(self.base_url, '/api/batches', token=self.token)
        self.assertEqual(status, 200)
        self.assertTrue(after['batches'][0]['submissions'][0]['graded'])
        self.assertEqual(after['batches'][0]['submissions'][0]['correct_count'], 1)

    @staticmethod
    def _make_pdf(path, pages, text='page'):
        import fitz
        with fitz.open() as doc:
            for i in range(pages):
                pg = doc.new_page(width=595, height=842)
                pg.insert_text((72, 72), f'{text} {i + 1}')
            doc.save(path)
        return path

    def _wait_task(self, task_id):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            status, snap = _http_json(self.base_url, f'/api/tasks/{task_id}', token=self.token)
            self.assertEqual(status, 200)
            if snap['status'] in ('done', 'error', 'cancelled'):
                return snap
            time.sleep(0.03)
        self.fail(f'Task {task_id} did not finish')

    def test_duplex_late_preview_keeps_file_groups_and_preserves_graded_state(self):
        from unittest.mock import patch
        from core.engine import load_pages

        def make_pdf(name, pages):
            return self._make_pdf(Path(self.tmp.name) / name, pages, name)

        blank = make_pdf('duplex_blank.pdf', 2)
        students = make_pdf('duplex_students.pdf', 2)
        one_a = make_pdf('late_one_a.pdf', 1)
        three_a = make_pdf('late_three_a.pdf', 3)
        one_b = make_pdf('late_one_b.pdf', 1)
        two_a = make_pdf('late_two_a.pdf', 2)
        two_b = make_pdf('late_two_b.pdf', 2)

        status, _ = _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                               body={'kind': 'blank', 'paths': [str(blank)]})
        self.assertEqual(status, 200)
        status, _ = _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                               body={'id': 'Q1', 'page': 1, 'label': '1', 'type': '填空', 'prompt': 'p',
                                     'answer': 'ok', 'rubric': 'ok', 'write_box': [0.2, 0.2, 0.5, 0.26], 'confirm': True})
        self.assertEqual(status, 200)
        status, _ = _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        self.assertEqual(status, 200)
        status, _ = _http_json(self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
                               body={'side': 'duplex', 'paths': [str(students)]})
        self.assertEqual(status, 200)
        status, committed = _http_json(self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
                                       body={'name': '双面批次'})
        self.assertEqual(status, 200)
        bid = committed['batch_id']

        fake_conn = ({'provider': 'mock', 'url': 'https://mock.local/v1', 'model': 'mock-flash', 'key': 'k',
                      '_grading_mode': 'fast', 'timeout_seconds': 60, 'max_calls': 50, '_auto_max_calls': False,
                      'parallel_limit': 1, '_meter': {'calls': 0, 'tokens': 0}}, None, 'issues')
        fake_result = {'results': [
            {'id': 'Q1', 'page': 1, 'verdict': 'correct', 'reviewed': False,
             'mark_box': [0.22, 0.21, 0.28, 0.25], 'transcription': 'ok'},
        ], 'auto_review_summary': {'attempted': 1, 'resolved': 1, 'remaining': 0}}
        with patch('server.workflow_ops._build_grade_connections', return_value=fake_conn), \
             patch('server.workflow_ops.grade_with_review', return_value=fake_result):
            status, task = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST',
                                      token=self.token, body={'mode': 'fast', 'submission_index': 0})
            self.assertEqual(status, 200)
            self.assertEqual(self._wait_task(task['id'])['status'], 'done')
        status, state = _http_json(self.base_url, '/api/batches', token=self.token)
        run_index = state['batches'][0]['submissions'][0]['run_index']
        status, _ = _http_json(self.base_url, f'/api/review/runs/{run_index}/items/Q1', method='PUT',
                               token=self.token, body={'verdict': 'incorrect'})
        self.assertEqual(status, 200)

        status, before_batches = _http_json(self.base_url, '/api/batches', token=self.token)
        status, before_run = _http_json(self.base_url, f'/api/review/runs/{run_index}', token=self.token)
        for pair in ((one_a, one_b), (three_a, one_b)):
            status, err = _http_json(self.base_url, f'/api/batches/{bid}/late/preview', method='POST',
                                     token=self.token, body={'paths': [str(p) for p in pair]})
            self.assertEqual(status, 400, err)
            self.assertIn('页数应为偶数', err['detail'])
        status, after_batches = _http_json(self.base_url, '/api/batches', token=self.token)
        status, after_run = _http_json(self.base_url, f'/api/review/runs/{run_index}', token=self.token)
        self.assertEqual(after_batches, before_batches)
        self.assertEqual(after_run, before_run)
        self.assertIsNone(self.app.state.session._late_preview)

        with patch('core.duplex_order.check_stack_order', side_effect=lambda pages, progress: pages):
            status, preview = _http_json(self.base_url, f'/api/batches/{bid}/late/preview', method='POST',
                                         token=self.token, body={'paths': [str(two_a), str(two_b)]})
        self.assertEqual(status, 200, preview)
        self.assertEqual(preview['count'], 2)
        self.assertEqual([r['mapping'] for r in preview['rows']], [[1, 2], [1, 2]])
        papers = self.app.state.session._late_preview[5]
        self.assertEqual(papers[0]['pages'][0]['image'], load_pages(str(two_a))[0]['image'])
        self.assertEqual(papers[1]['pages'][0]['image'], load_pages(str(two_b))[0]['image'])
        status, late = _http_json(self.base_url, f'/api/batches/{bid}/late/commit', method='POST',
                                  token=self.token, body={'preview_id': preview['preview_id']})
        self.assertEqual(status, 200, late)
        self.assertEqual(len(late['ids']), 2)
        status, final_state = _http_json(self.base_url, '/api/batches', token=self.token)
        self.assertEqual(len(final_state['batches'][0]['submissions']), 3)
        self.assertEqual(final_state['batches'][0]['submissions'][0]['correct_count'], 0)

    def test_late_preview_is_bound_to_project_generation_and_batch(self):
        def make_pdf(name, text):
            return self._make_pdf(Path(self.tmp.name) / name, 1, text)

        blank = make_pdf('bind_blank.pdf', 'blank')
        students = make_pdf('bind_student.pdf', 'student')
        first = make_pdf('first.pdf', 'first')
        second = make_pdf('second.pdf', 'second')
        third = make_pdf('third.pdf', 'third')
        fourth = make_pdf('fourth.pdf', 'fourth')

        status, _ = _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                               body={'kind': 'blank', 'paths': [str(blank)]})
        self.assertEqual(status, 200)
        status, _ = _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                               body={'id': 'Q1', 'page': 1, 'label': '1', 'type': '填空', 'prompt': 'p',
                                     'answer': 'ok', 'rubric': 'ok', 'write_box': [0.2, 0.2, 0.5, 0.26], 'confirm': True})
        self.assertEqual(status, 200)
        status, _ = _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        self.assertEqual(status, 200)
        status, _ = _http_json(self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
                               body={'side': 'fronts', 'paths': [str(students)]})
        self.assertEqual(status, 200)
        status, committed = _http_json(self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
                                       body={'name': '隔离批次'})
        self.assertEqual(status, 200)
        bid = committed['batch_id']

        def media_status(preview_id, target_batch=bid):
            path = (f'/api/media/late/0/0?token={self.token}'
                    f'&preview_id={preview_id}&batch_id={target_batch}')
            try:
                with urlrequest.urlopen(f'{self.base_url}{path}', timeout=5) as resp:
                    return resp.status
            except urlerror.HTTPError as exc:
                return exc.code

        status, p1 = _http_json(self.base_url, f'/api/batches/{bid}/late/preview', method='POST',
                                token=self.token, body={'paths': [str(first)]})
        self.assertEqual(status, 200)
        status, p2 = _http_json(self.base_url, f'/api/batches/{bid}/late/preview', method='POST',
                                token=self.token, body={'paths': [str(second)]})
        self.assertEqual(status, 200)
        self.assertNotEqual(p1['preview_id'], p2['preview_id'])
        self.assertEqual(media_status(p1['preview_id']), 400)
        self.assertEqual(media_status(p2['preview_id']), 200)
        status, _ = _http_json(self.base_url, f'/api/batches/{bid}/late/commit', method='POST',
                               token=self.token, body={'preview_id': p1['preview_id']})
        self.assertEqual(status, 400)
        status, _ = _http_json(self.base_url,
                               f'/api/batches/{bid}/late/preview?preview_id={p1["preview_id"]}',
                               method='DELETE', token=self.token)
        self.assertEqual(status, 400)
        status, ok = _http_json(self.base_url, f'/api/batches/{bid}/late/commit', method='POST',
                                token=self.token, body={'preview_id': p2['preview_id']})
        self.assertEqual(status, 200, ok)
        self.assertEqual(ok['ids'], [1])

        a_path = Path(self.tmp.name) / 'project_a.gradedesk.json'
        b_path = Path(self.tmp.name) / 'project_b.gradedesk.json'
        status, _ = _http_json(self.base_url, '/api/projects/save', method='POST', token=self.token,
                               body={'path': str(a_path)})
        self.assertEqual(status, 200)
        status, _ = _http_json(self.base_url, '/api/projects/save', method='POST', token=self.token,
                               body={'path': str(b_path)})
        self.assertEqual(status, 200)
        status, _ = _http_json(self.base_url, '/api/projects/open', method='POST', token=self.token,
                               body={'path': str(a_path), 'discard_unsaved': True})
        self.assertEqual(status, 200)
        status, pa = _http_json(self.base_url, f'/api/batches/{bid}/late/preview', method='POST',
                                token=self.token, body={'paths': [str(third)]})
        self.assertEqual(status, 200)
        status, _ = _http_json(self.base_url, '/api/projects/open', method='POST', token=self.token,
                               body={'path': str(b_path), 'discard_unsaved': True})
        self.assertEqual(status, 200)
        self.assertIsNone(self.app.state.session._late_preview)
        self.assertEqual(media_status(pa['preview_id']), 400)
        status, err = _http_json(self.base_url, f'/api/batches/{bid}/late/commit', method='POST',
                                 token=self.token, body={'preview_id': pa['preview_id']})
        self.assertEqual(status, 400)
        status, _ = _http_json(self.base_url,
                               f'/api/batches/{bid}/late/preview?preview_id={pa["preview_id"]}',
                               method='DELETE', token=self.token)
        self.assertEqual(status, 400)
        self.assertNotIn('third.pdf', b_path.read_text(encoding='utf-8'))

        status, pb = _http_json(self.base_url, f'/api/batches/{bid}/late/preview', method='POST',
                                token=self.token, body={'paths': [str(fourth)]})
        self.assertEqual(status, 200)
        status, ok = _http_json(self.base_url, f'/api/batches/{bid}/late/commit', method='POST',
                                token=self.token, body={'preview_id': pb['preview_id']})
        self.assertEqual(status, 200, ok)
        status, _ = _http_json(self.base_url, '/api/projects/save', method='POST', token=self.token,
                               body={'path': str(b_path)})
        self.assertEqual(status, 200)
        status, _ = _http_json(self.base_url, '/api/projects/open', method='POST', token=self.token,
                               body={'path': str(b_path), 'discard_unsaved': True})
        self.assertEqual(status, 200)
        self.assertIn('fourth.pdf', b_path.read_text(encoding='utf-8'))
        status, reopened = _http_json(self.base_url, '/api/batches', token=self.token)
        self.assertEqual(len(reopened['batches'][0]['submissions']), 3)

    def test_step3_late_preview_commit_only_scope_and_single_rescan(self):
        import fitz
        from unittest.mock import patch
        from core.engine import load_pages

        def make_pdf(name, pages):
            path = Path(self.tmp.name) / name
            with fitz.open() as doc:
                for i in range(pages):
                    pg = doc.new_page(width=595, height=842)
                    pg.insert_text((72, 72), f'{name} page {i + 1}')
                doc.save(path)
            return path

        def wait_task(task_id):
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                status, snap = _http_json(self.base_url, f'/api/tasks/{task_id}', token=self.token)
                self.assertEqual(status, 200)
                if snap['status'] in ('done', 'error', 'cancelled'):
                    return snap
                time.sleep(0.03)
            self.fail(f'Task {task_id} did not finish')

        blank = make_pdf('late_blank.pdf', 1)
        students = make_pdf('late_students.pdf', 2)
        late = make_pdf('late_one.pdf', 1)

        status, _ = _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                               body={'kind': 'blank', 'paths': [str(blank)]})
        self.assertEqual(status, 200)
        status, _ = _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                               body={'id': 'Q1', 'page': 1, 'label': '1', 'type': '填空', 'prompt': 'p',
                                     'answer': 'ok', 'rubric': 'ok', 'write_box': [0.2, 0.2, 0.5, 0.26], 'confirm': True})
        self.assertEqual(status, 200)
        status, _ = _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        self.assertEqual(status, 200)
        status, cls = _http_json(self.base_url, '/api/classes', method='POST', token=self.token, body={'name': '补交班'})
        self.assertEqual(status, 200)
        status, roster = _http_json(self.base_url, f"/api/classes/{cls['id']}/students", method='PUT', token=self.token,
                                    body={'students': [{'number': '01', 'name': '甲'}, {'number': '02', 'name': '乙'}]})
        self.assertEqual(status, 200)
        first_student_id = roster['students'][0]['id']
        status, _ = _http_json(self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
                               body={'side': 'fronts', 'paths': [str(students)]})
        self.assertEqual(status, 200)
        status, committed = _http_json(self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
                                       body={'name': '补交批次', 'class_id': cls['id']})
        self.assertEqual(status, 200)
        bid = committed['batch_id']

        fake_conn = ({'provider': 'mock', 'url': 'https://mock.local/v1', 'model': 'mock-flash', 'key': 'k',
                      '_grading_mode': 'fast', 'timeout_seconds': 60, 'max_calls': 50, '_auto_max_calls': False,
                      'parallel_limit': 1, '_meter': {'calls': 0, 'tokens': 0}}, None, 'issues')
        fake_result = {'results': [
            {'id': 'Q1', 'page': 1, 'verdict': 'correct', 'reviewed': False,
             'mark_box': [0.22, 0.21, 0.28, 0.25], 'transcription': 'ok'},
        ], 'auto_review_summary': {'attempted': 1, 'resolved': 1, 'remaining': 0}}
        with patch('server.workflow_ops._build_grade_connections', return_value=fake_conn), \
             patch('server.workflow_ops.grade_with_review', return_value=fake_result):
            status, task = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST',
                                      token=self.token, body={'mode': 'fast', 'submission_index': 0})
            self.assertEqual(status, 200)
            self.assertEqual(wait_task(task['id'])['status'], 'done')

        status, state = _http_json(self.base_url, '/api/batches', token=self.token)
        run_index = state['batches'][0]['submissions'][0]['run_index']
        status, _ = _http_json(self.base_url, f'/api/review/runs/{run_index}/items/Q1', method='PUT',
                               token=self.token, body={'verdict': 'incorrect'})
        self.assertEqual(status, 200)

        # Preview holds papers without changing the batch.
        status, preview = _http_json(self.base_url, f'/api/batches/{bid}/late/preview', method='POST',
                                     token=self.token, body={'paths': [str(late)]})
        self.assertEqual(status, 200)
        self.assertEqual(preview['count'], 1)
        self.assertEqual(len(preview['rows']), 1)
        self.assertEqual(preview['rows'][0]['mapping'], [1])
        media_path = (f'/api/media/late/0/0?token={self.token}'
                      f'&preview_id={preview["preview_id"]}&batch_id={bid}')
        with urlrequest.urlopen(f'{self.base_url}{media_path}', timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertTrue(resp.headers.get_content_type().startswith('image/'))
        photo = Path(self.tmp.name) / 'late_photo.png'
        Image.new('RGB', (1200, 1700), 'white').save(photo)
        status, photo_preview = _http_json(self.base_url, f'/api/batches/{bid}/late/preview', method='POST',
                                           token=self.token, body={'paths': [str(photo)], 'is_photos': True})
        self.assertEqual(status, 200)
        self.assertEqual(photo_preview['count'], 1)
        status, latest_preview = _http_json(self.base_url, f'/api/batches/{bid}/late/preview', method='POST',
                                            token=self.token, body={'paths': [str(late)]})
        self.assertEqual(status, 200)
        status, before_commit = _http_json(self.base_url, '/api/batches', token=self.token)
        self.assertEqual(len(before_commit['batches'][0]['submissions']), 2)

        # Commit appends only at the end, keeping existing bindings and results.
        status, committed_late = _http_json(self.base_url, f'/api/batches/{bid}/late/commit', method='POST',
                                            token=self.token, body={'preview_id': latest_preview['preview_id']})
        self.assertEqual(status, 200)
        self.assertEqual(committed_late['ids'], [2])
        def assert_teacher_verdict(rows):
            detail_status, detail = _http_json(self.base_url, f"/api/review/runs/{rows[0]['run_index']}",
                                               token=self.token)
            self.assertEqual(detail_status, 200)
            self.assertEqual(detail['items'][0]['verdict'], 'incorrect')
            self.assertEqual(detail['items'][0]['reason'], '教师已核对原卷并确认判分')

        subs = committed_late['batches']['batches'][0]['submissions']
        self.assertEqual(len(subs), 3)
        self.assertEqual(subs[0]['correct_count'], 0)
        assert_teacher_verdict(subs)
        self.assertFalse(subs[1]['graded'])
        self.assertFalse(subs[2]['graded'])

        # Auto-pair scope is restricted to only_ids, never re-pairing existing sheets.
        status, _ = _http_json(self.base_url, f'/api/batches/{bid}/pairing', method='POST', token=self.token,
                               body={'assignments': {'0': first_student_id}, 'absent_student_ids': []})
        self.assertEqual(status, 200)
        status, _ = _http_json(self.base_url, f'/api/batches/{bid}/auto-pair', method='POST', token=self.token,
                               body={'only_ids': [0]})
        self.assertEqual(status, 400)
        with patch('server.workflow_ops.read_headers', return_value={}) as headers:
            status, pair_task = _http_json(self.base_url, f'/api/batches/{bid}/auto-pair', method='POST',
                                           token=self.token, body={'only_ids': [2]})
            self.assertEqual(status, 200)
            self.assertEqual(wait_task(pair_task['id'])['status'], 'done')
            self.assertEqual([item[0] for item in headers.call_args[0][0]], [2])
        status, paired = _http_json(self.base_url, '/api/batches', token=self.token)
        self.assertEqual(paired['batches'][0]['submissions'][0]['student_id'], first_student_id)
        self.assertEqual(paired['batches'][0]['submissions'][1]['student_id'], '')

        # Grading only late ids leaves the rest untouched.
        with patch('server.workflow_ops._build_grade_connections', return_value=fake_conn), \
             patch('server.workflow_ops.grade_with_review', return_value=fake_result) as grader:
            status, grade_task = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST',
                                            token=self.token, body={'mode': 'fast', 'only_ids': [2]})
            self.assertEqual(status, 200)
            self.assertEqual(wait_task(grade_task['id'])['status'], 'done')
            self.assertEqual(grader.call_count, 1)
        status, after_late_grade = _http_json(self.base_url, '/api/batches', token=self.token)
        subs = after_late_grade['batches'][0]['submissions']
        self.assertTrue(subs[2]['graded'])
        self.assertFalse(subs[1]['graded'])
        self.assertEqual(subs[0]['correct_count'], 0)  # teacher verdict kept
        assert_teacher_verdict(subs)

        # Single rescan refuses graded sheets and never replaces on page-count mismatch.
        status, _ = _http_json(self.base_url, f'/api/batches/{bid}/submissions/0/rescan', method='POST',
                               token=self.token, body={})
        self.assertEqual(status, 400)
        with urlrequest.urlopen(f'{self.base_url}/api/media/submission/1/0?token={self.token}', timeout=5) as resp:
            original_bytes = resp.read()
        with patch('server.workflow_ops.capture', return_value=load_pages(str(students))) as captured:
            status, _ = _http_json(self.base_url, f'/api/batches/{bid}/submissions/1/rescan', method='POST',
                                   token=self.token, body={})
            self.assertEqual(status, 400)
            self.assertEqual(captured.call_args[0][2], False)  # single sheet
            self.assertIsNone(captured.call_args[0][3])  # follow configured scan profile
        with urlrequest.urlopen(f'{self.base_url}/api/media/submission/1/0?token={self.token}', timeout=5) as resp:
            self.assertEqual(resp.read(), original_bytes)
        replacement = load_pages(str(blank))
        with patch('server.workflow_ops.capture', return_value=replacement):
            status, rescanned = _http_json(self.base_url, f'/api/batches/{bid}/submissions/1/rescan', method='POST',
                                           token=self.token, body={})
            self.assertEqual(status, 200, rescanned)
            self.assertEqual(len(rescanned['batches']['batches'][0]['submissions']), 3)
        with urlrequest.urlopen(f'{self.base_url}/api/media/submission/1/0?token={self.token}', timeout=5) as resp:
            self.assertNotEqual(resp.read(), original_bytes)

        # Rescan can also take a PDF/image path or auto-deskewed photo instead of the scanner.
        blank_png = Path(self.tmp.name) / 'blank_page.png'
        with fitz.open(str(blank)) as doc:
            doc[0].get_pixmap(dpi=150).save(str(blank_png))
        status, detail = _http_json(self.base_url, f'/api/batches/{bid}/submissions/1/rescan',
                                    method='POST', token=self.token, body={'paths': [str(blank)]})
        self.assertEqual(status, 200, detail)
        with patch('core.equipment.read_photos', return_value=load_pages(str(blank))) as photos:
            status, detail = _http_json(self.base_url, f'/api/batches/{bid}/submissions/1/rescan',
                                        method='POST', token=self.token,
                                        body={'paths': [str(blank_png)], 'is_photos': True})
            self.assertEqual(status, 200, detail)
            self.assertEqual(photos.call_count, 1)

        # Full regrade covers all sheets but still preserves teacher decisions.
        with patch('server.workflow_ops._build_grade_connections', return_value=fake_conn), \
             patch('server.workflow_ops.grade_with_review', return_value=fake_result) as grader:
            status, full_task = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST',
                                           token=self.token, body={'mode': 'fast', 'full': True})
            self.assertEqual(status, 200)
            self.assertEqual(wait_task(full_task['id'])['status'], 'done')
            self.assertEqual(grader.call_count, 3)
        status, after_full = _http_json(self.base_url, '/api/batches', token=self.token)
        subs = after_full['batches'][0]['submissions']
        self.assertTrue(all(s['graded'] for s in subs))
        self.assertEqual(subs[0]['correct_count'], 0)  # teacher verdict not overwritten
        assert_teacher_verdict(subs)

        # Clearing one sheet's grade enables rescanning only that sheet.
        status, cleared = _http_json(self.base_url, f'/api/batches/{bid}/submissions/0/clear-grade',
                                     method='POST', token=self.token, body={})
        self.assertEqual(status, 200, cleared)
        subs = cleared['batches']['batches'][0]['submissions']
        self.assertFalse(subs[0]['graded'])
        self.assertTrue(subs[1]['graded'])
        self.assertTrue(subs[2]['graded'])
        status, _ = _http_json(self.base_url, f'/api/batches/{bid}/submissions/0/clear-grade',
                               method='POST', token=self.token, body={})
        self.assertEqual(status, 400)
        with urlrequest.urlopen(f'{self.base_url}/api/media/submission/0/0?token={self.token}', timeout=5) as resp:
            original_first = resp.read()
        with patch('server.workflow_ops.capture', return_value=load_pages(str(blank))):
            status, _ = _http_json(self.base_url, f'/api/batches/{bid}/submissions/0/rescan',
                                   method='POST', token=self.token, body={})
            self.assertEqual(status, 200)
        with urlrequest.urlopen(f'{self.base_url}/api/media/submission/0/0?token={self.token}', timeout=5) as resp:
            self.assertNotEqual(resp.read(), original_first)

    def test_step4_review_step5_print_reports_and_learning_archive(self):
        import fitz

        # Build a 1-page blank PDF and 1 student submission with 1 pending issue
        blank_pdf = Path(self.tmp.name) / 's1_blank.pdf'
        with fitz.open() as doc:
            pg = doc.new_page(width=595, height=842)
            pg.insert_text((72, 72), 'Unit 1 Quiz')
            doc.save(blank_pdf)

        status, _ = _http_json(
            self.base_url, '/api/setup/import', method='POST', token=self.token,
            body={'kind': 'blank', 'paths': [str(blank_pdf)]},
        )
        self.assertEqual(status, 200)

        for qid, ans, box in (('Q1', 'cat', [0.2, 0.2, 0.45, 0.25]), ('Q2', 'dog', [0.2, 0.35, 0.45, 0.4])):
            status, _ = _http_json(
                self.base_url, '/api/questions', method='POST', token=self.token,
                body={'id': qid, 'page': 1, 'label': qid, 'type': '拼写', 'prompt': qid,
                      'answer': ans, 'rubric': f'拼写 {ans} 得分', 'write_box': box, 'confirm': True},
            )
            self.assertEqual(status, 200)
        status, _ = _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        self.assertEqual(status, 200)

        status, cls = _http_json(self.base_url, '/api/classes', method='POST', token=self.token, body={'name': '三年级2班'})
        cid = cls['id']
        status, stu = _http_json(
            self.base_url, f'/api/classes/{cid}/students', method='PUT', token=self.token,
            body={'students': [{'number': '01', 'name': '张小华'}]},
        )
        sid = stu['students'][0]['id']

        status, _ = _http_json(
            self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
            body={'side': 'fronts', 'paths': [str(blank_pdf)]},
        )
        self.assertEqual(status, 200)
        status, committed = _http_json(
            self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
            body={'name': '第一单元测验', 'class_id': cid},
        )
        bid = committed['batch_id']
        status, _ = _http_json(
            self.base_url, f'/api/batches/{bid}/pairing', method='POST', token=self.token,
            body={'assignments': {'0': sid}, 'absent_student_ids': []},
        )
        self.assertEqual(status, 200)

        # Inject a template-space run with 1 decided item and 1 pending issue
        sess = self.app.state.session
        front_page = sess.project['submissions'][0]['pages'][0]
        sess.project['runs'].append({
            'submission': 0,
            'revision': sess.project['revision'],
            'coordinate_space': 'template',
            'review_pages': {'1': front_page},
            'results': [
                {'id': 'Q1', 'page': 1, 'verdict': 'correct', 'reviewed': True, 'transcription': 'cat',
                 'mark_box': [0.22, 0.21, 0.28, 0.25], 'answer_bbox': [0.22, 0.21, 0.35, 0.25]},
                {'id': 'Q2', 'page': 1, 'verdict': 'needs_review', 'reviewed': False, 'transcription': 'dag',
                 'mark_box': [0.22, 0.36, 0.35, 0.40], 'answer_bbox': [0.22, 0.36, 0.35, 0.40]},
            ],
        })

        # Step 4: review state, media, update, undo restore, then finalize verdict & offset
        status, rstate = _http_json(self.base_url, '/api/review/state', token=self.token)
        self.assertEqual(status, 200)
        self.assertEqual(rstate['total_issues'], 1)
        self.assertEqual(rstate['issues'][0]['id'], 'Q2')

        with urlrequest.urlopen(f'{self.base_url}/api/media/review/0/1?token={self.token}', timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertTrue(resp.headers.get_content_type().startswith('image/'))

        status, upd = _http_json(
            self.base_url, '/api/review/runs/0/items/Q2', method='PUT', token=self.token,
            body={'verdict': 'incorrect', 'mark_box': [0.24, 0.36, 0.36, 0.40], 'reviewed': True},
        )
        self.assertEqual(status, 200)
        self.assertEqual(upd['review']['total_issues'], 0)
        self.assertTrue(len(upd['review']['journal']) >= 1)

        # Undo restore should bring issue back
        status, restored = _http_json(
            self.base_url, '/api/review/runs/0/items/Q2/restore', method='POST', token=self.token,
            body=upd['before'],
        )
        self.assertEqual(status, 200)
        self.assertEqual(restored['review']['total_issues'], 1)

        # Finalize verdict so Step 5 is unblocked
        status, _ = _http_json(
            self.base_url, '/api/review/runs/0/items/Q2', method='PUT', token=self.token,
            body={'verdict': 'incorrect', 'reviewed': True},
        )
        self.assertEqual(status, 200)

        status, off = _http_json(
            self.base_url, '/api/review/batch-offset', method='POST', token=self.token,
            body={'batch_id': bid, 'side': 1, 'dx': 1.5, 'dy': -0.5},
        )
        self.assertEqual(status, 200)
        self.assertEqual(off['offset'], [1.5, -0.5])

        # Step 5: print state, calibration, export digital PDF, export overlay PDF, confirm job, report, scorecard, CSV
        status, pstate = _http_json(self.base_url, f'/api/print/state?batch_id={bid}', token=self.token)
        self.assertEqual(status, 200)
        self.assertTrue(pstate['faces'][0]['ready'])
        self.assertEqual(pstate['stats']['complete'], 1)

        status, cal = _http_json(
            self.base_url, '/api/print/calibration', method='PUT', token=self.token,
            body={'side': 1, 'shifts': [1.0, -2.0, 1.2, -1.8]},
        )
        self.assertEqual(status, 200)
        self.assertEqual(cal['shifts'], [1.0, -2.0, 1.2, -1.8])

        digital_out = Path(self.tmp.name) / 'graded_digital.pdf'
        status, dig = _http_json(
            self.base_url, '/api/print/export-digital', method='POST', token=self.token,
            body={'batch_id': bid, 'path': str(digital_out), 'annotated': True},
        )
        self.assertEqual(status, 200)
        self.assertTrue(digital_out.is_file() and digital_out.read_bytes().startswith(b'%PDF-'))

        overlay_dir = Path(self.tmp.name) / 'overlay_out'
        status, ov = _http_json(
            self.base_url, '/api/print/face-pdf', method='POST', token=self.token,
            body={'batch_id': bid, 'side': 1, 'action': 'export', 'folder': str(overlay_dir)},
        )
        self.assertEqual(status, 200)
        self.assertTrue(Path(ov['path']).is_file())

        status, conf = _http_json(
            self.base_url, f"/api/print/jobs/{ov['job']['id']}/confirm", method='POST', token=self.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(conf['state']['steps']['states'][4], '已完成')

        report_out = Path(self.tmp.name) / 'report.pdf'
        status, rep = _http_json(
            self.base_url, '/api/print/report', method='POST', token=self.token,
            body={'batch_id': bid, 'action': 'export', 'path': str(report_out)},
        )
        self.assertEqual(status, 200)
        self.assertTrue(report_out.is_file() and report_out.read_bytes().startswith(b'%PDF-'))

        scorecard_out = Path(self.tmp.name) / 'scorecard.pdf'
        status, sc = _http_json(
            self.base_url, '/api/print/scorecard', method='POST', token=self.token,
            body={'batch_id': bid, 'action': 'export', 'path': str(scorecard_out)},
        )
        self.assertEqual(status, 200)
        self.assertTrue(scorecard_out.is_file() and scorecard_out.read_bytes().startswith(b'%PDF-'))

        stats_csv = Path(self.tmp.name) / 'stats.csv'
        status, _ = _http_json(
            self.base_url, '/api/print/export-stats-csv', method='POST', token=self.token,
            body={'batch_id': bid, 'path': str(stats_csv)},
        )
        self.assertEqual(status, 200)
        self.assertIn('Q2', stats_csv.read_text(encoding='utf-8-sig'))

        # Learning archive & query & CSV export
        status, arch = _http_json(
            self.base_url, '/api/learning/archive', method='POST', token=self.token,
            body={'batch_id': bid, 'name': '第一单元测验', 'day': '2026-12-19'},
        )
        self.assertEqual(status, 200)
        self.assertEqual(arch['saved_rows'], 2)

        status, learn = _http_json(self.base_url, f'/api/learning/classes/{cid}', token=self.token)
        self.assertEqual(status, 200)
        self.assertEqual(learn['total_records'], 2)
        self.assertEqual(learn['wrong_count'], 1)

        learn_csv = Path(self.tmp.name) / 'learning.csv'
        status, _ = _http_json(
            self.base_url, '/api/learning/export-csv', method='POST', token=self.token,
            body={'class_id': cid, 'path': str(learn_csv)},
        )
        self.assertEqual(status, 200)
        self.assertTrue(learn_csv.is_file())

    def test_step2_teacher_override_quick_answers_drafts_and_supplement(self):
        import fitz
        from unittest.mock import patch

        def wait_task(task_id):
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                status, snap = _http_json(self.base_url, f'/api/tasks/{task_id}', token=self.token)
                self.assertEqual(status, 200)
                if snap['status'] in ('done', 'error', 'cancelled'):
                    return snap
                time.sleep(0.02)
            self.fail('任务超时')

        blank = Path(self.tmp.name) / 'step2_blank.pdf'
        with fitz.open() as doc:
            pg = doc.new_page(width=595, height=842)
            pg.insert_text((72, 72), 'Step2 Blank')
            doc.save(blank)
        status, _ = _http_json(
            self.base_url, '/api/setup/import', method='POST', token=self.token,
            body={'kind': 'blank', 'paths': [str(blank)], 'teacher_reference': True},
        )
        self.assertEqual(status, 200)

        for qid, label, ans, rubric, needs_context, confirm in (
            ('Q1', '1', 'apple', '拼写为 apple 得满分', True, False),
            ('Q2', '2', '', '', True, False),
            ('Q3', '3', 'pear', '拼写为 pear 得满分', False, True),
        ):
            status, _ = _http_json(
                self.base_url, '/api/questions', method='POST', token=self.token,
                body={
                    'id': qid, 'page': 1, 'label': label, 'type': '填空',
                    'prompt': f'填写 {label}', 'answer': ans, 'rubric': rubric,
                    'needs_context': needs_context, 'confirm': confirm,
                    'write_box': [0.2, 0.2, 0.5, 0.26],
                },
            )
            self.assertEqual(status, 200)

        def by_id(items, qid):
            return next(q for q in items if q['id'] == qid)

        # 教师裁定：仅确认资料齐全的题，答案/评分规则为空的题必须跳过，已确认内容不被覆盖
        status, override = _http_json(
            self.base_url, '/api/questions/bulk-confirm', method='POST', token=self.token,
            body={'override_ids': ['Q1', 'Q2', 'Q3']},
        )
        self.assertEqual(status, 200)
        self.assertEqual(override['confirmed'], 2)
        self.assertEqual(override['skipped'], 1)
        items = override['questions']['items']
        self.assertTrue(by_id(items, 'Q1')['confirmed'])
        self.assertFalse(by_id(items, 'Q1')['needs_context'])
        self.assertEqual(by_id(items, 'Q1')['answer'], 'apple')
        self.assertFalse(by_id(items, 'Q2')['confirmed'])
        self.assertTrue(by_id(items, 'Q2')['needs_context'])
        self.assertEqual(by_id(items, 'Q3')['answer'], 'pear')

        # 快速粘贴解析（预览不落盘）与默认不覆盖已有答案
        status, preview = _http_json(
            self.base_url, '/api/questions/quick-answers', method='POST', token=self.token,
            body={'pasted': '1-3 ABC', 'preview': True},
        )
        self.assertEqual(status, 200)
        self.assertEqual(preview['parsed'], 3)
        self.assertEqual(by_id(preview['items'], 'Q2')['answer'], 'B')
        status, unchanged = _http_json(self.base_url, '/api/questions', token=self.token)
        self.assertEqual(by_id(unchanged['items'], 'Q2')['answer'], '')

        status, saved = _http_json(
            self.base_url, '/api/questions/quick-answers', method='POST', token=self.token,
            body={'items': preview['items'], 'overwrite': False},
        )
        self.assertEqual(status, 200)
        self.assertEqual(saved['filled'], 1)
        self.assertEqual(saved['skipped'], 2)
        items = saved['questions']['items']
        self.assertEqual(by_id(items, 'Q1')['answer'], 'apple')
        self.assertEqual(by_id(items, 'Q3')['answer'], 'pear')
        self.assertEqual(by_id(items, 'Q2')['answer'], 'B')
        self.assertFalse(by_id(items, 'Q2')['needs_context'])
        self.assertTrue(by_id(items, 'Q2')['rubric'])

        status, overwritten = _http_json(
            self.base_url, '/api/questions/quick-answers', method='POST', token=self.token,
            body={'items': [{'id': 'Q1', 'answer': 'A'}], 'overwrite': True},
        )
        self.assertEqual(status, 200)
        self.assertEqual(by_id(overwritten['questions']['items'], 'Q1')['answer'], 'A')
        self.assertEqual(by_id(overwritten['questions']['items'], 'Q3')['answer'], 'pear')
        status, invalid = _http_json(
            self.base_url, '/api/questions/quick-answers', method='POST', token=self.token,
            body={'pasted': '完全无法解析的一段文字', 'preview': True},
        )
        self.assertEqual(status, 400)

        # 模型答案草稿只读接口
        status, drafts = _http_json(self.base_url, '/api/questions/drafts', token=self.token)
        self.assertEqual(status, 200)
        self.assertEqual(drafts['items'], [])
        self.app.state.session.project.setdefault('drafts', []).append(
            {'model': 'demo-model', 'data': {'questions': [{'id': 'Q1'}]}}
        )
        status, drafts = _http_json(self.base_url, '/api/questions/drafts', token=self.token)
        self.assertEqual(status, 200)
        self.assertEqual(drafts['items'][0]['model'], 'demo-model')

        # AI 补全选中缺答：无资料、无待处理题均拒绝；仅补选中题，不动已确认题
        status, _ = _http_json(
            self.base_url, '/api/questions/supplement', method='POST', token=self.token,
            body={'question_ids': ['Q2']},
        )
        self.assertEqual(status, 400)
        context_pdf = Path(self.tmp.name) / 'context.pdf'
        with fitz.open() as doc:
            pg = doc.new_page(width=595, height=842)
            pg.insert_text((72, 72), 'Listening transcript')
            doc.save(context_pdf)
        status, _ = _http_json(
            self.base_url, '/api/setup/import', method='POST', token=self.token,
            body={'kind': 'context', 'paths': [str(context_pdf)]},
        )
        self.assertEqual(status, 200)
        status, _ = _http_json(
            self.base_url, '/api/questions/supplement', method='POST', token=self.token,
            body={'question_ids': ['Q3']},
        )
        self.assertEqual(status, 400)
        status, _ = _http_json(
            self.base_url, '/api/questions', method='POST', token=self.token,
            body={'id': 'Q4', 'page': 1, 'label': '4', 'type': '填空', 'prompt': '听录音填写',
                  'answer': '', 'rubric': '', 'needs_context': True,
                  'write_box': [0.2, 0.4, 0.5, 0.46]},
        )
        self.assertEqual(status, 200)
        with patch('server.workflow_ops._answer_config', return_value={'model': 'demo'}), \
                patch('server.workflow_ops.validate_connection'), \
                patch('core.answers.fill_missing_answers', return_value={
                    'Q4': {'answer': 'banana', 'rubric': 'banana 得分', 'needs_context': False,
                           'context_note': '', 'evidence_pages': []}
                }) as filled:
            status, started = _http_json(
                self.base_url, '/api/questions/supplement', method='POST', token=self.token,
                body={'question_ids': ['Q4', 'Q3']},
            )
            self.assertEqual(status, 200)
            done = wait_task(started['id'])
            self.assertEqual(done['status'], 'done', done)
            self.assertEqual(done['result']['resolved'], 1)
            self.assertEqual([q['id'] for q in filled.call_args.args[2]], ['Q4'])
        status, after = _http_json(self.base_url, '/api/questions', token=self.token)
        self.assertEqual(by_id(after['items'], 'Q4')['answer'], 'banana')
        self.assertFalse(by_id(after['items'], 'Q4')['needs_context'])
        self.assertEqual(by_id(after['items'], 'Q1')['answer'], 'A')
        self.assertEqual(by_id(after['items'], 'Q3')['answer'], 'pear')

    def test_quick_answers_preserves_teacher_verdict_and_invalidates_print(self):
        import fitz
        from server import workflow_ops as wf

        blank = Path(self.tmp.name) / 'qa_blank.pdf'
        with fitz.open() as doc:
            pg = doc.new_page(width=595, height=842)
            pg.insert_text((72, 72), 'Quick Answers Blank')
            doc.save(blank)
        status, _ = _http_json(
            self.base_url, '/api/setup/import', method='POST', token=self.token,
            body={'kind': 'blank', 'paths': [str(blank)], 'teacher_reference': True},
        )
        self.assertEqual(status, 200)
        status, _ = _http_json(
            self.base_url, '/api/questions', method='POST', token=self.token,
            body={'id': 'Q1', 'page': 1, 'label': '1', 'type': '填空', 'prompt': 'Write',
                  'answer': 'apple', 'rubric': '拼写正确得分', 'confirm': True,
                  'write_box': [0.2, 0.2, 0.5, 0.26]},
        )
        self.assertEqual(status, 200)
        session = self.app.state.session
        with session._lock:
            session.project['batches'] = [{'id': 'b1', 'name': '第一批次', 'count': 1}]
            session.project['submissions'] = [{'batch_id': 'b1', 'name': 'S1', 'excluded': False}]
            session.project['runs'] = [{
                'submission': 0, 'revision': session.project['revision'], 'batch_id': 'b1',
                'results': [{'id': 'Q1', 'verdict': 'correct', 'reason': '教师已核对原卷并确认判分',
                             'reviewed': True, 'teacher_verdict': 'correct'}],
            }]
            session.project['print_jobs'] = [{'batch_id': 'b1', 'revision': session.project['revision'],
                                              'side': 0, 'stale': False}]

        res = wf.quick_answers(session, items=[{'id': 'Q1', 'answer': 'A'}], overwrite=True)
        self.assertEqual(res['filled'], 1)
        with session._lock:
            row = session.project['runs'][0]['results'][0]
            self.assertTrue(row['answer_stale'])
            self.assertEqual(row['verdict'], 'correct')
            self.assertEqual(row['reason'], '教师已核对原卷并确认判分')
            self.assertTrue(session.project['print_jobs'][0]['stale'])
            self.assertEqual(session.project['questions'][0]['answer'], 'A')

    def test_step2_recognize_selected_questions_batch(self):
        import fitz
        import time
        from unittest.mock import patch

        def wait_task(task_id):
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                status, snap = _http_json(self.base_url, f'/api/tasks/{task_id}', token=self.token)
                self.assertEqual(status, 200)
                if snap['status'] in ('done', 'error', 'cancelled'):
                    return snap
                time.sleep(0.02)
            self.fail('任务超时')

        blank = Path(self.tmp.name) / 'recognize_blank.pdf'
        with fitz.open() as doc:
            pg = doc.new_page(width=595, height=842)
            pg.insert_text((72, 72), 'Recognize Blank')
            doc.save(blank)
        status, _ = _http_json(
            self.base_url, '/api/setup/import', method='POST', token=self.token,
            body={'kind': 'blank', 'paths': [str(blank)], 'teacher_reference': True},
        )
        self.assertEqual(status, 200)
        status, _ = _http_json(
            self.base_url, '/api/questions', method='POST', token=self.token,
            body={'id': 'Q1', 'page': 1, 'label': '1', 'type': '填空', 'prompt': 'Write',
                  'answer': 'apple', 'rubric': '拼写正确得分', 'confirm': True,
                  'write_box': [0.2, 0.2, 0.5, 0.26]},
        )
        self.assertEqual(status, 200)
        for qid, box in (('Q31', [0.2, 0.5, 0.5, 0.56]), ('Q32', [0.2, 0.6, 0.5, 0.66])):
            status, _ = _http_json(
                self.base_url, '/api/questions', method='POST', token=self.token,
                body={'id': qid, 'page': 1, 'label': '第31题', 'type': '填空', 'write_box': box},
            )
            self.assertEqual(status, 200)
        proposals = [
            {'question_id': 'Q31', 'original': {'id': 'Q31'}, 'patch': {
                'id': 'P1-Q4-下格', 'label': '4.下格', 'group': '二年级第一学期练习15',
                'type': '十字数阵填数', 'prompt': '把3、4、6、7填入空格，使横行竖列和为16',
                'answer': '4', 'rubric': '该格填4得1分，其他不得分。',
                'needs_context': False, 'context_note': '',
            }},
            {'question_id': 'Q32', 'original': {'id': 'Q32'}, 'patch': {
                'id': 'P1-Q4-右格', 'label': '4.右格', 'group': '二年级第一学期练习15',
                'type': '十字数阵填数', 'prompt': '把3、4、6、7填入空格，使横行竖列和为16',
                'answer': '7', 'rubric': '该格填7得1分，其他不得分。',
                'needs_context': False, 'context_note': '',
            }},
        ]
        with patch('server.workflow_ops._answer_config', return_value={'model': 'demo'}), \
                patch('server.workflow_ops.validate_connection'), \
                patch('core.single_question.recognize_questions', return_value=proposals) as recognized:
            status, started = _http_json(
                self.base_url, '/api/questions/recognize', method='POST', token=self.token,
                body={'question_ids': ['Q31', 'Q32']},
            )
            self.assertEqual(status, 200)
            done = wait_task(started['id'])
            self.assertEqual(done['status'], 'done', done)
            self.assertEqual(done['result']['updated'], 2)
            self.assertEqual([q['id'] for q in recognized.call_args.args[1]], ['Q31', 'Q32'])
        status, after = _http_json(self.base_url, '/api/questions', token=self.token)
        items = {q['id']: q for q in after['items']}
        self.assertNotIn('Q31', items)
        self.assertNotIn('Q32', items)
        self.assertEqual(items['Q1']['answer'], 'apple')
        target = items['P1-Q4-下格']
        self.assertEqual(target['label'], '4.下格')
        self.assertEqual(target['group'], '二年级第一学期练习15')
        self.assertEqual(target['type'], '十字数阵填数')
        self.assertEqual(target['answer'], '4')
        self.assertEqual(target['rubric'], '该格填4得1分，其他不得分。')
        self.assertEqual(target['write_box'], [0.2, 0.5, 0.5, 0.56])
        self.assertEqual(items['P1-Q4-右格']['answer'], '7')

        # 已有批改结果引用题 ID 时，拒绝改 ID，避免破坏教师改判关联
        session = self.app.state.session
        with session._lock:
            session.project['runs'] = [{
                'submission': 0, 'revision': session.project['revision'], 'batch_id': 'b1',
                'results': [{'id': 'Q1', 'verdict': 'correct', 'teacher_verdict': 'correct'}],
            }]
        blocked = [{'question_id': 'Q1', 'original': {'id': 'Q1'}, 'patch': {'id': 'P1-Q1'}}]
        with patch('server.workflow_ops._answer_config', return_value={'model': 'demo'}), \
                patch('server.workflow_ops.validate_connection'), \
                patch('core.single_question.recognize_questions', return_value=blocked):
            status, started = _http_json(
                self.base_url, '/api/questions/recognize', method='POST', token=self.token,
                body={'question_ids': ['Q1']},
            )
            self.assertEqual(status, 200)
            done = wait_task(started['id'])
            self.assertEqual(done['status'], 'error')
            self.assertIn('已有批改结果引用', done['error'])

    def test_step5_reframe_by_selected_sheets_and_sample(self):
        import base64
        import fitz
        from unittest.mock import patch
        from core.engine import load_pages

        blank = Path(self.tmp.name) / 'reframe_blank.pdf'
        with fitz.open() as doc:
            pg = doc.new_page(width=595, height=842)
            pg.insert_text((72, 72), 'Reframe Blank')
            doc.save(blank)
        status, _ = _http_json(
            self.base_url, '/api/setup/import', method='POST', token=self.token,
            body={'kind': 'blank', 'paths': [str(blank)], 'teacher_reference': True},
        )
        self.assertEqual(status, 200)
        status, _ = _http_json(
            self.base_url, '/api/questions', method='POST', token=self.token,
            body={'id': 'Q1', 'page': 1, 'label': '1', 'type': '填空', 'prompt': 'Write',
                  'answer': 'apple', 'rubric': '拼写正确得分', 'confirm': True,
                  'write_box': [0.2, 0.2, 0.5, 0.26]},
        )
        self.assertEqual(status, 200)
        session = self.app.state.session
        sample_page = load_pages(str(blank))[0]
        with session._lock:
            session.project['batches'] = [{'id': 'b1', 'name': '第一批次', 'count': 3}]
            session.project['submissions'] = [
                {'batch_id': 'b1', 'name': f'S{i}', 'id': f'id{i}', 'mapping': [1], 'excluded': False,
                 'pages': [sample_page]}
                for i in range(1, 4)
            ]
            session.project['print_jobs'] = [{'batch_id': 'b1', 'revision': session.project['revision'],
                                              'side': 1, 'stale': False}]
            session.project.setdefault('batch_print_frames', {})['b1'] = {
                '1': {'id3': {'marker': 'original'}}
            }

        def setup(action, body=None):
            return _http_json(self.base_url, '/api/print/paper-setup', method='POST', token=self.token,
                              body={'action': action, 'side': 1, 'batch_id': 'b1', **(body or {})})

        status, info = setup('reframe_info')
        self.assertEqual(status, 200)
        self.assertEqual(info['available'], 3)
        self.assertEqual(info['trained'], ['003'])
        self.assertEqual(info['batch_name'], '第一批次')

        status, _ = setup('reframe_preview', {'numbers': ''})
        self.assertEqual(status, 400)
        status, _ = setup('reframe_preview', {'numbers': '2-5', 'sample_no': '2'})
        self.assertEqual(status, 400)
        status, _ = setup('reframe_preview', {'numbers': '1-2', 'sample_no': '3'})
        self.assertEqual(status, 400)
        status, _ = setup('reframe_preview', {'numbers': '1-2', 'sample_no': '1,2'})
        self.assertEqual(status, 400)

        two_pages = Path(self.tmp.name) / 'two_pages.pdf'
        with fitz.open() as doc:
            doc.new_page(width=595, height=842)
            doc.new_page(width=595, height=842)
            doc.save(two_pages)
        status, _ = setup('reframe_preview', {'numbers': '1-2', 'path': str(two_pages)})
        self.assertEqual(status, 400)

        tiny_png = base64.b64encode(
            b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01'
            b'\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0'
            b'\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82'
        ).decode()
        frame = {'marker': 'calibrated', 'paper_mm': [210, 297]}
        with patch('core.print_reframe.fit_print_sheet', return_value=frame) as fitted, \
                patch('core.print_reframe.sample_overlay', return_value={'image': tiny_png}):
            status, preview = setup('reframe_preview', {'numbers': '1-2', 'sample_no': '1'})
            self.assertEqual(status, 200)
            self.assertEqual(preview['numbers'], [1, 2])
            self.assertTrue(preview['preview'].startswith('data:image/png;base64,'))
            self.assertEqual(fitted.call_count, 1)
            # 应用时使用预览缓存，不再重复扫描或读样张
            status, applied = setup('reframe_apply', {'numbers': '1-2'})
            self.assertEqual(status, 200, applied)
            self.assertEqual(fitted.call_count, 1)
            self.assertIn('2 张', applied['message'])
            with session._lock:
                frames = session.project['batch_print_frames']['b1']['1']
                self.assertEqual(frames['id1'], frame)
                self.assertEqual(frames['id2'], frame)
                self.assertEqual(frames['id3'], {'marker': 'original'})
                self.assertTrue(session.project['print_jobs'][0]['stale'])

            status, reset = setup('reframe_reset', {'numbers': '1'})
            self.assertEqual(status, 200, reset)
            with session._lock:
                frames = session.project['batch_print_frames']['b1']['1']
                self.assertNotIn('id1', frames)
                self.assertEqual(frames['id2'], frame)
                self.assertEqual(frames['id3'], {'marker': 'original'})

            with patch('server.review_print_ops.capture', return_value=load_pages(str(blank))) as captured:
                status, scan_preview = setup('reframe_preview', {
                    'numbers': '1', 'scan': True, 'scan_mode': 'flatbed',
                })
                self.assertEqual(status, 200, scan_preview)
                captured.assert_called_once()
                self.assertFalse(captured.call_args.args[2])
                self.assertEqual(captured.call_args.args[3], 'flatbed')


class AuditRegressionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data_dir = Path(self.tmp.name) / 'data'
        self.token = 'audit-token-456'
        self.app = create_app(data_dir=self.data_dir, token=self.token)

        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(('127.0.0.1', 0))
        self.sock.listen(32)
        port = self.sock.getsockname()[1]
        self.base_url = f'http://127.0.0.1:{port}'

        config = uvicorn.Config(self.app, host='127.0.0.1', port=port, log_level='error', access_log=False)
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, kwargs={'sockets': [self.sock]}, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_server)

        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                status, data = _http_json(self.base_url, '/api/health')
                if status == 200 and data.get('ok'):
                    break
            except OSError:
                time.sleep(0.05)
        else:
            self.fail('Local backend failed to start')

    def _stop_server(self):
        try:
            self.app.state.session.local_preferences.clear_models()
        except Exception:
            pass
        self.server.should_exit = True
        self.thread.join(timeout=5)
        self.sock.close()

    def _make_blank_pdf(self, name: str, pages: int = 1) -> Path:
        import fitz

        path = Path(self.tmp.name) / name
        with fitz.open() as doc:
            for i in range(pages):
                pg = doc.new_page(width=595, height=842)
                pg.insert_text((72, 72), f'{name} page {i + 1}')
            doc.save(path)
        return path

    def _wait_task(self, task_id: str, timeout: float = 5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            status, snap = _http_json(self.base_url, f'/api/tasks/{task_id}', token=self.token)
            self.assertEqual(status, 200)
            if snap['status'] in ('done', 'error', 'cancelled'):
                return snap
            time.sleep(0.03)
        self.fail(f'Task {task_id} did not finish within {timeout}s')

    def test_p0_cross_project_background_write_blocked(self):
        from unittest.mock import patch
        from core.project_store import new_project

        blank = self._make_blank_pdf('proj_a.pdf', 1)
        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)]})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q1', 'page': 1, 'label': '1', 'type': '填空', 'prompt': 'p',
                         'answer': 'ok', 'rubric': 'ok', 'write_box': [0.2, 0.2, 0.5, 0.26], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        _http_json(self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
                   body={'side': 'fronts', 'paths': [str(blank)]})
        _, committed = _http_json(self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
                                  body={'name': 'BatchA'})
        bid = committed['batch_id']

        started = threading.Event()
        release = threading.Event()

        def slow_grade(*_args, **_kwargs):
            started.set()
            release.wait(timeout=3)
            return {
                'results': [{'id': 'Q1', 'page': 1, 'verdict': 'correct', 'reviewed': False,
                             'mark_box': [0.2, 0.2, 0.3, 0.25], 'transcription': 'ok'}],
                'auto_review_summary': {'attempted': 0, 'resolved': 0, 'remaining': 0},
            }

        fake_conn = ({'provider': 'mock', 'url': 'https://mock.local/v1', 'model': 'm', 'key': 'k',
                      '_grading_mode': 'fast', 'timeout_seconds': 60, 'max_calls': 10, '_auto_max_calls': False,
                      'parallel_limit': 1, '_meter': {'calls': 0, 'tokens': 0}}, None, 'issues')
        with patch('server.workflow_ops._build_grade_connections', return_value=fake_conn), \
             patch('server.workflow_ops.grade_with_review', side_effect=slow_grade):
            status, task = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST', token=self.token,
                                      body={'mode': 'fast'})
            self.assertEqual(status, 200)
            self.assertTrue(started.wait(timeout=3))

            # Switching projects via API must be rejected with 409 while task is running
            switch_status, _ = _http_json(self.base_url, '/api/projects/new', method='POST', token=self.token)
            self.assertEqual(switch_status, 409)

            # Even if project memory is swapped forcibly, background task must NOT write into Project B
            sess = self.app.state.session
            project_b = new_project()
            with sess._lock:
                sess.project = project_b
                sess.project_generation += 1
            release.set()
            snap = self._wait_task(task['id'])
            self.assertEqual(snap['status'], 'cancelled')
            self.assertEqual(project_b.get('runs', []), [])

    def test_p0_consecutive_new_assignments_preserve_drafts(self):
        pdf1 = self._make_blank_pdf('draft1.pdf', 1)
        pdf2 = self._make_blank_pdf('draft2.pdf', 1)

        s, _ = _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                          body={'kind': 'blank', 'paths': [str(pdf1)]})
        self.assertEqual(s, 200)
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'QA', 'page': 1, 'label': '1', 'answer': 'alpha', 'rubric': 'r',
                         'write_box': [0.2, 0.2, 0.5, 0.26]})

        s, _ = _http_json(self.base_url, '/api/projects/new', method='POST', token=self.token)
        self.assertEqual(s, 200)
        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(pdf2)]})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'QB', 'page': 1, 'label': '1', 'answer': 'beta', 'rubric': 'r',
                         'write_box': [0.2, 0.2, 0.5, 0.26]})

        s, _ = _http_json(self.base_url, '/api/projects/new', method='POST', token=self.token)
        self.assertEqual(s, 200)

        _, recent = _http_json(self.base_url, '/api/projects/recent', token=self.token)
        paths = [item['path'] for item in recent['items']]
        self.assertEqual(len(set(paths)), 2)
        answers = {
            json.loads(Path(p).read_text(encoding='utf-8'))['questions'][0]['answer']
            for p in paths
        }
        self.assertEqual(answers, {'alpha', 'beta'})

    def test_p0_multisheet_excel_roster_preview_and_conflict_guard(self):
        from openpyxl import Workbook

        xlsx = Path(self.tmp.name) / 'multi_class.xlsx'
        wb = Workbook()
        ws1 = wb.active
        ws1.title = '三年级1班'
        ws1.append(['学号', '姓名'])
        ws1.append(['01', '甲同学'])
        ws2 = wb.create_sheet('三年级2班')
        ws2.append(['学号', '姓名'])
        ws2.append(['01', '乙同学'])
        ws2.append(['02', '丙同学'])
        wb.save(xlsx)

        _, created = _http_json(self.base_url, '/api/classes', method='POST', token=self.token,
                                body={'name': '三年级2班'})
        cid = created['id']
        _http_json(self.base_url, f'/api/classes/{cid}/students', method='PUT', token=self.token,
                   body={'students': [{'number': '01', 'name': '原学生'}]})

        # Multi-sheet import without sheet_name must be rejected
        s, _ = _http_json(self.base_url, f'/api/classes/{cid}/import-roster', method='POST', token=self.token,
                          body={'path': str(xlsx)})
        self.assertEqual(s, 400)

        # Preview returns both sheets and conflicts
        s, prev = _http_json(self.base_url, f'/api/classes/{cid}/preview-roster', method='POST', token=self.token,
                             body={'path': str(xlsx)})
        self.assertEqual(s, 200)
        self.assertEqual(len(prev['sheets']), 2)
        sheet2 = next(sh for sh in prev['sheets'] if sh['name'] == '三年级2班')
        self.assertEqual(sheet2['count'], 2)
        self.assertEqual(sheet2['source_columns'], ['B'])
        self.assertEqual(sheet2['duplicates_removed'], 0)
        self.assertEqual(len(sheet2['conflicts']), 1)
        self.assertEqual(sheet2['conflicts'][0]['previous_name'], '原学生')
        self.assertEqual(sheet2['conflicts'][0]['incoming_name'], '乙同学')

        # Conflict without allow_conflicts must be rejected
        s, _ = _http_json(self.base_url, f'/api/classes/{cid}/import-roster', method='POST', token=self.token,
                          body={'path': str(xlsx), 'sheet_name': '三年级2班'})
        self.assertEqual(s, 400)

        # Explicit allow_conflicts succeeds
        s, imp = _http_json(self.base_url, f'/api/classes/{cid}/import-roster', method='POST', token=self.token,
                            body={'path': str(xlsx), 'sheet_name': '三年级2班', 'allow_conflicts': True})
        self.assertEqual(s, 200)
        self.assertEqual(imp['sheet'], '三年级2班')
        self.assertEqual(imp['count'], 2)

    def test_roster_template_download_and_batch_class_import_workflow(self):
        from openpyxl import Workbook, load_workbook

        # 1. GET /api/classes/roster-template downloads valid xlsx with auth guard
        unauth_req = urlrequest.Request(self.base_url + '/api/classes/roster-template', method='GET')
        with self.assertRaises(urlerror.HTTPError) as ctx:
            urlrequest.urlopen(unauth_req, timeout=5)
        self.assertEqual(ctx.exception.code, 401)

        auth_req = urlrequest.Request(
            self.base_url + '/api/classes/roster-template',
            headers={'Authorization': f'Bearer {self.token}'},
            method='GET',
        )
        with urlrequest.urlopen(auth_req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            template_bytes = resp.read()
        wb_dl = load_workbook(io.BytesIO(template_bytes))
        try:
            self.assertIn('名单', wb_dl.sheetnames)
            self.assertIn('填写说明', wb_dl.sheetnames)
        finally:
            wb_dl.close()

        # 2. POST /api/classes/roster-template exports template to chosen path
        exported_target = Path(self.tmp.name) / '导出模板'
        s, exported = _http_json(
            self.base_url, '/api/classes/roster-template', method='POST', token=self.token,
            body={'path': str(exported_target)},
        )
        self.assertEqual(s, 200)
        template_file = Path(exported['path'])
        self.assertTrue(template_file.is_file())
        self.assertEqual(template_file.suffix, '.xlsx')

        # 3. Fill multiple class sheets based on exported template
        wb = load_workbook(template_file)
        try:
            base = wb['名单']
            for name, rows in (
                ('四年级1班', [('001', '示例甲'), ('002', '示例乙')]),
                ('四年级2班', [('001', '示例丙'), ('002', '示例丁'), ('003', '示例戊')]),
                ('四年级3班', [('010', '示例己')]),
            ):
                ws = wb.copy_worksheet(base)
                ws.title = name
                for r_idx, (num, stu) in enumerate(rows, 2):
                    ws.cell(r_idx, 1, num)
                    ws.cell(r_idx, 2, stu)
            wb.save(template_file)
        finally:
            wb.close()

        # 4. Preview multi-sheet workbook
        s, prev = _http_json(
            self.base_url, '/api/classes/batch-import/preview', method='POST', token=self.token,
            body={'path': str(template_file)},
        )
        self.assertEqual(s, 200)
        self.assertEqual(prev['summary']['ready_count'], 3)
        self.assertEqual(prev['summary']['create_count'], 3)
        self.assertEqual(prev['summary']['skipped_count'], 2)  # 名单(无数据), 填写说明
        self.assertEqual(prev['summary']['total_students'], 6)

        # 5. Commit batch import -> auto-creates classes and populates rosters
        s, committed = _http_json(
            self.base_url, '/api/classes/batch-import', method='POST', token=self.token,
            body={'path': str(template_file)},
        )
        self.assertEqual(s, 200)
        self.assertEqual(committed['created_count'], 3)
        self.assertEqual(committed['updated_count'], 0)
        self.assertEqual(committed['total_students'], 6)

        s, listed = _http_json(self.base_url, '/api/classes', token=self.token)
        self.assertEqual(s, 200)
        by_name = {c['name']: c for c in listed['items']}
        self.assertEqual(set(by_name.keys()), {'四年级1班', '四年级2班', '四年级3班'})
        self.assertEqual(
            [(st['number'], st['name']) for st in by_name['四年级1班']['students']],
            [('001', '示例甲'), ('002', '示例乙')],
        )
        self.assertEqual(len(by_name['四年级2班']['students']), 3)
        self.assertEqual(by_name['四年级3班']['students'][0]['number'], '010')

        # 6. Conflict guard & selective import on second workbook
        xlsx2 = Path(self.tmp.name) / 'batch_second.xlsx'
        wb2 = Workbook()
        c1 = wb2.active
        c1.title = '四年级1班'
        c1.append(['学号', '姓名'])
        c1.append(['001', '改名冲突'])
        c4 = wb2.create_sheet('四年级4班')
        c4.append(['学号', '姓名'])
        c4.append(['001', '示例庚'])
        wb2.save(xlsx2)
        wb2.close()

        # Without allow_conflicts, full commit is rejected and 四年级4班 is NOT created
        s, err = _http_json(
            self.base_url, '/api/classes/batch-import', method='POST', token=self.token,
            body={'path': str(xlsx2)},
        )
        self.assertEqual(s, 400)
        self.assertIn('学号冲突', err['detail'])
        s, listed_after_fail = _http_json(self.base_url, '/api/classes', token=self.token)
        self.assertNotIn('四年级4班', {c['name'] for c in listed_after_fail['items']})

        # Selective import of only 四年级4班 succeeds cleanly
        s, partial = _http_json(
            self.base_url, '/api/classes/batch-import', method='POST', token=self.token,
            body={'path': str(xlsx2), 'sheet_names': ['四年级4班']},
        )
        self.assertEqual(s, 200)
        self.assertEqual(partial['created_count'], 1)
        self.assertEqual(partial['updated_count'], 0)

        # Explicit allow_conflicts updates 四年级1班
        s, override = _http_json(
            self.base_url, '/api/classes/batch-import', method='POST', token=self.token,
            body={'path': str(xlsx2), 'sheet_names': ['四年级1班'], 'allow_conflicts': True},
        )
        self.assertEqual(s, 200)
        self.assertEqual(override['updated_count'], 1)

        # 7. Reject CSV on batch endpoint while preserving single-class CSV import
        csv_path = Path(self.tmp.name) / 'single.csv'
        csv_path.write_text('学号,姓名\n01,单班学生\n', encoding='utf-8-sig')
        s, _ = _http_json(
            self.base_url, '/api/classes/batch-import/preview', method='POST', token=self.token,
            body={'path': str(csv_path)},
        )
        self.assertEqual(s, 400)

        s, single_cls = _http_json(
            self.base_url, '/api/classes', method='POST', token=self.token,
            body={'name': '四年级5班'},
        )
        self.assertEqual(s, 200)
        s, single_imp = _http_json(
            self.base_url, f'/api/classes/{single_cls["id"]}/import-roster', method='POST', token=self.token,
            body={'path': str(csv_path)},
        )
        self.assertEqual(s, 200)
        self.assertEqual(single_imp['count'], 1)

    def test_p0_duplex_pdf_interleaves_and_single_face_rejects_duplex(self):
        import fitz

        blank = self._make_blank_pdf('dup_blank.pdf', 2)
        students = self._make_blank_pdf('dup_students.pdf', 4)

        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)]})
        for qid, pg in (('Q1', 1), ('Q2', 2)):
            _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                       body={'id': qid, 'page': pg, 'label': qid, 'type': '填空', 'answer': 'a', 'rubric': 'r',
                             'write_box': [0.2, 0.2, 0.5, 0.26], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        _http_json(self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
                   body={'side': 'duplex', 'paths': [str(students)]})
        _, committed = _http_json(self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
                                  body={'name': '双面测试批'})
        bid = committed['batch_id']

        sess = self.app.state.session
        for idx in (0, 1):
            pages = sess.project['submissions'][idx]['pages']
            sess.project['runs'].append({
                'submission': idx,
                'revision': sess.project['revision'],
                'coordinate_space': 'template',
                'review_pages': {'1': pages[0], '2': pages[1]},
                'results': [
                    {'id': 'Q1', 'page': 1, 'verdict': 'correct', 'reviewed': True, 'teacher_verdict': True,
                     'mark_box': [0.22, 0.21, 0.30, 0.26], 'answer_bbox': [0.22, 0.21, 0.30, 0.26]},
                    {'id': 'Q2', 'page': 2, 'verdict': 'incorrect', 'reviewed': True, 'teacher_verdict': True,
                     'mark_box': [0.22, 0.21, 0.30, 0.26], 'answer_bbox': [0.22, 0.21, 0.30, 0.26]},
                ],
            })

        # Single-face print must reject duplex mode
        s, _ = _http_json(self.base_url, '/api/print/face-pdf', method='POST', token=self.token,
                          body={'batch_id': bid, 'side': 1, 'action': 'print', 'mode': 'duplexlong'})
        self.assertEqual(s, 400)

        # Duplex export must interleave Front1, Back1, Front2, Back2 -> 4 pages
        out_dir = Path(self.tmp.name) / 'duplex_out'
        s, res = _http_json(self.base_url, '/api/print/duplex-pdf', method='POST', token=self.token,
                            body={'batch_id': bid, 'action': 'export', 'folder': str(out_dir), 'mode': 'duplexlong'})
        self.assertEqual(s, 200)
        pdf_path = Path(res['path'])
        self.assertTrue(pdf_path.is_file())
        with fitz.open(pdf_path) as doc:
            self.assertEqual(len(doc), 4)
            prefs = doc.xref_get_key(doc.pdf_catalog(), 'ViewerPreferences')
            self.assertIn('DuplexFlipLongEdge', prefs[1])
            self.assertIn('/PrintScaling/None', prefs[1].replace(' ', ''))

    def test_p1_manual_box_bulk_confirm_offset_and_verdict(self):
        blank = self._make_blank_pdf('p1_blank.pdf', 1)
        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)]})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q1', 'page': 1, 'label': '1', 'type': '选择', 'answer': 'A', 'rubric': '选A',
                         'write_box': [0.1, 0.1, 0.2, 0.15], 'confirm': True})

        # Inject stale auto-layout fields then move write_box manually
        sess = self.app.state.session
        q = sess.project['questions'][0]
        q.update(
            read_region=[0.1, 0.1, 0.2, 0.15],
            choice_slot_box=[0.11, 0.11, 0.19, 0.14],
            slot_box=[0.11, 0.11, 0.19, 0.14],
            ink_row_y=0.125,
            auto_layout_note='old',
        )
        rev_before_geom = sess.project['revision']
        s, upd = _http_json(self.base_url, '/api/questions/Q1', method='PUT', token=self.token,
                            body={'write_box': [0.6, 0.6, 0.8, 0.7]})
        self.assertEqual(s, 200)
        q_after = sess.project['questions'][0]
        self.assertEqual(q_after['layout_source'], 'manual')
        self.assertAlmostEqual(q_after['anchor'][0], 0.7)
        self.assertAlmostEqual(q_after['anchor'][1], 0.65)
        for stale_key in ('read_region', 'choice_slot_box', 'slot_box', 'ink_row_y', 'auto_layout_note'):
            self.assertNotIn(stale_key, q_after)
        self.assertEqual(sess.project['revision'], rev_before_geom)

        # Repeated bulk confirm must NOT bump revision
        rev_before_bulk = sess.project['revision']
        s, bulk = _http_json(self.base_url, '/api/questions/bulk-confirm', method='POST', token=self.token, body={})
        self.assertEqual(s, 200)
        self.assertEqual(bulk['confirmed'], 1)
        self.assertEqual(sess.project['revision'], rev_before_bulk)

        # Ambiguous revision_state cleared when teacher confirms verdict + position
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        _http_json(self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
                   body={'side': 'fronts', 'paths': [str(blank)]})
        _, committed = _http_json(self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
                                  body={'name': 'P1Batch'})
        bid = committed['batch_id']
        page0 = sess.project['submissions'][0]['pages'][0]
        sess.project['runs'].append({
            'submission': 0,
            'revision': sess.project['revision'],
            'coordinate_space': 'template',
            'review_pages': {'1': page0},
            'results': [{
                'id': 'Q1', 'page': 1, 'verdict': 'needs_review', 'reviewed': False,
                'revision_state': 'ambiguous', 'position_pending': True, 'geometry_review': True,
                'mark_box': [0.62, 0.62, 0.72, 0.68], 'answer_bbox': [0.62, 0.62, 0.72, 0.68],
            }],
        })
        s, rupd = _http_json(self.base_url, '/api/review/runs/0/items/Q1', method='PUT', token=self.token,
                             body={'verdict': 'correct', 'confirm_position': True, 'reviewed': True})
        self.assertEqual(s, 200)
        item = rupd['run']['items'][0]
        self.assertTrue(item['reviewed'])
        self.assertFalse(item['position_pending'])
        self.assertFalse(item['geometry_review'])
        self.assertFalse(item['issue'])
        self.assertFalse(item['output_issue'])
        self.assertTrue(sess.project['runs'][0]['results'][0].get('teacher_verdict'))

        # Offset must NOT double-count global offset
        sess.project.setdefault('settings', {})['printer_offset'] = [2.0, 0.0]
        s, off1 = _http_json(self.base_url, '/api/review/batch-offset', method='POST', token=self.token,
                             body={'batch_id': bid, 'side': 1, 'dx': 0.5, 'dy': 0.0})
        self.assertEqual(s, 200)
        self.assertEqual(off1['offset'], [2.5, 0.0])
        s, off2 = _http_json(self.base_url, '/api/review/batch-offset', method='POST', token=self.token,
                             body={'batch_id': bid, 'side': 1, 'dx': 0.5, 'dy': 0.0})
        self.assertEqual(s, 200)
        self.assertEqual(off2['offset'], [3.0, 0.0])

    def test_p1_token_budget_and_regrade_auto_approved(self):
        from core.regrade import hand_checked, merge_results
        from core.spending import SpendingStop, network_attempts
        from server.workflow_ops import _build_base_config

        sess = self.app.state.session
        sess.model_profile['fields']['token_limit'] = '10'
        cfg_low = _build_base_config(sess)
        self.assertEqual(cfg_low['token_stop'], 10)
        lock = threading.Lock()
        with self.assertRaises(SpendingStop):
            network_attempts(cfg_low, 'p', [], lambda *a: ('ok', {'usage': {'total_tokens': 0}}),
                             {'calls': 0, 'tokens': 11}, lock)

        sess.model_profile['fields']['token_limit'] = '5000000'
        cfg_high = _build_base_config(sess)
        self.assertEqual(cfg_high['token_stop'], 5_000_000)
        out, _ = network_attempts(cfg_high, 'p', [], lambda *a: ('ok', {'usage': {'total_tokens': 1}}),
                                  {'calls': 0, 'tokens': 100_001}, lock)
        self.assertEqual(out, 'ok')

        # Auto-approved rows must NOT block full regrade while teacher_verdict rows stay preserved
        old_run = {
            'coordinate_space': 'template',
            'results': [
                {'id': 'Q1', 'page': 1, 'verdict': 'correct', 'reviewed': True, 'auto_approved': True,
                 'mark_box': [0.2, 0.2, 0.3, 0.25]},
                {'id': 'Q2', 'page': 1, 'verdict': 'correct', 'reviewed': True, 'teacher_verdict': True,
                 'mark_box': [0.2, 0.4, 0.3, 0.45]},
            ],
            'auto_review_summary': {'attempted': 0, 'resolved': 0, 'remaining': 0},
        }
        self.assertFalse(hand_checked(old_run['results'][0]))
        self.assertTrue(hand_checked(old_run['results'][1]))
        fresh_run = {
            'coordinate_space': 'template',
            'results': [
                {'id': 'Q1', 'page': 1, 'verdict': 'incorrect', 'reviewed': False,
                 'mark_box': [0.2, 0.2, 0.3, 0.25]},
                {'id': 'Q2', 'page': 1, 'verdict': 'incorrect', 'reviewed': False,
                 'mark_box': [0.2, 0.4, 0.3, 0.45]},
            ],
            'auto_review_summary': {'attempted': 0, 'resolved': 0, 'remaining': 0},
        }
        qs = [
            {'id': 'Q1', 'page': 1, 'write_box': [0.2, 0.2, 0.4, 0.26]},
            {'id': 'Q2', 'page': 1, 'write_box': [0.2, 0.4, 0.4, 0.46]},
        ]
        merged = merge_results(old_run, fresh_run, None, qs, [210, 297], preserve_teacher=True)
        by_id = {r['id']: r for r in merged['results']}
        self.assertEqual(by_id['Q1']['verdict'], 'incorrect')
        self.assertEqual(by_id['Q2']['verdict'], 'correct')

    def test_p2_review_sidecar_double_save_conflict_icon_and_version(self):
        from PIL import Image
        from core.project_store import write_review_edits
        from core.version import APP_VERSION

        blank = self._make_blank_pdf('p2_blank.pdf', 1)
        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)]})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q1', 'page': 1, 'label': '1', 'answer': 'ok', 'rubric': 'r',
                         'write_box': [0.2, 0.2, 0.5, 0.26], 'confirm': True})
        sess = self.app.state.session
        sess.project['runs'].append({
            'submission': 0, 'revision': sess.project['revision'], 'time': '2026-12-19 10:00:00',
            'model': 'm', 'coordinate_space': 'template',
            'results': [{'id': 'Q1', 'page': 1, 'verdict': 'correct', 'reviewed': True,
                         'mark_box': [0.2, 0.2, 0.3, 0.25]}],
        })

        target = Path(self.tmp.name) / 'sidecar_test.gradedesk.json'
        s, _ = _http_json(self.base_url, '/api/projects/save', method='POST', token=self.token,
                          body={'path': str(target)})
        self.assertEqual(s, 200)

        write_review_edits(
            target, sess.project, sess.project['runs'][0],
            [{'id': 'Q1', 'page': 1, 'verdict': 'incorrect', 'reviewed': True, 'teacher_verdict': True,
              'mark_box': [0.2, 0.2, 0.3, 0.25]}],
        )
        sidecar = target.with_name(target.name + '.review.json')
        self.assertTrue(sidecar.exists())

        # Open project with .review.json sidecar, then save twice cleanly
        s, opened = _http_json(self.base_url, '/api/projects/open', method='POST', token=self.token,
                               body={'path': str(target)})
        self.assertEqual(s, 200)
        self.assertTrue(opened['project']['dirty'])
        s1, _ = _http_json(self.base_url, '/api/projects/save', method='POST', token=self.token, body={})
        self.assertEqual(s1, 200)
        self.assertFalse(sidecar.exists())
        s2, _ = _http_json(self.base_url, '/api/projects/save', method='POST', token=self.token, body={})
        self.assertEqual(s2, 200)

        # External modification must trigger 409 conflict protection
        raw = json.loads(target.read_text(encoding='utf-8'))
        raw['external_marker'] = 'keep-me'
        target.write_text(json.dumps(raw, ensure_ascii=False), encoding='utf-8')
        sc, _ = _http_json(self.base_url, '/api/projects/save', method='POST', token=self.token, body={})
        self.assertEqual(sc, 409)
        self.assertEqual(json.loads(target.read_text(encoding='utf-8')).get('external_marker'), 'keep-me')

        # Windows icon.ico and unified version metadata
        repo = Path(__file__).resolve().parent.parent
        ico = repo / 'desktop' / 'src-tauri' / 'icons' / 'icon.ico'
        self.assertTrue(ico.is_file())
        with Image.open(ico) as im:
            self.assertGreaterEqual(len(im.info.get('sizes', ())), 4)
        tauri_conf = json.loads((repo / 'desktop' / 'src-tauri' / 'tauri.conf.json').read_text(encoding='utf-8'))
        self.assertIn('icons/icon.ico', tauri_conf['bundle']['icon'])
        self.assertEqual(tauri_conf['version'], APP_VERSION)
        _, info = _http_json(self.base_url, '/api/system/info', token=self.token)
        self.assertEqual(info['version'], APP_VERSION)

    def test_p0_import_pdf_blocks_switch_and_cannot_overwrite_other_project(self):
        from unittest.mock import patch
        from core.engine import load_pages as real_load_pages
        from core.project_store import new_project

        pdf_a = self._make_blank_pdf('import_a.pdf', 1)
        pdf_b = self._make_blank_pdf('import_b.pdf', 1)

        # Save Project B first so we can attempt opening it mid-import
        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(pdf_b)]})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'QB1', 'page': 1, 'label': '1', 'answer': 'keep_b', 'rubric': 'r',
                         'write_box': [0.2, 0.2, 0.5, 0.26], 'confirm': True})
        path_b = Path(self.tmp.name) / 'proj_b.gradedesk.json'
        _http_json(self.base_url, '/api/projects/save', method='POST', token=self.token,
                   body={'path': str(path_b)})

        # Start Project A
        _http_json(self.base_url, '/api/projects/new', method='POST', token=self.token)

        entered = threading.Event()
        release = threading.Event()

        def slow_load(path):
            entered.set()
            release.wait(timeout=3)
            return real_load_pages(path)

        result_holder = {}

        def do_import():
            result_holder['resp'] = _http_json(
                self.base_url, '/api/setup/import', method='POST', token=self.token,
                body={'kind': 'blank', 'paths': [str(pdf_a)]},
            )

        with patch('server.workflow_ops.load_pages', side_effect=slow_load):
            t = threading.Thread(target=do_import)
            t.start()
            self.assertTrue(entered.wait(timeout=3))

            # Opening Project B during import MUST return 409
            sw_status, _ = _http_json(self.base_url, '/api/projects/open', method='POST', token=self.token,
                                      body={'path': str(path_b)})
            self.assertEqual(sw_status, 409)

            # Even if memory swaps forcibly, import must fail with 409 and leave Project B intact
            sess = self.app.state.session
            forced_b = new_project()
            forced_b['questions'] = [{'id': 'KEEP', 'page': 1, 'answer': 'stay'}]
            with sess._lock:
                sess.project = forced_b
                sess.project_generation += 1
            release.set()
            t.join(timeout=3)

        self.assertEqual(result_holder['resp'][0], 409)
        self.assertEqual(forced_b['questions'], [{'id': 'KEEP', 'page': 1, 'answer': 'stay'}])
        self.assertEqual(forced_b.get('blank', []), [])

    def test_p0_external_review_sidecar_preserved_on_offset_save(self):
        from core.project_store import write_review_edits

        blank = self._make_blank_pdf('sidecar_race.pdf', 1)
        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)]})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q1', 'page': 1, 'label': '1', 'answer': 'ok', 'rubric': 'r',
                         'write_box': [0.2, 0.2, 0.5, 0.26], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        _http_json(self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
                   body={'side': 'fronts', 'paths': [str(blank)]})
        _, committed = _http_json(self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
                                  body={'name': 'SidecarBatch'})
        bid = committed['batch_id']
        sess = self.app.state.session
        sess.project['layout_engine_version'] = 86
        page0 = sess.project['submissions'][0]['pages'][0]
        sess.project['runs'].append({
            'submission': 0, 'revision': sess.project['revision'], 'time': '2026-12-19 10:30:00',
            'model': 'm', 'coordinate_space': 'template', 'review_pages': {'1': page0},
            'results': [{'id': 'Q1', 'page': 1, 'verdict': 'correct', 'reviewed': True,
                         'mark_box': [0.2, 0.2, 0.3, 0.25]}],
        })
        proj_path = Path(self.tmp.name) / 'race_test.gradedesk.json'
        _http_json(self.base_url, '/api/projects/save', method='POST', token=self.token,
                   body={'path': str(proj_path)})
        _http_json(self.base_url, '/api/projects/open', method='POST', token=self.token,
                   body={'path': str(proj_path)})

        # Simulate another window writing a teacher edit into .review.json
        write_review_edits(
            proj_path, sess.project, sess.project['runs'][0],
            [{'id': 'Q1', 'page': 1, 'verdict': 'incorrect', 'reviewed': True, 'teacher_verdict': True,
              'mark_box': [0.2, 0.2, 0.3, 0.25]}],
        )
        sidecar = proj_path.with_name(proj_path.name + '.review.json')
        self.assertTrue(sidecar.exists())

        # Current window adjusting print offset MUST get 409 and MUST NOT delete .review.json
        s, _ = _http_json(self.base_url, '/api/review/batch-offset', method='POST', token=self.token,
                          body={'batch_id': bid, 'side': 1, 'dx': 0.5, 'dy': 0.0})
        self.assertEqual(s, 409)
        self.assertTrue(sidecar.exists())
        self.assertFalse(sess.dirty)

        # Reopening merges the preserved edit from Window 2
        s, _ = _http_json(self.base_url, '/api/projects/open', method='POST', token=self.token,
                          body={'path': str(proj_path)})
        self.assertEqual(s, 200)
        self.assertEqual(sess.project['runs'][0]['results'][0]['verdict'], 'incorrect')

    def test_p1_manual_mark_box_preserved_in_exported_pdf(self):
        import fitz

        blank = self._make_blank_pdf('manual_mark.pdf', 1)
        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)]})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q1', 'page': 1, 'label': '1', 'type': '填空', 'answer': 'ok', 'rubric': 'r',
                         'write_box': [0.18, 0.20, 0.30, 0.26], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        _http_json(self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
                   body={'side': 'fronts', 'paths': [str(blank)]})
        _, committed = _http_json(self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
                                  body={'name': 'MarkBatch'})
        bid = committed['batch_id']
        sess = self.app.state.session
        sess.project['layout_engine_version'] = 86
        page0 = sess.project['submissions'][0]['pages'][0]
        sess.project['runs'].append({
            'submission': 0, 'revision': sess.project['revision'], 'coordinate_space': 'template',
            'review_pages': {'1': page0},
            'results': [{'id': 'Q1', 'page': 1, 'verdict': 'correct', 'reviewed': True,
                         'mark_box': [0.22, 0.21, 0.28, 0.25]}],
        })

        # Teacher manually moves the checkmark to ~65% page width
        s, _ = _http_json(self.base_url, '/api/review/runs/0/items/Q1', method='PUT', token=self.token,
                          body={'verdict': 'correct', 'mark_box': [0.63, 0.20, 0.67, 0.26], 'reviewed': True})
        self.assertEqual(s, 200)

        out_dir = Path(self.tmp.name) / 'mark_out'
        s, res = _http_json(self.base_url, '/api/print/face-pdf', method='POST', token=self.token,
                            body={'batch_id': bid, 'side': 1, 'action': 'export', 'folder': str(out_dir)})
        self.assertEqual(s, 200)
        with fitz.open(res['path']) as doc:
            page = doc[0]
            drawings = page.get_drawings()
            self.assertTrue(drawings)
            xs = [d['rect'].x0 for d in drawings] + [d['rect'].x1 for d in drawings]
            center_ratio = ((min(xs) + max(xs)) / 2) / page.rect.width
            self.assertGreater(center_ratio, 0.55)
            self.assertLess(center_ratio, 0.75)

    def test_p1_write_box_change_blocks_print_and_regrades_only_affected_question(self):
        from unittest.mock import patch

        blank = self._make_blank_pdf('regrade_region.pdf', 1)
        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)]})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q1', 'page': 1, 'label': '1', 'type': '填空', 'answer': 'apple', 'rubric': 'r',
                         'write_box': [0.10, 0.10, 0.30, 0.16], 'confirm': True})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q2', 'page': 1, 'label': '2', 'type': '填空', 'answer': 'banana', 'rubric': 'r',
                         'write_box': [0.10, 0.40, 0.30, 0.46], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        _http_json(self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
                   body={'side': 'fronts', 'paths': [str(blank)]})
        _, committed = _http_json(self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
                                  body={'name': 'RegionBatch'})
        bid = committed['batch_id']
        sess = self.app.state.session
        sess.project['layout_engine_version'] = 86
        page0 = sess.project['submissions'][0]['pages'][0]
        sess.project['runs'].append({
            'submission': 0, 'revision': sess.project['revision'], 'coordinate_space': 'template',
            'pipeline_version': 121,
            'review_pages': {'1': page0},
            'registrations': {'1': {'alignment_checked': True}},
            'results': [
                {'id': 'Q1', 'page': 1, 'verdict': 'correct', 'reviewed': True, 'auto_approved': True,
                 'transcription': 'apple', 'mark_box': [0.22, 0.11, 0.28, 0.15]},
                {'id': 'Q2', 'page': 1, 'verdict': 'correct', 'reviewed': True, 'teacher_verdict': True,
                 'transcription': 'banana', 'mark_box': [0.22, 0.41, 0.28, 0.45]},
            ],
            'auto_review_summary': {'attempted': 0, 'resolved': 0, 'remaining': 0},
        })
        rev_before = sess.project['revision']

        # Move Q1's write_box to a completely different area and confirm
        s, _ = _http_json(self.base_url, '/api/questions/Q1', method='PUT', token=self.token,
                          body={'write_box': [0.55, 0.70, 0.85, 0.78], 'confirm': True})
        self.assertEqual(s, 200)
        self.assertEqual(sess.project['revision'], rev_before)

        # Even after re-approving layout, face 1 MUST stay blocked until Q1 is regraded
        s, _ = _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        self.assertEqual(s, 200)
        _, pstate = _http_json(self.base_url, f'/api/print/state?batch_id={bid}', token=self.token)
        self.assertFalse(pstate['faces'][0]['ready'])

        seen_only_ids = []

        def fake_grade(*_args, **kwargs):
            seen_only_ids.append(kwargs.get('only_ids'))
            return {
                'coordinate_space': 'template',
                'results': [{'id': 'Q1', 'page': 1, 'verdict': 'incorrect', 'reviewed': False,
                             'transcription': 'orange', 'mark_box': [0.55, 0.70, 0.85, 0.78]}],
                'auto_review_summary': {'attempted': 0, 'resolved': 0, 'remaining': 0},
            }

        fake_conn = ({'provider': 'mock', 'url': 'https://mock.local/v1', 'model': 'm', 'key': 'k',
                      '_grading_mode': 'fast', 'timeout_seconds': 60, 'max_calls': 10, '_auto_max_calls': False,
                      'parallel_limit': 1, '_meter': {'calls': 0, 'tokens': 0}}, None, 'issues')
        with patch('server.workflow_ops._build_grade_connections', return_value=fake_conn), \
             patch('server.workflow_ops.grade_with_review', side_effect=fake_grade):
            s, task = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST', token=self.token,
                                 body={'mode': 'fast'})
            self.assertEqual(s, 200)
            snap = self._wait_task(task['id'])
            self.assertEqual(snap['status'], 'done')
            self.assertEqual(snap['result']['completed'], 1)

        self.assertEqual(seen_only_ids, [{'Q1'}])
        latest = {r['id']: r for r in sess.project['runs'][-1]['results']}
        self.assertEqual(latest['Q1']['verdict'], 'incorrect')
        self.assertFalse(latest['Q1'].get('region_stale'))
        self.assertEqual(latest['Q2']['verdict'], 'correct')
        self.assertTrue(latest['Q2'].get('teacher_verdict'))
        _, pstate_after = _http_json(self.base_url, f'/api/print/state?batch_id={bid}', token=self.token)
        self.assertTrue(pstate_after['faces'][0]['ready'])

    def test_p2_duplex_print_confirmation_marks_step5_done(self):
        for mode in ('duplexlong', 'duplexshort'):
            with self.subTest(mode=mode):
                _http_json(self.base_url, '/api/projects/new', method='POST', token=self.token)
                blank = self._make_blank_pdf(f'step5_{mode}_b.pdf', 2)
                students = self._make_blank_pdf(f'step5_{mode}_s.pdf', 2)
                _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                           body={'kind': 'blank', 'paths': [str(blank)]})
                for qid, pg in (('Q1', 1), ('Q2', 2)):
                    _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                               body={'id': qid, 'page': pg, 'label': qid, 'type': '填空', 'answer': 'a', 'rubric': 'r',
                                     'write_box': [0.2, 0.2, 0.5, 0.26], 'confirm': True})
                _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
                _http_json(self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
                           body={'side': 'duplex', 'paths': [str(students)]})
                _, committed = _http_json(self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
                                          body={'name': f'Batch-{mode}'})
                bid = committed['batch_id']
                sess = self.app.state.session
                pages = sess.project['submissions'][0]['pages']
                sess.project['runs'].append({
                    'submission': 0, 'revision': sess.project['revision'], 'coordinate_space': 'template',
                    'review_pages': {'1': pages[0], '2': pages[1]},
                    'results': [
                        {'id': 'Q1', 'page': 1, 'verdict': 'correct', 'reviewed': True, 'teacher_verdict': True,
                         'mark_box': [0.22, 0.21, 0.30, 0.26]},
                        {'id': 'Q2', 'page': 2, 'verdict': 'correct', 'reviewed': True, 'teacher_verdict': True,
                         'mark_box': [0.22, 0.21, 0.30, 0.26]},
                    ],
                })
                out_dir = Path(self.tmp.name) / f'dup_{mode}'
                s, res = _http_json(self.base_url, '/api/print/duplex-pdf', method='POST', token=self.token,
                                    body={'batch_id': bid, 'action': 'export', 'folder': str(out_dir), 'mode': mode})
                self.assertEqual(s, 200)
                s, conf = _http_json(self.base_url, f"/api/print/jobs/{res['job']['id']}/confirm",
                                     method='POST', token=self.token)
                self.assertEqual(s, 200)
                self.assertEqual(conf['state']['steps']['states'][4], '已完成')

    def test_p1_mid_regrade_region_version_drift_discards_stale_result(self):
        from unittest.mock import patch

        blank = self._make_blank_pdf('drift_region.pdf', 1)
        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)]})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q1', 'page': 1, 'label': '1', 'type': '填空', 'answer': 'apple', 'rubric': 'r',
                         'write_box': [0.10, 0.10, 0.30, 0.16], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        _http_json(self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
                   body={'side': 'fronts', 'paths': [str(blank)]})
        _, committed = _http_json(self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
                                  body={'name': 'DriftBatch'})
        bid = committed['batch_id']
        sess = self.app.state.session
        sess.project['layout_engine_version'] = 86
        page0 = sess.project['submissions'][0]['pages'][0]
        sess.project['runs'].append({
            'submission': 0, 'revision': sess.project['revision'], 'coordinate_space': 'template',
            'pipeline_version': 121, 'review_pages': {'1': page0},
            'registrations': {'1': {'alignment_checked': True}},
            'results': [{'id': 'Q1', 'page': 1, 'verdict': 'correct', 'reviewed': True, 'auto_approved': True,
                         'transcription': 'apple', 'mark_box': [0.22, 0.11, 0.28, 0.15]}],
            'auto_review_summary': {'attempted': 0, 'resolved': 0, 'remaining': 0},
        })

        # Move #1 -> region_version = 1
        _http_json(self.base_url, '/api/questions/Q1', method='PUT', token=self.token,
                   body={'write_box': [0.40, 0.30, 0.60, 0.38], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        self.assertEqual(sess.project['questions'][0]['region_version'], 1)

        started = threading.Event()
        release = threading.Event()

        def slow_grade(*_args, **_kwargs):
            started.set()
            release.wait(timeout=3)
            return {
                'coordinate_space': 'template',
                'results': [{'id': 'Q1', 'page': 1, 'verdict': 'incorrect', 'reviewed': False,
                             'transcription': 'v1', 'mark_box': [0.42, 0.32, 0.50, 0.36]}],
                'auto_review_summary': {'attempted': 0, 'resolved': 0, 'remaining': 0},
            }

        fake_conn = ({'provider': 'mock', 'url': 'https://mock.local/v1', 'model': 'm', 'key': 'k',
                      '_grading_mode': 'fast', 'timeout_seconds': 60, 'max_calls': 10, '_auto_max_calls': False,
                      'parallel_limit': 1, '_meter': {'calls': 0, 'tokens': 0}}, None, 'issues')
        with patch('server.workflow_ops._build_grade_connections', return_value=fake_conn), \
             patch('server.workflow_ops.grade_with_review', side_effect=slow_grade):
            s, task = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST', token=self.token,
                                 body={'mode': 'fast'})
            self.assertEqual(s, 200)
            self.assertTrue(started.wait(timeout=3))

            # Move #2 mid-flight -> region_version = 2
            s2, _ = _http_json(self.base_url, '/api/questions/Q1', method='PUT', token=self.token,
                               body={'write_box': [0.60, 0.65, 0.85, 0.74], 'confirm': True})
            self.assertEqual(s2, 200)
            self.assertEqual(sess.project['questions'][0]['region_version'], 2)
            release.set()
            snap = self._wait_task(task['id'])

        self.assertEqual(snap['result']['completed'], 0)
        self.assertEqual(snap['result']['failed'], 1)
        self.assertTrue(sess.project['runs'][0]['results'][0].get('region_stale'))
        _, pstate = _http_json(self.base_url, f'/api/print/state?batch_id={bid}', token=self.token)
        self.assertFalse(pstate['faces'][0]['ready'])

        # Re-approving layout and regrading v2 succeeds and clears region_stale
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        with patch('server.workflow_ops._build_grade_connections', return_value=fake_conn), \
             patch('server.workflow_ops.grade_with_review', return_value={
                 'coordinate_space': 'template',
                 'results': [{'id': 'Q1', 'page': 1, 'verdict': 'correct', 'reviewed': False,
                              'transcription': 'v2', 'mark_box': [0.62, 0.66, 0.72, 0.72]}],
                 'auto_review_summary': {'attempted': 0, 'resolved': 0, 'remaining': 0},
             }):
            s, task2 = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST', token=self.token,
                                  body={'mode': 'fast'})
            self.assertEqual(s, 200)
            snap2 = self._wait_task(task2['id'])
            self.assertEqual(snap2['result']['completed'], 1)
        self.assertEqual(sess.project['runs'][0]['results'][0]['transcription'], 'v2')
        self.assertEqual(sess.project['runs'][0]['results'][0]['region_version'], 2)
        self.assertFalse(sess.project['runs'][0]['results'][0].get('region_stale'))

    def test_p1_locked_choice_conflict_released_on_region_regrade(self):
        from unittest.mock import patch
        from core.dual_review import locked_choice_conflicts

        blank = self._make_blank_pdf('choice_conflict.pdf', 1)
        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)]})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q1', 'page': 1, 'label': '1', 'type': '选择',
                         'prompt': '( ) 1. A. cat  B. dog', 'answer': 'A', 'rubric': '选 A 得满分',
                         'write_box': [0.10, 0.10, 0.30, 0.16], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        _http_json(self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
                   body={'side': 'fronts', 'paths': [str(blank)]})
        _, committed = _http_json(self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
                                  body={'name': 'ChoiceBatch'})
        bid = committed['batch_id']
        sess = self.app.state.session
        sess.project['layout_engine_version'] = 86
        page0 = sess.project['submissions'][0]['pages'][0]
        old_run = {
            'submission': 0, 'revision': sess.project['revision'], 'coordinate_space': 'template',
            'pipeline_version': 121, 'review_pages': {'1': page0},
            'registrations': {'1': {'alignment_checked': True}},
            'results': [{'id': 'Q1', 'page': 1, 'verdict': 'correct', 'reviewed': False,
                         'revision_state': 'ambiguous', 'transcription': 'A',
                         'mark_box': [0.22, 0.11, 0.28, 0.15]}],
            'dual_review': {'items': {'Q1': {
                'first': {'revision_state': 'in_place', 'transcription': 'A'},
                'second': {'revision_state': 'in_place', 'transcription': 'A'},
            }}},
            'auto_review_summary': {'attempted': 0, 'resolved': 0, 'remaining': 1},
        }
        sess.project['runs'].append(old_run)
        self.assertIn('Q1', locked_choice_conflicts(old_run, sess.project['questions']))

        _http_json(self.base_url, '/api/questions/Q1', method='PUT', token=self.token,
                   body={'write_box': [0.55, 0.65, 0.78, 0.74], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)

        fake_conn = ({'provider': 'mock', 'url': 'https://mock.local/v1', 'model': 'm', 'key': 'k',
                      '_grading_mode': 'fast', 'timeout_seconds': 60, 'max_calls': 10, '_auto_max_calls': False,
                      'parallel_limit': 1, '_meter': {'calls': 0, 'tokens': 0}}, None, 'issues')
        with patch('server.workflow_ops._build_grade_connections', return_value=fake_conn), \
             patch('server.workflow_ops.grade_with_review', return_value={
                 'coordinate_space': 'template',
                 'results': [{'id': 'Q1', 'page': 1, 'verdict': 'incorrect', 'reviewed': False,
                              'transcription': 'B', 'mark_box': [0.58, 0.67, 0.68, 0.72]}],
                 'dual_review': {'items': {}},
                 'auto_review_summary': {'attempted': 0, 'resolved': 0, 'remaining': 0},
             }):
            s, task = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST', token=self.token,
                                 body={'mode': 'fast'})
            self.assertEqual(s, 200)
            snap = self._wait_task(task['id'])
            self.assertEqual(snap['result']['completed'], 1)

        final_row = sess.project['runs'][0]['results'][0]
        self.assertEqual(final_row['transcription'], 'B')
        self.assertEqual(final_row['verdict'], 'incorrect')
        self.assertFalse(final_row.get('region_stale'))
        _, pstate = _http_json(self.base_url, f'/api/print/state?batch_id={bid}', token=self.token)
        self.assertTrue(pstate['faces'][0]['ready'])

    def test_p2_save_conflict_explicit_reload_recovers_cleanly(self):
        from core.project_store import write_review_edits

        blank = self._make_blank_pdf('conflict_reload.pdf', 1)
        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)]})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q1', 'page': 1, 'label': '1', 'answer': 'ok', 'rubric': 'r',
                         'write_box': [0.2, 0.2, 0.5, 0.26], 'confirm': True})
        sess = self.app.state.session
        sess.project['runs'].append({
            'submission': 0, 'revision': sess.project['revision'], 'time': '2026-12-19 10:40:00',
            'model': 'm', 'coordinate_space': 'template',
            'results': [{'id': 'Q1', 'page': 1, 'verdict': 'correct', 'reviewed': True,
                         'mark_box': [0.2, 0.2, 0.3, 0.25]}],
        })
        proj_path = Path(self.tmp.name) / 'conflict_reload.gradedesk.json'
        _http_json(self.base_url, '/api/projects/save', method='POST', token=self.token,
                   body={'path': str(proj_path)})
        _http_json(self.base_url, '/api/projects/open', method='POST', token=self.token,
                   body={'path': str(proj_path)})

        write_review_edits(
            proj_path, sess.project, sess.project['runs'][0],
            [{'id': 'Q1', 'page': 1, 'verdict': 'incorrect', 'reviewed': True, 'teacher_verdict': True,
              'mark_box': [0.2, 0.2, 0.3, 0.25]}],
        )
        # Manual save -> 409; default open/new -> 409 (no silent discard)
        self.assertEqual(_http_json(self.base_url, '/api/projects/save', method='POST', token=self.token, body={})[0], 409)
        self.assertEqual(_http_json(self.base_url, '/api/projects/open', method='POST', token=self.token,
                                    body={'path': str(proj_path)})[0], 409)
        self.assertEqual(_http_json(self.base_url, '/api/projects/new', method='POST', token=self.token, body={})[0], 409)

        # Explicit discard_unsaved reload -> 200 and merges Window 2 edit
        s, _ = _http_json(self.base_url, '/api/projects/open', method='POST', token=self.token,
                          body={'path': str(proj_path), 'discard_unsaved': True})
        self.assertEqual(s, 200)
        self.assertEqual(sess.project['runs'][0]['results'][0]['verdict'], 'incorrect')

    def test_p2_regrade_after_region_change_invalidates_old_print_confirmation(self):
        from unittest.mock import patch

        blank = self._make_blank_pdf('inv_print.pdf', 1)
        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)]})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q1', 'page': 1, 'label': '1', 'type': '填空', 'answer': 'apple', 'rubric': 'r',
                         'write_box': [0.10, 0.10, 0.30, 0.16], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        _http_json(self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
                   body={'side': 'fronts', 'paths': [str(blank)]})
        _, committed = _http_json(self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
                                  body={'name': 'InvPrintBatch'})
        bid = committed['batch_id']
        sess = self.app.state.session
        sess.project['layout_engine_version'] = 86
        page0 = sess.project['submissions'][0]['pages'][0]
        sess.project['runs'].append({
            'submission': 0, 'revision': sess.project['revision'], 'coordinate_space': 'template',
            'pipeline_version': 121, 'review_pages': {'1': page0},
            'registrations': {'1': {'alignment_checked': True}},
            'results': [{'id': 'Q1', 'page': 1, 'verdict': 'correct', 'reviewed': True, 'auto_approved': True,
                         'transcription': 'apple', 'mark_box': [0.22, 0.11, 0.28, 0.15]}],
            'auto_review_summary': {'attempted': 0, 'resolved': 0, 'remaining': 0},
        })

        out_dir = Path(self.tmp.name) / 'inv_print_out'
        _, exp = _http_json(self.base_url, '/api/print/face-pdf', method='POST', token=self.token,
                            body={'batch_id': bid, 'side': 1, 'action': 'export', 'folder': str(out_dir)})
        _, conf = _http_json(self.base_url, f"/api/print/jobs/{exp['job']['id']}/confirm", method='POST', token=self.token)
        self.assertEqual(conf['state']['steps']['states'][4], '已完成')

        # Move Q1 write_box and regrade from correct -> incorrect
        _http_json(self.base_url, '/api/questions/Q1', method='PUT', token=self.token,
                   body={'write_box': [0.55, 0.65, 0.80, 0.75], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        fake_conn = ({'provider': 'mock', 'url': 'https://mock.local/v1', 'model': 'm', 'key': 'k',
                      '_grading_mode': 'fast', 'timeout_seconds': 60, 'max_calls': 10, '_auto_max_calls': False,
                      'parallel_limit': 1, '_meter': {'calls': 0, 'tokens': 0}}, None, 'issues')
        with patch('server.workflow_ops._build_grade_connections', return_value=fake_conn), \
             patch('server.workflow_ops.grade_with_review', return_value={
                 'coordinate_space': 'template',
                 'results': [{'id': 'Q1', 'page': 1, 'verdict': 'incorrect', 'reviewed': False,
                              'transcription': 'wrong', 'mark_box': [0.58, 0.67, 0.68, 0.72]}],
                 'auto_review_summary': {'attempted': 0, 'resolved': 0, 'remaining': 0},
             }):
            _, task = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST', token=self.token,
                                 body={'mode': 'fast'})
            self._wait_task(task['id'])

        # Old print job stays in history marked stale, and Step 5 is back to 进行中
        _, st = _http_json(self.base_url, '/api/projects/state', token=self.token)
        self.assertEqual(st['steps']['states'][4], '进行中')
        self.assertTrue(sess.project['print_jobs'][0].get('stale'))

        # Exporting and confirming a fresh print job restores Step 5 to 已完成
        _, exp2 = _http_json(self.base_url, '/api/print/face-pdf', method='POST', token=self.token,
                             body={'batch_id': bid, 'side': 1, 'action': 'export', 'folder': str(out_dir)})
        _, conf2 = _http_json(self.base_url, f"/api/print/jobs/{exp2['job']['id']}/confirm", method='POST', token=self.token)
        self.assertEqual(conf2['state']['steps']['states'][4], '已完成')
        self.assertEqual(len(sess.project['print_jobs']), 2)

    def test_p0_regrade_preserves_concurrent_teacher_verdict_on_other_question(self):
        from unittest.mock import patch

        blank = self._make_blank_pdf('concurrent_q2.pdf', 1)
        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)]})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q1', 'page': 1, 'label': '1', 'type': '填空', 'answer': 'apple', 'rubric': 'r',
                         'write_box': [0.10, 0.10, 0.30, 0.16], 'confirm': True})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q2', 'page': 1, 'label': '2', 'type': '填空', 'answer': 'banana', 'rubric': 'r',
                         'write_box': [0.10, 0.40, 0.30, 0.46], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        _http_json(self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
                   body={'side': 'fronts', 'paths': [str(blank)]})
        _, committed = _http_json(self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
                                  body={'name': 'ConcurrentBatch'})
        bid = committed['batch_id']
        sess = self.app.state.session
        sess.project['layout_engine_version'] = 86
        page0 = sess.project['submissions'][0]['pages'][0]
        sess.project['runs'].append({
            'submission': 0, 'revision': sess.project['revision'], 'coordinate_space': 'template',
            'pipeline_version': 121, 'review_pages': {'1': page0},
            'registrations': {'1': {'alignment_checked': True}},
            'results': [
                {'id': 'Q1', 'page': 1, 'verdict': 'correct', 'reviewed': True, 'auto_approved': True,
                 'transcription': 'apple', 'mark_box': [0.22, 0.11, 0.28, 0.15]},
                {'id': 'Q2', 'page': 1, 'verdict': 'correct', 'reviewed': True, 'auto_approved': True,
                 'transcription': 'banana', 'mark_box': [0.22, 0.41, 0.28, 0.45]},
            ],
            'auto_review_summary': {'attempted': 0, 'resolved': 0, 'remaining': 0},
        })
        proj_path = Path(self.tmp.name) / 'concurrent_q2.gradedesk.json'
        _http_json(self.base_url, '/api/projects/save', method='POST', token=self.token,
                   body={'path': str(proj_path)})

        # Move Q1 write_box and start Q1-only regrade
        _http_json(self.base_url, '/api/questions/Q1', method='PUT', token=self.token,
                   body={'write_box': [0.55, 0.65, 0.80, 0.74], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)

        started = threading.Event()
        release = threading.Event()

        def slow_grade(*_args, **_kwargs):
            started.set()
            release.wait(timeout=3)
            return {
                'coordinate_space': 'template',
                'results': [{'id': 'Q1', 'page': 1, 'verdict': 'correct', 'reviewed': False,
                             'transcription': 'apple', 'mark_box': [0.58, 0.67, 0.68, 0.72]}],
                'auto_review_summary': {'attempted': 0, 'resolved': 0, 'remaining': 0},
            }

        fake_conn = ({'provider': 'mock', 'url': 'https://mock.local/v1', 'model': 'm', 'key': 'k',
                      '_grading_mode': 'fast', 'timeout_seconds': 60, 'max_calls': 10, '_auto_max_calls': False,
                      'parallel_limit': 1, '_meter': {'calls': 0, 'tokens': 0}}, None, 'issues')
        with patch('server.workflow_ops._build_grade_connections', return_value=fake_conn), \
             patch('server.workflow_ops.grade_with_review', side_effect=slow_grade):
            s, task = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST', token=self.token,
                                 body={'mode': 'fast'})
            self.assertEqual(s, 200)
            self.assertTrue(started.wait(timeout=3))

            # Mid-flight teacher manually marks Q2 as incorrect and saves
            s_edit, _ = _http_json(self.base_url, '/api/review/runs/0/items/Q2', method='PUT', token=self.token,
                                   body={'verdict': 'incorrect', 'reviewed': True})
            self.assertEqual(s_edit, 200)
            release.set()
            snap = self._wait_task(task['id'])
            self.assertEqual(snap['result']['completed'], 1)

        by_id = {r['id']: r for r in sess.project['runs'][0]['results']}
        self.assertEqual(by_id['Q2']['verdict'], 'incorrect')
        self.assertTrue(by_id['Q2'].get('teacher_verdict'))
        self.assertFalse(by_id['Q2'].get('auto_approved'))
        # Re-open from disk to verify persisted Q2 verdict was NOT clobbered
        _http_json(self.base_url, '/api/projects/open', method='POST', token=self.token,
                   body={'path': str(proj_path)})
        by_id_disk = {r['id']: r for r in sess.project['runs'][0]['results']}
        self.assertEqual(by_id_disk['Q2']['verdict'], 'incorrect')
        self.assertTrue(by_id_disk['Q2'].get('teacher_verdict'))

    def test_p0_open_project_concurrent_save_keeps_consistent_baseline(self):
        from unittest.mock import patch
        from core.project_store import load_project as real_load_project
        from server.session import WorkspaceSession

        blank = self._make_blank_pdf('open_race.pdf', 1)
        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)]})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q1', 'page': 1, 'label': '1', 'answer': 'ok', 'rubric': 'r',
                         'write_box': [0.2, 0.2, 0.5, 0.26], 'confirm': True})
        sess_a = self.app.state.session
        sess_a.project['runs'].append({
            'submission': 0, 'revision': sess_a.project['revision'], 'time': '2026-12-19 10:50:00',
            'model': 'm', 'coordinate_space': 'template',
            'results': [{'id': 'Q1', 'page': 1, 'verdict': 'correct', 'reviewed': True,
                         'mark_box': [0.2, 0.2, 0.3, 0.25]}],
        })
        proj_path = Path(self.tmp.name) / 'open_race.gradedesk.json'
        _http_json(self.base_url, '/api/projects/save', method='POST', token=self.token,
                   body={'path': str(proj_path)})

        # Window B opens the same project independently
        sess_b = WorkspaceSession(data_dir=self.data_dir / 'win_b')
        sess_b.open_project(str(proj_path))

        entered = threading.Event()
        release = threading.Event()
        calls = {'n': 0}

        def paused_load(path, *, review_notice=None):
            data = real_load_project(path, review_notice=review_notice)
            calls['n'] += 1
            if calls['n'] == 1:
                entered.set()
                release.wait(timeout=3)
            return data

        open_result = {}

        def do_open_a():
            open_result['resp'] = _http_json(self.base_url, '/api/projects/open', method='POST', token=self.token,
                                             body={'path': str(proj_path)})

        with patch('server.session.load_project', side_effect=paused_load):
            t = threading.Thread(target=do_open_a)
            t.start()
            self.assertTrue(entered.wait(timeout=3))

            # Window B updates Q1 -> incorrect and saves to disk while Window A is paused
            sess_b.project['runs'][0]['results'][0]['verdict'] = 'incorrect'
            sess_b.project['runs'][0]['results'][0]['teacher_verdict'] = True
            sess_b.save_project()

            release.set()
            t.join(timeout=3)

        self.assertEqual(open_result['resp'][0], 200)
        # Window A must have reloaded Window B's latest version (never stale v1 with v2 baseline)
        self.assertEqual(sess_a.project['runs'][0]['results'][0]['verdict'], 'incorrect')
        s_save, _ = _http_json(self.base_url, '/api/projects/save', method='POST', token=self.token, body={})
        self.assertEqual(s_save, 200)
        sess_check = WorkspaceSession(data_dir=self.data_dir / 'win_c')
        sess_check.open_project(str(proj_path))
        self.assertEqual(sess_check.project['runs'][0]['results'][0]['verdict'], 'incorrect')

    def test_p1_unconfirmed_print_job_and_sidecar_merge_invalidate_print(self):
        from core.project_store import write_review_edits

        blank = self._make_blank_pdf('stale_pdf_b.pdf', 2)
        students = self._make_blank_pdf('stale_pdf_s.pdf', 2)
        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)]})
        for qid, pg in (('Q1', 1), ('Q2', 2)):
            _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                       body={'id': qid, 'page': pg, 'label': qid, 'type': '填空', 'answer': 'a', 'rubric': 'r',
                             'write_box': [0.2, 0.2, 0.5, 0.26], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        _http_json(self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
                   body={'side': 'duplex', 'paths': [str(students)]})
        _, committed = _http_json(self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
                                  body={'name': 'StalePrintBatch'})
        bid = committed['batch_id']
        sess = self.app.state.session
        pages = sess.project['submissions'][0]['pages']
        sess.project['runs'].append({
            'submission': 0, 'revision': sess.project['revision'], 'time': '2026-12-19 10:52:00',
            'model': 'm', 'coordinate_space': 'template',
            'review_pages': {'1': pages[0], '2': pages[1]},
            'results': [
                {'id': 'Q1', 'page': 1, 'verdict': 'correct', 'reviewed': True, 'teacher_verdict': True,
                 'mark_box': [0.22, 0.21, 0.30, 0.26]},
                {'id': 'Q2', 'page': 2, 'verdict': 'correct', 'reviewed': True, 'teacher_verdict': True,
                 'mark_box': [0.22, 0.21, 0.30, 0.26]},
            ],
        })
        out_dir = Path(self.tmp.name) / 'stale_print_out'
        _, s_job = _http_json(self.base_url, '/api/print/face-pdf', method='POST', token=self.token,
                              body={'batch_id': bid, 'side': 1, 'action': 'export', 'folder': str(out_dir)})
        _, d_job = _http_json(self.base_url, '/api/print/duplex-pdf', method='POST', token=self.token,
                              body={'batch_id': bid, 'action': 'export', 'folder': str(out_dir), 'mode': 'duplexlong'})

        # Teacher modifies Q1 before confirming either exported PDF -> BOTH must become stale and reject confirm
        _http_json(self.base_url, '/api/review/runs/0/items/Q1', method='PUT', token=self.token,
                   body={'verdict': 'incorrect', 'reviewed': True})
        self.assertEqual(
            _http_json(self.base_url, f"/api/print/jobs/{s_job['job']['id']}/confirm", method='POST', token=self.token)[0],
            400,
        )
        self.assertEqual(
            _http_json(self.base_url, f"/api/print/jobs/{d_job['job']['id']}/confirm", method='POST', token=self.token)[0],
            400,
        )
        self.assertTrue(Path(s_job['path']).is_file())
        self.assertTrue(Path(d_job['path']).is_file())

        # Export & confirm fresh duplex job -> Step 5 is 已完成; then merge external .review.json edit -> Step 5 becomes 进行中
        _, d_job2 = _http_json(self.base_url, '/api/print/duplex-pdf', method='POST', token=self.token,
                               body={'batch_id': bid, 'action': 'export', 'folder': str(out_dir), 'mode': 'duplexlong'})
        _, conf = _http_json(self.base_url, f"/api/print/jobs/{d_job2['job']['id']}/confirm", method='POST', token=self.token)
        self.assertEqual(conf['state']['steps']['states'][4], '已完成')
        proj_path = Path(self.tmp.name) / 'sidecar_inv_print.gradedesk.json'
        _http_json(self.base_url, '/api/projects/save', method='POST', token=self.token,
                   body={'path': str(proj_path)})
        write_review_edits(
            proj_path, sess.project, sess.project['runs'][0],
            [{'id': 'Q2', 'page': 2, 'verdict': 'incorrect', 'reviewed': True, 'teacher_verdict': True,
              'mark_box': [0.22, 0.21, 0.30, 0.26]}],
        )
        s_open, opened = _http_json(self.base_url, '/api/projects/open', method='POST', token=self.token,
                                    body={'path': str(proj_path), 'discard_unsaved': True})
        self.assertEqual(s_open, 200)
        self.assertEqual(opened['steps']['states'][4], '进行中')

    def test_p1_moving_number_bbox_preserves_read_region_and_detects_effective_drift(self):
        blank = self._make_blank_pdf('num_bbox.pdf', 1)
        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)]})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q1', 'page': 1, 'label': '1', 'type': '填空', 'answer': 'ok', 'rubric': 'r',
                         'write_box': [0.13, 0.175, 0.27, 0.265], 'confirm': True})
        sess = self.app.state.session
        sess.project['questions'][0]['read_region'] = [0.16, 0.18, 0.27, 0.245]
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        _http_json(self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
                   body={'side': 'fronts', 'paths': [str(blank)]})
        _, committed = _http_json(self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
                                  body={'name': 'NumBoxBatch'})
        bid = committed['batch_id']
        sess.project['runs'].append({
            'submission': 0, 'revision': sess.project['revision'], 'coordinate_space': 'template',
            'results': [{'id': 'Q1', 'page': 1, 'verdict': 'correct', 'reviewed': True, 'teacher_verdict': True,
                         'mark_box': [0.22, 0.20, 0.26, 0.24]}],
        })

        # Moving only number_bbox must preserve valid read_region and NOT mark Q1 stale
        s, _ = _http_json(self.base_url, '/api/questions/Q1', method='PUT', token=self.token,
                          body={'number_bbox': [0.08, 0.18, 0.12, 0.24]})
        self.assertEqual(s, 200)
        q1 = sess.project['questions'][0]
        self.assertEqual(q1.get('read_region'), [0.16, 0.18, 0.27, 0.245])
        self.assertEqual(q1.get('region_version', 0), 0)
        self.assertFalse(sess.project['runs'][0]['results'][0].get('region_stale'))

        # Clearing read_region changes effective recognition region -> MUST bump region_version and block print
        s, _ = _http_json(self.base_url, '/api/questions/Q1', method='PUT', token=self.token,
                          body={'read_region': None})
        self.assertEqual(s, 200)
        self.assertEqual(q1.get('region_version'), 1)
        self.assertTrue(sess.project['runs'][0]['results'][0].get('region_stale'))
        _, pstate = _http_json(self.base_url, f'/api/print/state?batch_id={bid}', token=self.token)
        self.assertFalse(pstate['faces'][0]['ready'])

    def test_p2_partial_region_drift_reports_saved_remaining_count(self):
        from unittest.mock import patch

        blank = self._make_blank_pdf('partial_drift.pdf', 1)
        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)]})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q1', 'page': 1, 'label': '1', 'type': '填空', 'answer': 'a', 'rubric': 'r',
                         'write_box': [0.10, 0.10, 0.30, 0.16], 'confirm': True})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q2', 'page': 1, 'label': '2', 'type': '填空', 'answer': 'b', 'rubric': 'r',
                         'write_box': [0.10, 0.40, 0.30, 0.46], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        _http_json(self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
                   body={'side': 'fronts', 'paths': [str(blank)]})
        _, committed = _http_json(self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
                                  body={'name': 'PartialDriftBatch'})
        bid = committed['batch_id']
        sess = self.app.state.session
        sess.project['layout_engine_version'] = 86
        page0 = sess.project['submissions'][0]['pages'][0]
        sess.project['runs'].append({
            'submission': 0, 'revision': sess.project['revision'], 'coordinate_space': 'template',
            'pipeline_version': 121, 'review_pages': {'1': page0},
            'registrations': {'1': {'alignment_checked': True}},
            'results': [
                {'id': 'Q1', 'page': 1, 'verdict': 'correct', 'reviewed': False, 'region_stale': True,
                 'transcription': 'a', 'mark_box': [0.22, 0.11, 0.28, 0.15]},
                {'id': 'Q2', 'page': 1, 'verdict': 'correct', 'reviewed': False, 'region_stale': True,
                 'transcription': 'b', 'mark_box': [0.22, 0.41, 0.28, 0.45]},
            ],
            'auto_review_summary': {'attempted': 0, 'resolved': 0, 'remaining': 2},
        })

        started = threading.Event()
        release = threading.Event()

        def slow_grade(*_args, **_kwargs):
            started.set()
            release.wait(timeout=3)
            return {
                'coordinate_space': 'template',
                'results': [
                    {'id': 'Q1', 'page': 1, 'verdict': 'correct', 'reviewed': False,
                     'transcription': 'a', 'mark_box': [0.22, 0.11, 0.28, 0.15]},
                    {'id': 'Q2', 'page': 1, 'verdict': 'incorrect', 'reviewed': False,
                     'transcription': 'x', 'mark_box': [0.22, 0.41, 0.28, 0.45]},
                ],
                'auto_review_summary': {'attempted': 0, 'resolved': 0, 'remaining': 0},
            }

        fake_conn = ({'provider': 'mock', 'url': 'https://mock.local/v1', 'model': 'm', 'key': 'k',
                      '_grading_mode': 'fast', 'timeout_seconds': 60, 'max_calls': 10, '_auto_max_calls': False,
                      'parallel_limit': 1, '_meter': {'calls': 0, 'tokens': 0}}, None, 'issues')
        with patch('server.workflow_ops._build_grade_connections', return_value=fake_conn), \
             patch('server.workflow_ops.grade_with_review', side_effect=slow_grade):
            _, task = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST', token=self.token,
                                 body={'mode': 'fast'})
            self.assertTrue(started.wait(timeout=3))
            # Move only Q1 mid-flight while Q2 finishes normally
            _http_json(self.base_url, '/api/questions/Q1', method='PUT', token=self.token,
                       body={'write_box': [0.55, 0.70, 0.80, 0.78], 'confirm': True})
            release.set()
            snap = self._wait_task(task['id'])

        self.assertEqual(snap['result']['completed'], 1)
        self.assertEqual(snap['result']['remaining'], 1)
        _, rstate = _http_json(self.base_url, '/api/review/state', token=self.token)
        self.assertEqual(rstate['total_issues'], 1)
        self.assertEqual(rstate['issues'][0]['id'], 'Q1')

    def test_p2_task_busy_409_distinguished_from_file_conflict_code(self):
        from unittest.mock import patch
        from core.engine import load_pages as real_load_pages
        from core.project_store import write_review_edits

        pdf_a = self._make_blank_pdf('busy_code.pdf', 1)
        entered = threading.Event()
        release = threading.Event()

        def slow_load(path):
            entered.set()
            release.wait(timeout=3)
            return real_load_pages(path)

        with patch('server.workflow_ops.load_pages', side_effect=slow_load):
            t = threading.Thread(
                target=lambda: _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                                          body={'kind': 'blank', 'paths': [str(pdf_a)]}),
            )
            t.start()
            self.assertTrue(entered.wait(timeout=3))
            st_busy, body_busy = _http_json(self.base_url, '/api/projects/new', method='POST', token=self.token,
                                            body={'discard_unsaved': True})
            release.set()
            t.join(timeout=3)
        self.assertEqual(st_busy, 409)
        self.assertEqual(body_busy.get('code'), 'task_busy')

        # Sidecar conflict returns review_sidecar_conflict code
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q1', 'page': 1, 'label': '1', 'answer': 'ok', 'rubric': 'r',
                         'write_box': [0.2, 0.2, 0.5, 0.26], 'confirm': True})
        sess = self.app.state.session
        sess.project['runs'].append({
            'submission': 0, 'revision': sess.project['revision'], 'time': '2026-12-19 10:55:00',
            'model': 'm', 'coordinate_space': 'template',
            'results': [{'id': 'Q1', 'page': 1, 'verdict': 'correct', 'reviewed': True,
                         'mark_box': [0.2, 0.2, 0.3, 0.25]}],
        })
        proj_path = Path(self.tmp.name) / 'code_test.gradedesk.json'
        _http_json(self.base_url, '/api/projects/save', method='POST', token=self.token,
                   body={'path': str(proj_path)})
        write_review_edits(
            proj_path, sess.project, sess.project['runs'][0],
            [{'id': 'Q1', 'page': 1, 'verdict': 'incorrect', 'reviewed': True, 'teacher_verdict': True,
              'mark_box': [0.2, 0.2, 0.3, 0.25]}],
        )
        st_side, body_side = _http_json(self.base_url, '/api/projects/save', method='POST', token=self.token, body={})
        self.assertEqual(st_side, 409)
        self.assertEqual(body_side.get('code'), 'review_sidecar_conflict')

    def test_regrade_one_leaves_other_manual_scores_and_failed_attempts_intact(self):
        from unittest.mock import patch
        from copy import deepcopy
        blank=self._make_blank_pdf('two.pdf',1)
        def post(path,body,method='POST'):
            status,result=_http_json(self.base_url,'/api/'+path,method=method,token=self.token,body=body)
            self.assertEqual(status,200,result)
            return result
        post('setup/import',{'kind':'blank','paths':[str(blank)]})
        for i in (1,2):
            post('questions',dict(id=f'Q{i}',page=1,label=str(i),type='填空',answer='A',rubric='A',
                                  write_box=[.1,.2*i,.3,.2*i+.07],confirm=True))
        post('questions/approve-layout',{})
        post('batches/pending/import',dict(side='fronts',paths=[str(blank)]))
        bid=post('batches/pending/commit',{'name':'匿名'})['batch_id']
        project=self.app.state.session.project
        rows=[dict(id=f'Q{i}',page=1,verdict='correct',reviewed=True,teacher_verdict=i==2,
                   auto_approved=i==1,transcription='A',mark_box=[.1,.2*i,.13,.2*i+.01]) for i in (1,2)]
        other=deepcopy(rows[1])
        project['runs']=[dict(submission=0,revision=project['revision'],coordinate_space='template',
            pipeline_version=121,review_pages={'1':project['submissions'][0]['pages'][0]},
            registrations={'1':{'alignment_checked':True}},results=rows,
            auto_review_summary={'attempted':0,'resolved':0,'remaining':0})]
        response=post('questions/Q1',dict(answer='B',rubric='B',confirm=True,regrade_one=True),'PUT')
        self.assertEqual(response['questions']['regrade_batches'][0]['question_ids'],['Q1'])
        def grade(*args,**kw):
            self.assertEqual(kw['only_ids'],{'Q1'})
            return dict(coordinate_space='template',pipeline_version=121,
                        results=[dict(rows[0],verdict='incorrect',reviewed=False,auto_approved=False)])
        for mock in (RuntimeError('未完成'),grade):
            conn=({'provider':'mock','url':'https://mock.local/v1','model':'m','key':'k',
                   '_grading_mode':'fast','max_calls':10,'_auto_max_calls':False,'parallel_limit':1},None,'issues')
            with patch('server.workflow_ops._build_grade_connections',return_value=conn), patch('server.workflow_ops.grade_with_review',side_effect=mock):
                task=post(f'batches/{bid}/grade',dict(mode='fast',question_id='Q1'))
                result=self._wait_task(task['id'])
            self.assertEqual(result['status'],'done',result)
            first,second=project['runs'][-1]['results']
            self.assertEqual(second,other)
            self.assertEqual(bool(first.get('answer_stale')),mock!=grade,result)
        self.assertEqual(first['verdict'],'incorrect')

    def test_p0_same_question_regrade_preserves_teacher_verdict_transcription_and_mark(self):
        from unittest.mock import patch

        blank = self._make_blank_pdf('same_q_merge.pdf', 1)
        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)]})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q1', 'page': 1, 'label': '1', 'type': '填空', 'answer': 'apple', 'rubric': 'r',
                         'write_box': [0.10, 0.10, 0.30, 0.16], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        _http_json(self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
                   body={'side': 'fronts', 'paths': [str(blank)]})
        _, committed = _http_json(self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
                                  body={'name': 'SameQBatch'})
        bid = committed['batch_id']
        sess = self.app.state.session
        sess.project['layout_engine_version'] = 86
        page0 = sess.project['submissions'][0]['pages'][0]
        sess.project['runs'].append({
            'submission': 0, 'revision': sess.project['revision'], 'coordinate_space': 'template',
            'pipeline_version': 121, 'review_pages': {'1': page0},
            'registrations': {'1': {'alignment_checked': True}},
            'results': [{'id': 'Q1', 'page': 1, 'verdict': 'correct', 'reviewed': True, 'auto_approved': True,
                         'transcription': 'apple', 'mark_box': [0.22, 0.11, 0.28, 0.15]}],
            'auto_review_summary': {'attempted': 0, 'resolved': 0, 'remaining': 0},
        })
        proj_path = Path(self.tmp.name) / 'same_q_merge.gradedesk.json'
        _http_json(self.base_url, '/api/projects/save', method='POST', token=self.token,
                   body={'path': str(proj_path)})

        # Move Q1 write_box -> region_version = 1, start Q1 regrade
        _http_json(self.base_url, '/api/questions/Q1', method='PUT', token=self.token,
                   body={'write_box': [0.55, 0.65, 0.80, 0.74], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)

        started = threading.Event()
        release = threading.Event()

        def slow_grade(*_args, **_kwargs):
            started.set()
            release.wait(timeout=3)
            return {
                'coordinate_space': 'template',
                'pipeline_version': 121,
                'results': [{'id': 'Q1', 'page': 1, 'verdict': 'correct', 'reviewed': False,
                             'transcription': 'auto-text', 'mark_box': [0.58, 0.67, 0.68, 0.72]}],
                'auto_review_summary': {'attempted': 0, 'resolved': 0, 'remaining': 0},
            }

        fake_conn = ({'provider': 'mock', 'url': 'https://mock.local/v1', 'model': 'm', 'key': 'k',
                      '_grading_mode': 'fast', 'timeout_seconds': 60, 'max_calls': 10, '_auto_max_calls': False,
                      'parallel_limit': 1, '_meter': {'calls': 0, 'tokens': 0}}, None, 'issues')
        with patch('server.workflow_ops._build_grade_connections', return_value=fake_conn), \
             patch('server.workflow_ops.grade_with_review', side_effect=slow_grade):
            s, task = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST', token=self.token,
                                 body={'mode': 'fast'})
            self.assertEqual(s, 200)
            self.assertTrue(started.wait(timeout=3))

            # Mid-flight teacher overrides verdict, transcription, and manual mark_box on Q1 itself
            s_edit, _ = _http_json(self.base_url, '/api/review/runs/0/items/Q1', method='PUT', token=self.token,
                                   body={
                                       'verdict': 'incorrect',
                                       'transcription': 'manual text',
                                       'mark_box': [0.63, 0.20, 0.67, 0.26],
                                       'reviewed': True,
                                   })
            self.assertEqual(s_edit, 200)
            release.set()
            snap = self._wait_task(task['id'])
            self.assertEqual(snap['result']['completed'], 1)

        # Reload from disk and check all teacher fields + fresh region_version survived
        _http_json(self.base_url, '/api/projects/open', method='POST', token=self.token,
                   body={'path': str(proj_path)})
        q1 = sess.project['runs'][0]['results'][0]
        self.assertEqual(q1['verdict'], 'incorrect')
        self.assertTrue(q1.get('teacher_verdict'))
        self.assertEqual(q1['transcription'], 'manual text')
        self.assertTrue(q1.get('manual_mark'))
        self.assertEqual(q1['mark_box'], [0.63, 0.2, 0.67, 0.26])
        self.assertEqual(q1.get('region_version'), 1)
        self.assertFalse(q1.get('region_stale'))

        # A subsequent non-full regrade finds nothing left to redo
        with patch('server.workflow_ops._build_grade_connections', return_value=fake_conn):
            s2, _ = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST', token=self.token,
                               body={'mode': 'fast'})
            self.assertEqual(s2, 400)

        # Even a full regrade with preserve_teacher=True retains the teacher's decision & manual mark
        with patch('server.workflow_ops._build_grade_connections', return_value=fake_conn), \
             patch('server.workflow_ops.grade_with_review', return_value={
                 'coordinate_space': 'template',
                 'results': [{'id': 'Q1', 'page': 1, 'verdict': 'correct', 'reviewed': False,
                              'transcription': 'second-auto', 'mark_box': [0.58, 0.67, 0.68, 0.72]}],
                 'auto_review_summary': {'attempted': 0, 'resolved': 0, 'remaining': 0},
             }):
            s3, task2 = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST', token=self.token,
                                   body={'mode': 'fast', 'full': True, 'preserve_teacher': True})
            self.assertEqual(s3, 200)
            self._wait_task(task2['id'])
        q1_after = sess.project['runs'][0]['results'][0]
        self.assertEqual(q1_after['verdict'], 'incorrect')
        self.assertTrue(q1_after.get('teacher_verdict'))
        self.assertEqual(q1_after['transcription'], 'manual text')
        self.assertEqual(q1_after['mark_box'], [0.63, 0.2, 0.67, 0.26])

    def test_p0_save_and_checkpoint_use_written_baseline_against_concurrent_window(self):
        from unittest.mock import patch
        from core.project_store import write_project as real_write_project
        from server.session import ProjectConflictError, WorkspaceSession

        for path_kind in ('save_project', 'checkpoint'):
            with self.subTest(path_kind=path_kind):
                _http_json(self.base_url, '/api/projects/new', method='POST', token=self.token,
                           body={'discard_unsaved': True})
                blank = self._make_blank_pdf(f'save_race_{path_kind}.pdf', 1)
                _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                           body={'kind': 'blank', 'paths': [str(blank)]})
                _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                           body={'id': 'Q1', 'page': 1, 'label': '1', 'answer': 'ok', 'rubric': 'r',
                                 'write_box': [0.2, 0.2, 0.5, 0.26], 'confirm': True})
                sess_a = self.app.state.session
                sess_a.project['runs'].append({
                    'submission': 0, 'revision': sess_a.project['revision'], 'time': '2026-12-19 11:00:00',
                    'model': 'm', 'coordinate_space': 'template',
                    'results': [{'id': 'Q1', 'page': 1, 'verdict': 'correct' if path_kind == 'save_project' else 'partial',
                                 'reviewed': True, 'mark_box': [0.2, 0.2, 0.3, 0.25]}],
                })
                proj_path = Path(self.tmp.name) / f'save_race_{path_kind}.gradedesk.json'
                _http_json(self.base_url, '/api/projects/save', method='POST', token=self.token,
                           body={'path': str(proj_path)})

                race_done = {'done': False}

                def racing_write(path, project, **kwargs):
                    sig = real_write_project(path, project, **kwargs)
                    if not race_done['done']:
                        race_done['done'] = True
                        # Simulate Window B opening v1, changing verdict -> incorrect, and saving v2
                        sess_b = WorkspaceSession(data_dir=self.data_dir / f'win_b_{path_kind}')
                        sess_b.open_project(str(proj_path))
                        sess_b.project['runs'][0]['results'][0]['verdict'] = 'incorrect'
                        sess_b.project['runs'][0]['results'][0]['teacher_verdict'] = True
                        sess_b.save_project()
                    return sig

                with patch('server.session.write_project', side_effect=racing_write):
                    if path_kind == 'save_project':
                        sess_a.save_project()
                    else:
                        sess_a.checkpoint()

                # Second save by Window A MUST conflict (409) because its baseline is v1, NOT Window B's v2
                with self.assertRaises(ProjectConflictError):
                    if path_kind == 'save_project':
                        sess_a.save_project()
                    else:
                        sess_a.checkpoint()

                sess_check = WorkspaceSession(data_dir=self.data_dir / f'win_c_{path_kind}')
                sess_check.open_project(str(proj_path))
                self.assertEqual(sess_check.project['runs'][0]['results'][0]['verdict'], 'incorrect')

    def test_p1_mid_export_verdict_change_marks_single_and_duplex_job_stale(self):
        from unittest.mock import patch
        from core.paper_setup import combine as real_combine
        from core.print_output import write_face_pdf as real_write_face_pdf

        blank = self._make_blank_pdf('mid_exp_b.pdf', 2)
        students = self._make_blank_pdf('mid_exp_s.pdf', 2)
        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)]})
        for qid, pg in (('Q1', 1), ('Q2', 2)):
            _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                       body={'id': qid, 'page': pg, 'label': qid, 'type': '填空', 'answer': 'a', 'rubric': 'r',
                             'write_box': [0.2, 0.2, 0.5, 0.26], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        _http_json(self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
                   body={'side': 'duplex', 'paths': [str(students)]})
        _, committed = _http_json(self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
                                  body={'name': 'MidExpBatch'})
        bid = committed['batch_id']
        sess = self.app.state.session
        pages = sess.project['submissions'][0]['pages']
        sess.project['runs'].append({
            'submission': 0, 'revision': sess.project['revision'], 'coordinate_space': 'template',
            'review_pages': {'1': pages[0], '2': pages[1]},
            'results': [
                {'id': 'Q1', 'page': 1, 'verdict': 'correct', 'reviewed': True, 'teacher_verdict': True,
                 'mark_box': [0.22, 0.21, 0.30, 0.26]},
                {'id': 'Q2', 'page': 2, 'verdict': 'correct', 'reviewed': True, 'teacher_verdict': True,
                 'mark_box': [0.22, 0.21, 0.30, 0.26]},
            ],
        })
        out_dir = Path(self.tmp.name) / 'mid_exp_out'

        def face_with_edit(*args, **kwargs):
            out = real_write_face_pdf(*args, **kwargs)
            _http_json(self.base_url, '/api/review/runs/0/items/Q1', method='PUT', token=self.token,
                       body={'verdict': 'incorrect', 'reviewed': True})
            return out

        with patch('server.review_print_ops.write_face_pdf', side_effect=face_with_edit):
            s1, r1 = _http_json(self.base_url, '/api/print/face-pdf', method='POST', token=self.token,
                                body={'batch_id': bid, 'side': 1, 'action': 'export', 'folder': str(out_dir)})
        self.assertEqual(s1, 200)
        self.assertTrue(r1['job'].get('stale'))
        self.assertEqual(
            _http_json(self.base_url, f"/api/print/jobs/{r1['job']['id']}/confirm", method='POST', token=self.token)[0],
            400,
        )

        def combine_with_edit(*args, **kwargs):
            out = real_combine(*args, **kwargs)
            _http_json(self.base_url, '/api/review/runs/0/items/Q2', method='PUT', token=self.token,
                       body={'verdict': 'incorrect', 'reviewed': True})
            return out

        with patch('core.paper_setup.combine', side_effect=combine_with_edit):
            s2, r2 = _http_json(self.base_url, '/api/print/duplex-pdf', method='POST', token=self.token,
                                body={'batch_id': bid, 'action': 'export', 'folder': str(out_dir), 'mode': 'duplexlong'})
        self.assertEqual(s2, 200)
        self.assertTrue(r2['job'].get('stale'))
        self.assertEqual(
            _http_json(self.base_url, f"/api/print/jobs/{r2['job']['id']}/confirm", method='POST', token=self.token)[0],
            400,
        )
        self.assertNotEqual(r2['state']['steps']['states'][4], '已完成')

    def test_p1_local_ocr_recheck_saved_choice_persists_to_disk(self):
        from unittest.mock import patch

        blank = self._make_blank_pdf('local_ocr_choice.pdf', 1)
        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)]})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q1', 'page': 1, 'label': '1', 'type': '选择',
                         'prompt': '( ) 1. A. cat  B. dog', 'answer': 'A', 'rubric': '选 A 得满分',
                         'write_box': [0.10, 0.10, 0.30, 0.16], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        _http_json(self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
                   body={'side': 'fronts', 'paths': [str(blank)]})
        _, committed = _http_json(self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
                                  body={'name': 'LocalChoiceBatch'})
        bid = committed['batch_id']
        sess = self.app.state.session
        sess.project['layout_engine_version'] = 86
        page0 = sess.project['submissions'][0]['pages'][0]
        sess.project['runs'].append({
            'submission': 0, 'revision': sess.project['revision'], 'coordinate_space': 'template',
            'pipeline_version': 121, 'review_pages': {'1': page0},
            'registrations': {'1': {'alignment_checked': True}},
            'results': [{'id': 'Q1', 'page': 1, 'verdict': 'needs_review', 'reviewed': False,
                         'transcription': '', 'mark_box': [0.22, 0.11, 0.28, 0.15]}],
            'auto_review_summary': {'attempted': 0, 'resolved': 0, 'remaining': 1},
        })

        def fake_recheck(run, _qs, _templates, _paper):
            run['results'][0].update(verdict='correct', transcription='A', uncertain=False, reviewed=False)
            return 1

        fake_conn = ({'provider': 'mock', 'url': 'https://mock.local/v1', 'model': 'm', 'key': 'k',
                      '_grading_mode': 'fast', 'timeout_seconds': 60, 'max_calls': 10, '_auto_max_calls': False,
                      'parallel_limit': 1, '_meter': {'calls': 0, 'tokens': 0}}, None, 'issues')
        with patch('server.workflow_ops._build_grade_connections', return_value=fake_conn), \
             patch('server.workflow_ops.recheck_saved_choices', side_effect=fake_recheck), \
             patch('server.workflow_ops.grade_with_review', side_effect=AssertionError('Should not call network model')):
            s, task = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST', token=self.token,
                                 body={'mode': 'fast'})
            self.assertEqual(s, 200)
            snap = self._wait_task(task['id'])

        self.assertEqual(snap['status'], 'done')
        self.assertEqual(snap['result']['completed'], 1)
        self.assertEqual(snap['result']['resolved'], 1)
        self.assertEqual(snap['result']['remaining'], 0)
        self.assertEqual(sess.project['runs'][0]['results'][0]['verdict'], 'correct')
        _, rstate = _http_json(self.base_url, '/api/review/state', token=self.token)
        self.assertEqual(rstate['total_issues'], 0)

    def test_p2_digest_race_during_open_retries_and_returns_409_code(self):
        from unittest.mock import patch
        from server.session import review_file_signature as real_sig

        blank = self._make_blank_pdf('digest_race.pdf', 1)
        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)]})
        proj_path = Path(self.tmp.name) / 'digest_race.gradedesk.json'
        _http_json(self.base_url, '/api/projects/save', method='POST', token=self.token,
                   body={'path': str(proj_path)})

        # Transient digest race recovers cleanly via retry -> 200
        calls = {'n': 0}

        def flaky_sig(*args, **kwargs):
            calls['n'] += 1
            if calls['n'] == 1:
                raise OSError('项目文件正在更新，请重试保存。')
            return real_sig(*args, **kwargs)

        with patch('server.session.review_file_signature', side_effect=flaky_sig):
            s_ok, _ = _http_json(self.base_url, '/api/projects/open', method='POST', token=self.token,
                                 body={'path': str(proj_path)})
        self.assertEqual(s_ok, 200)

        # Persistent digest race returns 409 with project_file_conflict (never 500)
        with patch('server.session.review_file_signature', side_effect=OSError('项目文件正在更新，请重试保存。')):
            s_err, body_err = _http_json(self.base_url, '/api/projects/open', method='POST', token=self.token,
                                         body={'path': str(proj_path)})
        self.assertEqual(s_err, 409)
        self.assertEqual(body_err.get('code'), 'project_file_conflict')

    def test_r6_transcription_only_edit_reconciles_verdict_and_blocks_contradiction(self):
        import fitz
        from unittest.mock import patch
        from core.layout import output_issue

        blank = self._make_blank_pdf('r6_trans_reconcile.pdf', 1)
        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)]})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q1', 'page': 1, 'label': '1', 'type': '选择',
                         'prompt': '( ) 1. A. cat  B. dog', 'answer': 'A', 'rubric': '选 A 得满分，错选不得分。',
                         'write_box': [0.10, 0.10, 0.30, 0.16], 'confirm': True})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q2', 'page': 1, 'label': '2', 'type': '填空',
                         'prompt': '2. ____', 'answer': 'apple', 'rubric': '拼写完全一致给分',
                         'write_box': [0.10, 0.25, 0.35, 0.31], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        _http_json(self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
                   body={'side': 'fronts', 'paths': [str(blank)]})
        _, committed = _http_json(self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
                                  body={'name': 'R6TransBatch'})
        bid = committed['batch_id']
        sess = self.app.state.session
        sess.project['layout_engine_version'] = 86
        page0 = sess.project['submissions'][0]['pages'][0]
        sess.project['runs'].append({
            'submission': 0, 'revision': sess.project['revision'], 'coordinate_space': 'template',
            'pipeline_version': 121, 'review_pages': {'1': page0},
            'registrations': {'1': {'alignment_checked': True}},
            'results': [
                {'id': 'Q1', 'page': 1, 'verdict': 'incorrect', 'reviewed': True, 'auto_approved': True,
                 'transcription': 'C', 'reason': '学生选 C，参考选项 A', 'mark_box': [0.22, 0.11, 0.28, 0.15]},
                {'id': 'Q2', 'page': 1, 'verdict': 'correct', 'reviewed': True, 'auto_approved': True,
                 'transcription': 'apple', 'reason': '拼写一致', 'mark_box': [0.22, 0.26, 0.28, 0.30]},
            ],
            'auto_review_summary': {'attempted': 0, 'resolved': 0, 'remaining': 0},
        })
        proj_path = Path(self.tmp.name) / 'r6_trans_reconcile.gradedesk.json'
        _http_json(self.base_url, '/api/projects/save', method='POST', token=self.token,
                   body={'path': str(proj_path)})

        # Move Q1 write_box -> start partial regrade returning 'B' (incorrect)
        _http_json(self.base_url, '/api/questions/Q1', method='PUT', token=self.token,
                   body={'write_box': [0.40, 0.10, 0.65, 0.16], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)

        started = threading.Event()
        release = threading.Event()

        def slow_choice_grade(*_args, **_kwargs):
            started.set()
            release.wait(timeout=3)
            return {
                'coordinate_space': 'template',
                'pipeline_version': 121,
                'results': [
                    {'id': 'Q1', 'page': 1, 'verdict': 'incorrect', 'reviewed': False,
                     'transcription': 'B', 'reason': '学生选 B，参考选项 A',
                     'mark_box': [0.46, 0.11, 0.52, 0.15]},
                ],
                'auto_review_summary': {'attempted': 1, 'resolved': 1, 'remaining': 0},
            }

        fake_conn = ({'provider': 'mock', 'url': 'https://mock.local/v1', 'model': 'm', 'key': 'k',
                      '_grading_mode': 'fast', 'timeout_seconds': 60, 'max_calls': 10, '_auto_max_calls': False,
                      'parallel_limit': 1, '_meter': {'calls': 0, 'tokens': 0}}, None, 'issues')
        with patch('server.workflow_ops._build_grade_connections', return_value=fake_conn), \
             patch('server.workflow_ops.grade_with_review', side_effect=slow_choice_grade):
            s_g, task = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST', token=self.token,
                                   body={'mode': 'fast'})
            self.assertEqual(s_g, 200)
            self.assertTrue(started.wait(timeout=3))

            # Mid-flight: teacher edits ONLY transcription to 'A' (exact Step4ReviewView payload)
            s_tr, _ = _http_json(self.base_url, '/api/review/runs/0/items/Q1', method='PUT', token=self.token,
                                 body={'transcription': 'A', 'action': 'transcribe'})
            self.assertEqual(s_tr, 200)
            release.set()
            snap = self._wait_task(task['id'])
            self.assertEqual(snap['result']['completed'], 1)
            self.assertEqual(snap['result']['remaining'], 0)

        _http_json(self.base_url, '/api/projects/open', method='POST', token=self.token,
                   body={'path': str(proj_path)})
        q1 = next(r for r in sess.project['runs'][0]['results'] if r['id'] == 'Q1')
        self.assertEqual(q1['transcription'], 'A')
        self.assertTrue(q1.get('teacher_transcription'))
        self.assertFalse(q1.get('teacher_verdict'))
        self.assertEqual(q1['verdict'], 'correct')
        self.assertIn('学生选 A', q1['reason'])

        # Export PDF and compare rendered Q1 pixels against an incorrect mark to verify tick vs circle
        out_dir = Path(self.tmp.name) / 'r6_trans_pdf'
        s_exp, exp = _http_json(self.base_url, '/api/print/face-pdf', method='POST', token=self.token,
                                body={'batch_id': bid, 'side': 1, 'action': 'export', 'folder': str(out_dir)})
        self.assertEqual(s_exp, 200)
        with fitz.open(exp['path']) as doc:
            correct_pix = doc[0].get_pixmap(clip=fitz.Rect(0, 0, doc[0].rect.width, doc[0].rect.height * 0.22)).samples

        _http_json(self.base_url, '/api/review/runs/0/items/Q1', method='PUT', token=self.token,
                   body={'transcription': 'B', 'action': 'transcribe'})
        s_exp2, exp2 = _http_json(self.base_url, '/api/print/face-pdf', method='POST', token=self.token,
                                  body={'batch_id': bid, 'side': 1, 'action': 'export', 'folder': str(out_dir)})
        self.assertEqual(s_exp2, 200)
        with fitz.open(exp2['path']) as doc2:
            wrong_pix = doc2[0].get_pixmap(clip=fitz.Rect(0, 0, doc2[0].rect.width, doc2[0].rect.height * 0.22)).samples
        self.assertNotEqual(correct_pix, wrong_pix)

        # Non-choice Q2: editing transcription alone enters needs_review and blocks PDF export
        _http_json(self.base_url, '/api/review/runs/0/items/Q2', method='PUT', token=self.token,
                   body={'transcription': 'aple', 'action': 'transcribe'})
        q2 = next(r for r in sess.project['runs'][0]['results'] if r['id'] == 'Q2')
        self.assertEqual(q2['verdict'], 'needs_review')
        self.assertTrue(q2.get('teacher_transcription'))
        s_blk, _ = _http_json(self.base_url, '/api/print/face-pdf', method='POST', token=self.token,
                              body={'batch_id': bid, 'side': 1, 'action': 'export', 'folder': str(out_dir)})
        self.assertEqual(s_blk, 400)

        # Defense-in-depth invariant: contradictory raw choice record cannot pass output_issue
        self.assertEqual(
            output_issue({'id': 'Q1', 'page': 1, 'verdict': 'incorrect', 'transcription': 'A',
                          'reason': '学生选 B，参考选项 A', 'mark_box': [0.2, 0.1, 0.26, 0.15]}),
            '答案待判断',
        )

    def test_r6_transcription_only_edit_preserved_across_full_regrade(self):
        from unittest.mock import patch

        blank = self._make_blank_pdf('r6_trans_full.pdf', 1)
        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)]})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q1', 'page': 1, 'label': '1', 'type': '选择',
                         'prompt': '( ) 1. A. cat  B. dog', 'answer': 'A', 'rubric': '选 A 得满分，错选不得分。',
                         'write_box': [0.10, 0.10, 0.30, 0.16], 'confirm': True})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q2', 'page': 1, 'label': '2', 'type': '填空',
                         'prompt': '2. ____', 'answer': 'apple', 'rubric': '拼写一致给分',
                         'write_box': [0.10, 0.30, 0.35, 0.36], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        _http_json(self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
                   body={'side': 'fronts', 'paths': [str(blank)]})
        _, committed = _http_json(self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
                                  body={'name': 'R6FullTransBatch'})
        bid = committed['batch_id']
        sess = self.app.state.session
        sess.project['layout_engine_version'] = 86
        page0 = sess.project['submissions'][0]['pages'][0]
        sess.project['runs'].append({
            'submission': 0, 'revision': sess.project['revision'], 'coordinate_space': 'template',
            'pipeline_version': 121, 'review_pages': {'1': page0},
            'registrations': {'1': {'alignment_checked': True}},
            'results': [
                {'id': 'Q1', 'page': 1, 'verdict': 'incorrect', 'reviewed': True, 'auto_approved': True,
                 'transcription': 'B', 'reason': '学生选 B，参考选项 A', 'mark_box': [0.22, 0.11, 0.28, 0.15]},
                {'id': 'Q2', 'page': 1, 'verdict': 'incorrect', 'reviewed': True, 'auto_approved': True,
                 'transcription': 'aple', 'reason': '拼写错误', 'mark_box': [0.22, 0.31, 0.28, 0.35]},
            ],
            'auto_review_summary': {'attempted': 0, 'resolved': 0, 'remaining': 0},
        })
        proj_path = Path(self.tmp.name) / 'r6_trans_full.gradedesk.json'
        _http_json(self.base_url, '/api/projects/save', method='POST', token=self.token,
                   body={'path': str(proj_path)})

        # Teacher modifies ONLY transcription on Q1 ('A') and Q2 ('apple')
        _http_json(self.base_url, '/api/review/runs/0/items/Q1', method='PUT', token=self.token,
                   body={'transcription': 'A', 'action': 'transcribe'})
        _http_json(self.base_url, '/api/review/runs/0/items/Q2', method='PUT', token=self.token,
                   body={'transcription': 'apple', 'action': 'transcribe'})

        fake_conn = ({'provider': 'mock', 'url': 'https://mock.local/v1', 'model': 'm', 'key': 'k',
                      '_grading_mode': 'fast', 'timeout_seconds': 60, 'max_calls': 10, '_auto_max_calls': False,
                      'parallel_limit': 1, '_meter': {'calls': 0, 'tokens': 0}}, None, 'issues')
        # Full regrade with preserve_teacher=True where model returns 'D' on Q1 and 'orange' on Q2
        with patch('server.workflow_ops._build_grade_connections', return_value=fake_conn), \
             patch('server.workflow_ops.grade_with_review', return_value={
                 'coordinate_space': 'template',
                 'pipeline_version': 121,
                 'results': [
                     {'id': 'Q1', 'page': 1, 'verdict': 'incorrect', 'reviewed': False,
                      'transcription': 'D', 'reason': '学生选 D，参考选项 A', 'mark_box': [0.22, 0.11, 0.28, 0.15]},
                     {'id': 'Q2', 'page': 1, 'verdict': 'incorrect', 'reviewed': False,
                      'transcription': 'orange', 'reason': '写的是 orange', 'mark_box': [0.22, 0.31, 0.28, 0.35]},
                 ],
                 'auto_review_summary': {'attempted': 0, 'resolved': 0, 'remaining': 0},
             }):
            s_full, task = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST', token=self.token,
                                      body={'mode': 'fast', 'full': True, 'preserve_teacher': True})
            self.assertEqual(s_full, 200)
            snap = self._wait_task(task['id'])
            self.assertEqual(snap['result']['remaining'], 1)

        _http_json(self.base_url, '/api/projects/open', method='POST', token=self.token,
                   body={'path': str(proj_path)})
        by_id = {r['id']: r for r in sess.project['runs'][0]['results']}
        self.assertEqual(by_id['Q1']['transcription'], 'A')
        self.assertTrue(by_id['Q1'].get('teacher_transcription'))
        self.assertEqual(by_id['Q1']['verdict'], 'correct')
        self.assertIn('学生选 A', by_id['Q1']['reason'])

        self.assertEqual(by_id['Q2']['transcription'], 'apple')
        self.assertTrue(by_id['Q2'].get('teacher_transcription'))
        self.assertEqual(by_id['Q2']['verdict'], 'needs_review')

    def test_r6_drag_only_mark_keeps_new_verdict_and_manual_position(self):
        import fitz
        from unittest.mock import patch

        blank = self._make_blank_pdf('r6_drag_only.pdf', 1)
        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)]})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q1', 'page': 1, 'label': '1', 'type': '选择',
                         'prompt': '( ) 1. A. cat  B. dog', 'answer': 'A', 'rubric': '选 A 得满分，错选不得分。',
                         'write_box': [0.10, 0.10, 0.30, 0.16], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        _http_json(self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
                   body={'side': 'fronts', 'paths': [str(blank)]})
        _, committed = _http_json(self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
                                  body={'name': 'R6DragBatch'})
        bid = committed['batch_id']
        sess = self.app.state.session
        sess.project['layout_engine_version'] = 86
        page0 = sess.project['submissions'][0]['pages'][0]
        sess.project['runs'].append({
            'submission': 0, 'revision': sess.project['revision'], 'coordinate_space': 'template',
            'pipeline_version': 121, 'review_pages': {'1': page0},
            'registrations': {'1': {'alignment_checked': True}},
            'results': [{'id': 'Q1', 'page': 1, 'verdict': 'correct', 'reviewed': True, 'auto_approved': True,
                         'transcription': 'A', 'reason': '学生选 A，参考选项 A',
                         'mark_box': [0.22, 0.11, 0.28, 0.15]}],
            'auto_review_summary': {'attempted': 0, 'resolved': 0, 'remaining': 0},
        })
        proj_path = Path(self.tmp.name) / 'r6_drag_only.gradedesk.json'
        _http_json(self.base_url, '/api/projects/save', method='POST', token=self.token,
                   body={'path': str(proj_path)})

        # Move write_box and start regrade where new region reads 'B' (incorrect)
        _http_json(self.base_url, '/api/questions/Q1', method='PUT', token=self.token,
                   body={'write_box': [0.40, 0.50, 0.70, 0.58], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)

        started = threading.Event()
        release = threading.Event()

        def slow_grade(*_args, **_kwargs):
            started.set()
            release.wait(timeout=3)
            return {
                'coordinate_space': 'template',
                'pipeline_version': 121,
                'results': [{'id': 'Q1', 'page': 1, 'verdict': 'incorrect', 'reviewed': False,
                             'transcription': 'B', 'reason': '学生选 B，参考选项 A',
                             'mark_box': [0.42, 0.51, 0.48, 0.56]}],
                'auto_review_summary': {'attempted': 1, 'resolved': 1, 'remaining': 0},
            }

        fake_conn = ({'provider': 'mock', 'url': 'https://mock.local/v1', 'model': 'm', 'key': 'k',
                      '_grading_mode': 'fast', 'timeout_seconds': 60, 'max_calls': 10, '_auto_max_calls': False,
                      'parallel_limit': 1, '_meter': {'calls': 0, 'tokens': 0}}, None, 'issues')
        with patch('server.workflow_ops._build_grade_connections', return_value=fake_conn), \
             patch('server.workflow_ops.grade_with_review', side_effect=slow_grade):
            s_g, task = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST', token=self.token,
                                   body={'mode': 'fast'})
            self.assertEqual(s_g, 200)
            self.assertTrue(started.wait(timeout=3))

            # Exact frontend drag request (no verdict field!)
            s_drag, _ = _http_json(self.base_url, '/api/review/runs/0/items/Q1', method='PUT', token=self.token,
                                   body={'mark_box': [0.55, 0.66, 0.61, 0.70], 'confirm_position': True, 'action': 'drag'})
            self.assertEqual(s_drag, 200)
            release.set()
            snap = self._wait_task(task['id'])
            self.assertEqual(snap['result']['completed'], 1)
            self.assertEqual(snap['result']['remaining'], 0)

        _http_json(self.base_url, '/api/projects/open', method='POST', token=self.token,
                   body={'path': str(proj_path)})
        q1 = sess.project['runs'][0]['results'][0]
        self.assertEqual(q1['verdict'], 'incorrect')
        self.assertEqual(q1['transcription'], 'B')
        self.assertFalse(q1.get('teacher_verdict'))
        self.assertTrue(q1.get('manual_mark'))
        self.assertEqual(q1['mark_box'], [0.55, 0.66, 0.61, 0.7])

        # Verify actual exported PDF places mark at dragged coordinates [0.55..0.61, 0.66..0.70]
        out_dir = Path(self.tmp.name) / 'r6_drag_pdf'
        s_exp, exp = _http_json(self.base_url, '/api/print/face-pdf', method='POST', token=self.token,
                                body={'batch_id': bid, 'side': 1, 'action': 'export', 'folder': str(out_dir)})
        self.assertEqual(s_exp, 200)
        with fitz.open(exp['path']) as doc:
            page = doc[0]
            drawings = page.get_drawings()
            self.assertGreater(len(drawings), 0)
            union = drawings[0]['rect']
            for d in drawings[1:]:
                union |= d['rect']
            cx_norm = ((union.x0 + union.x1) / 2) / page.rect.width
            cy_norm = ((union.y0 + union.y1) / 2) / page.rect.height
            self.assertAlmostEqual(cx_norm, 0.58, delta=0.04)
            self.assertAlmostEqual(cy_norm, 0.68, delta=0.04)

        # Full regrade with preserve_teacher=True still allows new model verdict/reading while keeping dragged mark_box
        with patch('server.workflow_ops._build_grade_connections', return_value=fake_conn), \
             patch('server.workflow_ops.grade_with_review', return_value={
                 'coordinate_space': 'template',
                 'pipeline_version': 121,
                 'results': [{'id': 'Q1', 'page': 1, 'verdict': 'correct', 'reviewed': False,
                              'transcription': 'A', 'reason': '学生选 A，参考选项 A',
                              'mark_box': [0.42, 0.51, 0.48, 0.56]}],
                 'auto_review_summary': {'attempted': 0, 'resolved': 0, 'remaining': 0},
             }):
            s_full, task2 = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST', token=self.token,
                                       body={'mode': 'fast', 'full': True, 'preserve_teacher': True})
            self.assertEqual(s_full, 200)
            self._wait_task(task2['id'])

        _http_json(self.base_url, '/api/projects/open', method='POST', token=self.token,
                   body={'path': str(proj_path)})
        q1_after = sess.project['runs'][0]['results'][0]
        self.assertEqual(q1_after['verdict'], 'correct')
        self.assertEqual(q1_after['transcription'], 'A')
        self.assertFalse(q1_after.get('teacher_verdict'))
        self.assertTrue(q1_after.get('manual_mark'))
        self.assertEqual(q1_after['mark_box'], [0.55, 0.66, 0.61, 0.7])

    def test_r6_combined_verdict_transcription_and_mark_all_preserved(self):
        from unittest.mock import patch

        blank = self._make_blank_pdf('r6_combined_seq.pdf', 1)
        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)]})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q1', 'page': 1, 'label': '1', 'type': '选择',
                         'prompt': '( ) 1. A. cat  B. dog', 'answer': 'A', 'rubric': '选 A 得满分，错选不得分。',
                         'write_box': [0.10, 0.10, 0.30, 0.16], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        _http_json(self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
                   body={'side': 'fronts', 'paths': [str(blank)]})
        _, committed = _http_json(self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
                                  body={'name': 'R6CombinedBatch'})
        bid = committed['batch_id']
        sess = self.app.state.session
        sess.project['layout_engine_version'] = 86
        page0 = sess.project['submissions'][0]['pages'][0]
        sess.project['runs'].append({
            'submission': 0, 'revision': sess.project['revision'], 'coordinate_space': 'template',
            'pipeline_version': 121, 'review_pages': {'1': page0},
            'registrations': {'1': {'alignment_checked': True}},
            'results': [{'id': 'Q1', 'page': 1, 'verdict': 'correct', 'reviewed': True, 'auto_approved': True,
                         'transcription': 'A', 'mark_box': [0.22, 0.11, 0.28, 0.15]}],
            'auto_review_summary': {'attempted': 0, 'resolved': 0, 'remaining': 0},
        })
        proj_path = Path(self.tmp.name) / 'r6_combined_seq.gradedesk.json'
        _http_json(self.base_url, '/api/projects/save', method='POST', token=self.token,
                   body={'path': str(proj_path)})

        _http_json(self.base_url, '/api/questions/Q1', method='PUT', token=self.token,
                   body={'write_box': [0.45, 0.40, 0.72, 0.48], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)

        started = threading.Event()
        release = threading.Event()

        def slow_grade(*_args, **_kwargs):
            started.set()
            release.wait(timeout=3)
            return {
                'coordinate_space': 'template',
                'pipeline_version': 121,
                'results': [{'id': 'Q1', 'page': 1, 'verdict': 'correct', 'reviewed': False,
                             'transcription': 'A', 'reason': '学生选 A，参考选项 A',
                             'mark_box': [0.48, 0.41, 0.54, 0.46]}],
                'auto_review_summary': {'attempted': 1, 'resolved': 1, 'remaining': 0},
            }

        fake_conn = ({'provider': 'mock', 'url': 'https://mock.local/v1', 'model': 'm', 'key': 'k',
                      '_grading_mode': 'fast', 'timeout_seconds': 60, 'max_calls': 10, '_auto_max_calls': False,
                      'parallel_limit': 1, '_meter': {'calls': 0, 'tokens': 0}}, None, 'issues')
        with patch('server.workflow_ops._build_grade_connections', return_value=fake_conn), \
             patch('server.workflow_ops.grade_with_review', side_effect=slow_grade):
            s_g, task = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST', token=self.token,
                                   body={'mode': 'fast'})
            self.assertEqual(s_g, 200)
            self.assertTrue(started.wait(timeout=3))

            # Sequential UI operations: 1) drag mark, 2) save transcription, 3) set verdict
            _http_json(self.base_url, '/api/review/runs/0/items/Q1', method='PUT', token=self.token,
                       body={'mark_box': [0.60, 0.42, 0.66, 0.47], 'confirm_position': True, 'action': 'drag'})
            _http_json(self.base_url, '/api/review/runs/0/items/Q1', method='PUT', token=self.token,
                       body={'transcription': 'A与C均勾选', 'action': 'transcribe'})
            _http_json(self.base_url, '/api/review/runs/0/items/Q1', method='PUT', token=self.token,
                       body={'verdict': 'partial', 'is_blank': False, 'reviewed': True, 'action': 'partial'})
            release.set()
            snap = self._wait_task(task['id'])
            self.assertEqual(snap['result']['remaining'], 0)

        _http_json(self.base_url, '/api/projects/open', method='POST', token=self.token,
                   body={'path': str(proj_path)})
        q1 = sess.project['runs'][0]['results'][0]
        self.assertEqual(q1['verdict'], 'partial')
        self.assertTrue(q1.get('teacher_verdict'))
        self.assertEqual(q1['transcription'], 'A与C均勾选')
        self.assertTrue(q1.get('teacher_transcription'))
        self.assertEqual(q1['mark_box'], [0.6, 0.42, 0.66, 0.47])
        self.assertTrue(q1.get('manual_mark'))

        # Survives full regrade with preserve_teacher=True
        with patch('server.workflow_ops._build_grade_connections', return_value=fake_conn), \
             patch('server.workflow_ops.grade_with_review', return_value={
                 'coordinate_space': 'template',
                 'pipeline_version': 121,
                 'results': [{'id': 'Q1', 'page': 1, 'verdict': 'incorrect', 'reviewed': False,
                              'transcription': 'D', 'mark_box': [0.48, 0.41, 0.54, 0.46]}],
                 'auto_review_summary': {'attempted': 0, 'resolved': 0, 'remaining': 0},
             }):
            s_full, task2 = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST', token=self.token,
                                       body={'mode': 'fast', 'full': True, 'preserve_teacher': True})
            self.assertEqual(s_full, 200)
            self._wait_task(task2['id'])

        _http_json(self.base_url, '/api/projects/open', method='POST', token=self.token,
                   body={'path': str(proj_path)})
        q1_after = sess.project['runs'][0]['results'][0]
        self.assertEqual(q1_after['verdict'], 'partial')
        self.assertTrue(q1_after.get('teacher_verdict'))
        self.assertEqual(q1_after['transcription'], 'A与C均勾选')
        self.assertTrue(q1_after.get('teacher_transcription'))
        self.assertEqual(q1_after['mark_box'], [0.6, 0.42, 0.66, 0.47])
        self.assertTrue(q1_after.get('manual_mark'))

    def test_r6_sidecar_only_continuous_churn_returns_review_sidecar_conflict(self):
        from unittest.mock import patch
        from core.project_store import load_project as real_load_project, write_review_edits

        blank = self._make_blank_pdf('r6_sidecar_churn.pdf', 1)
        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)]})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q1', 'page': 1, 'label': '1', 'answer': 'ok', 'rubric': 'r',
                         'write_box': [0.2, 0.2, 0.5, 0.26], 'confirm': True})
        sess = self.app.state.session
        sess.project['runs'].append({
            'submission': 0, 'revision': sess.project['revision'], 'time': '2026-12-19 11:30:00',
            'model': 'm', 'coordinate_space': 'template',
            'results': [{'id': 'Q1', 'page': 1, 'verdict': 'correct', 'reviewed': True,
                         'mark_box': [0.2, 0.2, 0.3, 0.25]}],
        })
        proj_path = Path(self.tmp.name) / 'r6_sidecar_churn.gradedesk.json'
        _http_json(self.base_url, '/api/projects/save', method='POST', token=self.token,
                   body={'path': str(proj_path)})
        sidecar_path = proj_path.with_name(proj_path.name + '.review.json')
        disk_proj = real_load_project(proj_path)
        write_review_edits(proj_path, disk_proj, disk_proj['runs'][0],
                           [{'id': 'Q1', 'page': 1, 'verdict': 'incorrect', 'reviewed': True,
                             'teacher_verdict': True, 'mark_box': [0.2, 0.2, 0.3, 0.25]}])

        # Mode A: main file never changes, only .review.json updates during each load_project attempt
        attempts = {'n': 0}

        def churn_sidecar(target, **kwargs):
            attempts['n'] += 1
            res = real_load_project(target, **kwargs)
            fresh = real_load_project(proj_path)
            write_review_edits(
                proj_path, fresh, fresh['runs'][0],
                [{'id': 'Q1', 'page': 1, 'verdict': 'incorrect', 'reviewed': True,
                  'teacher_verdict': True, 'transcription': f'edit-{attempts["n"]}',
                  'mark_box': [0.2, 0.2, 0.3, 0.25]}],
            )
            return res

        with patch('server.session.load_project', side_effect=churn_sidecar):
            s_a, body_a = _http_json(self.base_url, '/api/projects/open', method='POST', token=self.token,
                                     body={'path': str(proj_path)})
        self.assertEqual(attempts['n'], 3)
        self.assertEqual(s_a, 409)
        self.assertEqual(body_a.get('code'), 'review_sidecar_conflict')
        self.assertTrue(sidecar_path.is_file())

        # Mode B: .review.json changes mid-digest inside review_sidecar_signature
        sidecar_calls = {'n': 0}

        def digest_churn(_path):
            sidecar_calls['n'] += 1
            raise OSError('待合并的批注记录（.review.json）正在更新，请稍后重试。')

        with patch('server.session.review_sidecar_signature', side_effect=digest_churn):
            s_b, body_b = _http_json(self.base_url, '/api/projects/open', method='POST', token=self.token,
                                     body={'path': str(proj_path)})
        self.assertEqual(sidecar_calls['n'], 3)
        self.assertEqual(s_b, 409)
        self.assertEqual(body_b.get('code'), 'review_sidecar_conflict')
        self.assertTrue(sidecar_path.is_file())

    def test_r7_confirm_position_preserves_mark_box_in_pdf_and_full_regrade(self):
        from unittest.mock import patch
        from core.batching import print_plan

        blank = self._make_blank_pdf('r7_confirm_pos.pdf', 1)
        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)]})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q1', 'page': 1, 'label': '1', 'type': '选择',
                         'prompt': '( ) 1. A. cat  B. dog', 'answer': 'A', 'rubric': '选 A 得满分，错选不得分。',
                         'write_box': [0.16, 0.20, 0.24, 0.24], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        _http_json(self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
                   body={'side': 'fronts', 'paths': [str(blank)]})
        _, committed = _http_json(self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
                                  body={'name': 'R7PosBatch'})
        bid = committed['batch_id']
        sess = self.app.state.session
        sess.project['layout_engine_version'] = 86
        page0 = sess.project['submissions'][0]['pages'][0]
        target_box = [0.165, 0.205, 0.19, 0.235]
        sess.project['runs'].append({
            'submission': 0, 'revision': sess.project['revision'], 'coordinate_space': 'template',
            'pipeline_version': 121, 'review_pages': {'1': page0},
            'registrations': {'1': {'alignment_checked': True}},
            'results': [{'id': 'Q1', 'page': 1, 'verdict': 'incorrect', 'reviewed': False,
                         'geometry_review': True, 'transcription': 'B', 'reason': '学生选 B，参考选项 A',
                         'mark_box': target_box[:], 'corner_target': [0.10, 0.10, 0.18, 0.14]}],
            'auto_review_summary': {'attempted': 0, 'resolved': 0, 'remaining': 1},
        })

        # Click "确认当前批注位置" (no mark_box or verdict in payload)
        s_pos, _ = _http_json(self.base_url, '/api/review/runs/0/items/Q1', method='PUT', token=self.token,
                              body={'confirm_position': True, 'action': 'position'})
        self.assertEqual(s_pos, 200)
        q1 = sess.project['runs'][0]['results'][0]
        self.assertTrue(q1.get('manual_mark'))
        self.assertFalse(q1.get('teacher_verdict'))
        self.assertNotIn('corner_target', q1)

        # Print plan / corner_marks must preserve exact confirmed mark_box (not expand to [0.16, 0.20, 0.24, 0.24])
        plans = print_plan(sess.project, bid, 1, require_calibration=False)
        self.assertEqual(plans[0]['rows'][0]['mark_box'], target_box)

        # Full regrade with preserve_teacher=True updates verdict while preserving confirmed mark_box
        fake_conn = ({'provider': 'mock', 'url': 'https://mock.local/v1', 'model': 'm', 'key': 'k',
                      '_grading_mode': 'fast', 'timeout_seconds': 60, 'max_calls': 10, '_auto_max_calls': False,
                      'parallel_limit': 1, '_meter': {'calls': 0, 'tokens': 0}}, None, 'issues')
        with patch('server.workflow_ops._build_grade_connections', return_value=fake_conn), \
             patch('server.workflow_ops.grade_with_review', return_value={
                 'coordinate_space': 'template',
                 'pipeline_version': 121,
                 'results': [{'id': 'Q1', 'page': 1, 'verdict': 'correct', 'reviewed': False,
                              'transcription': 'A', 'reason': '学生选 A，参考选项 A',
                              'mark_box': [0.20, 0.21, 0.23, 0.235]}],
                 'auto_review_summary': {'attempted': 0, 'resolved': 0, 'remaining': 0},
             }):
            s_full, task = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST', token=self.token,
                                      body={'mode': 'fast', 'full': True, 'preserve_teacher': True})
            self.assertEqual(s_full, 200)
            self._wait_task(task['id'])

        q1_after = sess.project['runs'][0]['results'][0]
        self.assertEqual(q1_after['verdict'], 'correct')
        self.assertFalse(q1_after.get('teacher_verdict'))
        self.assertEqual(q1_after['mark_box'], target_box)

    def test_ai_hub_multivendor_4stage_routing_and_persistence(self):
        from server.workflow_ops import _answer_config, _build_grade_connections

        s_info, info = _http_json(self.base_url, '/api/system/info', token=self.token)
        self.assertEqual(s_info, 200)
        catalog_ids = {c['id'] for c in info['provider_catalog']}
        self.assertTrue({'dashscope', 'volcengine', 'siliconflow', 'deepseek', 'openrouter',
                         'gemini', 'anthropic', 'openai', 'ollama', 'lmstudio', 'custom'}.issubset(catalog_ids))
        self.assertEqual([p['id'] for p in info['routing_presets']],
                         ['smart_tier', 'cross_family', 'single_direct', 'custom_stages'])
        self.assertEqual([st['id'] for st in info['stage_specs']],
                         ['analyze', 'primary', 'review', 'judge'])

        _, initial = _http_json(self.base_url, '/api/settings/models', token=self.token)
        hub = initial['hub']
        hub['enabled'] = True
        hub['preset'] = 'custom_stages'
        hub['active_vendor'] = 'dashscope'
        hub['vendors']['dashscope']['key'] = 'sk-ds-primary'
        hub['vendors']['dashscope']['model'] = 'qwen3.8-flash'
        hub['vendors']['gemini']['key'] = 'AIza-gemini-review'
        hub['vendors']['gemini']['model'] = 'gemini-3.5-flash'
        hub['vendors']['deepseek']['key'] = 'sk-deepseek-judge'
        hub['vendors']['deepseek']['model'] = 'deepseek-v4-pro'
        hub['stages'] = {
            'analyze': {'vendor': 'gemini', 'model': 'gemini-3.8-flash', 'thinking': 'low'},
            'primary': {'vendor': 'dashscope', 'model': 'qwen3.8-flash', 'thinking': 'off'},
            'review': {'vendor': 'gemini', 'model': 'gemini-3.5-flash', 'thinking': 'off'},
            'judge': {'vendor': 'deepseek', 'model': 'deepseek-v4-pro', 'thinking': 'low'},
        }

        s_put, saved = _http_json(
            self.base_url, '/api/settings/models', method='PUT', token=self.token,
            body={'fields': initial['fields'], 'hub': hub},
        )
        self.assertEqual(s_put, 200)
        self.assertTrue(saved['configured'])
        # Verify fresh WorkspaceSession decrypts and reloads full 14-vendor hub from OS Keychain
        from server.session import WorkspaceSession
        reloaded_sess = WorkspaceSession(data_dir=self.data_dir)
        reloaded_hub = reloaded_sess.get_model_settings()['hub']
        self.assertEqual(reloaded_hub['vendors']['gemini']['key'], 'AIza-gemini-review')
        self.assertEqual(reloaded_hub['vendors']['deepseek']['key'], 'sk-deepseek-judge')
        self.assertEqual(reloaded_hub['stages']['judge']['vendor'], 'deepseek')
        summary = saved['route_summary']
        self.assertTrue(summary['configured'])
        self.assertTrue(summary['heterogeneous'])
        self.assertFalse(summary['local_only'])
        self.assertEqual(summary['analyze_label'], 'Gemini · gemini-3.8-flash')
        self.assertIn('百炼 Qwen · qwen3.8-flash', summary['fast_label'])
        self.assertIn('Gemini · gemini-3.5-flash', summary['fast_label'])
        self.assertIn('判分 DeepSeek · deepseek-v4-pro', summary['fast_label'])

        sess = self.app.state.session
        ans_cfg = _answer_config(sess)
        self.assertEqual(ans_cfg['protocol'], 'gemini')
        self.assertEqual(ans_cfg['model'], 'gemini-3.8-flash')
        self.assertEqual(ans_cfg['thinking_mode'], 'low')

        fast_grader, fast_rev, fast_scope = _build_grade_connections(sess, 'fast')
        self.assertEqual(fast_scope, 'issues')
        self.assertEqual(fast_grader['protocol'], 'openai')
        self.assertEqual(fast_grader['model'], 'qwen3.8-flash')
        self.assertEqual(fast_rev['protocol'], 'gemini')
        self.assertEqual(fast_rev['model'], 'gemini-3.5-flash')
        self.assertEqual(fast_grader['_text_grader']['model'], 'deepseek-v4-pro')

        # Precise mode: pure-text deepseek-v4-pro is wired ONLY to _text_grader, never as visual _tie_breaker
        prec_grader, prec_rev, prec_scope = _build_grade_connections(sess, 'precise')
        self.assertEqual(prec_scope, 'all')
        self.assertEqual(prec_rev['model'], 'gemini-3.5-flash')
        self.assertEqual(prec_grader['_text_grader']['model'], 'deepseek-v4-pro')
        self.assertIsNone(prec_grader.get('_tie_breaker'))

        # Reject non-vision model mistakenly assigned to Stage 2 primary
        bad_hub = json.loads(json.dumps(hub))
        bad_hub['stages']['primary'] = {'vendor': 'deepseek', 'model': 'deepseek-v4-pro', 'thinking': 'off'}
        _, bad_saved = _http_json(
            self.base_url, '/api/settings/models', method='PUT', token=self.token,
            body={'fields': initial['fields'], 'hub': bad_hub},
        )
        self.assertFalse(bad_saved['configured'])
        with self.assertRaises(ValueError):
            _build_grade_connections(sess, 'fast')

        # Clearing DashScope key must truly clear it (no resurrection from legacy mode_flash_key)
        cleared_hub = json.loads(json.dumps(hub))
        cleared_hub['vendors']['dashscope']['key'] = ''
        _, cleared_res = _http_json(
            self.base_url, '/api/settings/models', method='PUT', token=self.token,
            body={'fields': saved['fields'], 'hub': cleared_hub},
        )
        self.assertEqual(cleared_res['hub']['vendors']['dashscope']['key'], '')
        self.assertEqual(cleared_res['fields']['mode_flash_key'], '')

    def test_ai_hub_native_gemini_and_anthropic_protocols_and_text_grader(self):
        import io
        from unittest.mock import patch
        from PIL import Image
        import numpy as np
        from core.engine import call_model, grade
        from core.geometry import encode

        sample_page = encode(np.asarray(Image.new('RGB', (80, 40), 'white')), 'crop.png')
        captured_reqs = []

        class _FakeResp:
            def __init__(self, payload: dict):
                self._raw = json.dumps(payload).encode('utf-8')
                self.status = 200
                self.headers = {'Content-Type': 'application/json', 'x-request-id': 'req-mock-1'}

            def read(self):
                return self._raw

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        class _FakeOpener:
            def open(self, req, timeout=None):
                body = json.loads(req.data.decode('utf-8')) if req.data else {}
                hdrs = {k.lower(): v for k, v in req.header_items()}
                captured_reqs.append({'url': req.full_url, 'headers': hdrs, 'body': body})
                if ':generateContent' in req.full_url:
                    return _FakeResp({
                        'responseId': 'gem-1',
                        'candidates': [{
                            'finishReason': 'STOP',
                            'content': {'parts': [
                                {'thought': True, 'text': 'internal reasoning'},
                                {'text': '{"items":[{"id":"Q1","transcription":"hello","is_blank":false,"uncertain":false,"teacher_marks":"","note":""}]}'},
                            ]},
                        }],
                        'usageMetadata': {'promptTokenCount': 120, 'candidatesTokenCount': 30, 'totalTokenCount': 150},
                    })
                if req.full_url.endswith('/messages'):
                    return _FakeResp({
                        'id': 'msg-claude-1',
                        'stop_reason': 'end_turn',
                        'content': [
                            {'type': 'thinking', 'thinking': 'rubric check'},
                            {'type': 'text', 'text': '{"items":[{"id":"Q1","verdict":"correct","confidence":"high","reason":"拼写与语义完全正确"}]}'},
                        ],
                        'usage': {'input_tokens': 90, 'output_tokens': 25},
                    })
                raise AssertionError(f'Unexpected URL: {req.full_url}')

        with patch('urllib.request.build_opener', return_value=_FakeOpener()):
            # 1) Gemini native vision transcription + Stage 4 Anthropic native pure-text grading inside engine.grade()
            gem_primary = {
                'provider': 'Google Gemini',
                'protocol': 'gemini',
                'url': 'https://generativelanguage.googleapis.com/v1beta',
                'model': 'gemini-2.5-flash',
                'key': 'AIza-secret-1',
                'thinking_mode': 'off',
                'stream': False,
                'max_calls': 10,
                'token_stop': 50000,
                '_meter': {'calls': 0, 'tokens': 0},
                '_text_grader': {
                    'provider': 'Anthropic Claude',
                    'protocol': 'anthropic',
                    'url': 'https://api.anthropic.com/v1',
                    'model': 'claude-sonnet-4-20250514',
                    'key': 'sk-ant-secret-2',
                    'thinking_mode': 'low',
                    'stream': False,
                },
            }
            questions = [{
                'id': 'Q1', 'page': 1, 'label': '1', 'type': '填空',
                'prompt': 'Translate 你好', 'answer': 'hello', 'rubric': '写 hello 给满分',
                'mark_x': 0.3, 'mark_y': 0.3, 'write_box': [0.2, 0.2, 0.5, 0.28],
            }]
            records = []
            results = grade(gem_primary, questions, [sample_page], record_callback=records.append)

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]['transcription'], 'hello')
        self.assertEqual(results[0]['verdict'], 'correct')
        self.assertEqual(len(captured_reqs), 2)

        # Verify Gemini Native wire format
        gem_req = captured_reqs[0]
        self.assertEqual(
            gem_req['url'],
            'https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent',
        )
        self.assertEqual(gem_req['headers'].get('x-goog-api-key'), 'AIza-secret-1')
        self.assertNotIn('authorization', gem_req['headers'])
        self.assertEqual(gem_req['body']['generationConfig']['responseMimeType'], 'application/json')
        self.assertEqual(gem_req['body']['generationConfig']['thinkingConfig']['thinkingBudget'], 0)
        self.assertTrue(any('inlineData' in pt for pt in gem_req['body']['contents'][0]['parts']))

        # Verify Anthropic Native wire format (used for Stage 4 pure-text GRADE_PROMPT)
        ant_req = captured_reqs[1]
        self.assertEqual(ant_req['url'], 'https://api.anthropic.com/v1/messages')
        self.assertEqual(ant_req['headers'].get('x-api-key'), 'sk-ant-secret-2')
        self.assertEqual(ant_req['headers'].get('anthropic-version'), '2023-06-01')
        self.assertEqual(ant_req['body']['thinking'], {'type': 'enabled', 'budget_tokens': 1024})
        self.assertEqual(records[0]['usage']['total_tokens'], 150)
        self.assertEqual(records[1]['usage']['total_tokens'], 115)
        self.assertEqual(gem_primary['_meter']['tokens'], 265)

    def test_ai_hub_local_loopback_keyless_ollama_and_security_guards(self):
        from core.dual_review import validate_connection

        # Loopback HTTP without API key is allowed when allow_empty_key=True
        validate_connection(
            {'url': 'http://127.0.0.1:11434/v1', 'model': 'qwen2.5vl:7b', 'key': '', 'allow_empty_key': True},
            '本地 Ollama',
        )
        # Non-loopback plain HTTP must still be blocked
        with self.assertRaises(ValueError):
            validate_connection(
                {'url': 'http://evil.example.com/v1', 'model': 'qwen2.5vl:7b', 'key': 'sk-1', 'allow_empty_key': True},
                '远程明文接口',
            )
        # Remote HTTPS without key must still be blocked
        with self.assertRaises(ValueError):
            validate_connection(
                {'url': 'https://api.openai.com/v1', 'model': 'gpt-4.1-mini', 'key': '', 'allow_empty_key': True},
                '远程无密钥接口',
            )

        # Save keyless Ollama single_direct profile and verify route_summary.local_only == True
        _, initial = _http_json(self.base_url, '/api/settings/models', token=self.token)
        hub = initial['hub']
        hub['enabled'] = True
        hub['active_vendor'] = 'ollama'
        hub['preset'] = 'single_direct'
        hub['vendors']['ollama']['enabled'] = True
        hub['vendors']['ollama']['url'] = 'http://127.0.0.1:11434/v1'
        hub['vendors']['ollama']['key'] = ''
        hub['vendors']['ollama']['model'] = 'qwen2.5vl:7b'
        s_put, saved = _http_json(
            self.base_url, '/api/settings/models', method='PUT', token=self.token,
            body={'fields': initial['fields'], 'hub': hub},
        )
        self.assertEqual(s_put, 200)
        self.assertTrue(saved['configured'])
        from server.session import WorkspaceSession
        reloaded_sess = WorkspaceSession(data_dir=self.data_dir)
        self.assertEqual(reloaded_sess.get_model_settings()['hub']['active_vendor'], 'ollama')
        self.assertTrue(reloaded_sess.model_is_configured())
        self.assertTrue(saved['route_summary']['local_only'])
        self.assertFalse(saved['route_summary']['heterogeneous'])

    def test_ai_hub_live_discover_and_probe_endpoints_loopback(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from unittest.mock import patch

        seen_headers = []

        class _MockLoopbackVendor(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                return

            def do_GET(self):
                seen_headers.append(dict(self.headers))
                if self.path == '/v1/models':
                    body = json.dumps({
                        'object': 'list',
                        'data': [{'id': 'qwen2.5vl:7b'}, {'id': 'deepseek-r1:14b'}],
                    }).encode('utf-8')
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_error(404)

            def do_POST(self):
                seen_headers.append(dict(self.headers))
                length = int(self.headers.get('Content-Length') or 0)
                payload = json.loads(self.rfile.read(length).decode('utf-8'))
                raw_text = json.dumps(payload)
                if 'image_url' in raw_text:
                    reply = '{"digits": "58241"}'
                else:
                    reply = '{"sum": 42}'
                resp = json.dumps({
                    'id': 'chatcmpl-local',
                    'choices': [{'finish_reason': 'stop', 'message': {'role': 'assistant', 'content': reply}}],
                    'usage': {'prompt_tokens': 12, 'completion_tokens': 6, 'total_tokens': 18},
                }).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)

        mock_srv = ThreadingHTTPServer(('127.0.0.1', 0), _MockLoopbackVendor)
        mock_thread = threading.Thread(target=mock_srv.serve_forever, daemon=True)
        mock_thread.start()
        mock_url = f'http://127.0.0.1:{mock_srv.server_address[1]}/v1'
        try:
            # 1) Model discovery without API key on loopback Ollama
            s_disc, disc = _http_json(
                self.base_url, '/api/settings/models/discover', method='POST', token=self.token,
                body={'vendor_id': 'ollama', 'url': mock_url, 'key': '', 'protocol': 'openai'},
            )
            self.assertEqual(s_disc, 200)
            self.assertTrue(disc['ok'])
            self.assertEqual(disc['models'], ['qwen2.5vl:7b', 'deepseek-r1:14b'])

            # 2) Vision 5-digit OCR self-test
            with patch('secrets.randbelow', return_value=48241):
                s_vis, vis = _http_json(
                    self.base_url, '/api/settings/models/probe', method='POST', token=self.token,
                    body={'vendor_id': 'ollama', 'url': mock_url, 'key': '', 'model': 'qwen2.5vl:7b'},
                )
            self.assertEqual(s_vis, 200)
            self.assertTrue(vis['ok'])
            self.assertTrue(vis['vision_tested'])
            self.assertIn('连接和读图正常', vis['message'])

            # 3) Pure-text JSON probe (e.g. DeepSeek-V3 on local gateway)
            s_txt, txt = _http_json(
                self.base_url, '/api/settings/models/probe', method='POST', token=self.token,
                body={'vendor_id': 'lmstudio', 'url': mock_url, 'key': '', 'model': 'deepseek-chat'},
            )
            self.assertEqual(s_txt, 200)
            self.assertTrue(txt['ok'])
            self.assertFalse(txt['vision_tested'])
            self.assertIn('纯文本 JSON 判分连接正常', txt['message'])
            # Keyless loopback requests must not send empty "Authorization: Bearer " headers
            self.assertTrue(all('Authorization' not in h for h in seen_headers))
        finally:
            mock_srv.shutdown()
            mock_srv.server_close()

    def test_audit_p0_1_offline_analyze_never_sends_public_dashscope_requests(self):
        from unittest.mock import patch
        from urllib.parse import urlsplit

        blank = self._make_blank_pdf('p0_1_offline_blank.pdf', 1)
        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)]})

        requested_urls = []

        class _FakeResp:
            def __init__(self):
                payload = {
                    'id': 'cmpl-1',
                    'choices': [{
                        'finish_reason': 'stop',
                        'message': {
                            'role': 'assistant',
                            'content': json.dumps({
                                'notes': 'ok',
                                'questions': [{
                                    'id': 'P1-Q1-1', 'group': '一', 'page': 1, 'label': '1',
                                    'type': '填空', 'prompt': 'Hello ___', 'answer': 'world',
                                    'rubric': '写 world 得满分', 'needs_context': False, 'context_note': '',
                                    'bbox': [0.15, 0.20, 0.55, 0.26], 'number_bbox': [0.10, 0.20, 0.14, 0.24],
                                    'mark_x': 0.60, 'mark_y': 0.23,
                                }],
                            }),
                        },
                    }],
                    'usage': {'prompt_tokens': 20, 'completion_tokens': 20, 'total_tokens': 40},
                }
                self._raw = json.dumps(payload).encode('utf-8')
                self.status = 200
                self.headers = {'Content-Type': 'application/json'}

            def read(self):
                return self._raw

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        class _InterceptOpener:
            def open(self, req, timeout=None):
                requested_urls.append(req.full_url)
                return _FakeResp()

        # Case 1: DashScope vendor modified to local loopback URL -> local_only=True & 100% loopback requests
        _, initial = _http_json(self.base_url, '/api/settings/models', token=self.token)
        hub = initial['hub']
        hub['enabled'] = True
        hub['active_vendor'] = 'dashscope'
        hub['preset'] = 'single_direct'
        hub['vendors']['dashscope']['url'] = 'http://127.0.0.1:18123/v1'
        hub['vendors']['dashscope']['key'] = 'local-token'
        hub['vendors']['dashscope']['model'] = 'qwen2.5vl:7b'
        s_put, saved = _http_json(
            self.base_url, '/api/settings/models', method='PUT', token=self.token,
            body={'fields': initial['fields'], 'hub': hub},
        )
        self.assertEqual(s_put, 200)
        self.assertTrue(saved['route_summary']['local_only'])

        with patch('urllib.request.build_opener', return_value=_InterceptOpener()):
            s_an, task = _http_json(self.base_url, '/api/setup/analyze', method='POST', token=self.token, body={})
            self.assertEqual(s_an, 200)
            snap = self._wait_task(task['id'])
            self.assertEqual(snap['status'], 'done', msg=str(snap))

        self.assertGreaterEqual(len(requested_urls), 1)
        self.assertTrue(
            all(urlsplit(u).hostname == '127.0.0.1' for u in requested_urls),
            msg=f'Leaked non-loopback URLs: {requested_urls}',
        )

        # Case 2: DashScope vendor modified to school private gateway -> 0 requests to dashscope.aliyuncs.com
        requested_urls.clear()
        hub['vendors']['dashscope']['url'] = 'https://gateway.school.invalid/v1'
        _, saved_gw = _http_json(
            self.base_url, '/api/settings/models', method='PUT', token=self.token,
            body={'fields': initial['fields'], 'hub': hub},
        )
        self.assertFalse(saved_gw['route_summary']['local_only'])
        with patch('urllib.request.build_opener', return_value=_InterceptOpener()):
            s_an2, task2 = _http_json(self.base_url, '/api/setup/analyze', method='POST', token=self.token, body={})
            self.assertEqual(s_an2, 200)
            snap2 = self._wait_task(task2['id'])
            self.assertEqual(snap2['status'], 'done', msg=str(snap2))

        self.assertGreaterEqual(len(requested_urls), 1)
        self.assertTrue(
            all(urlsplit(u).hostname == 'gateway.school.invalid' for u in requested_urls),
            msg=f'Leaked DashScope public URLs: {requested_urls}',
        )

    def test_audit_p0_2_precise_opposite_answers_budget_and_missing_review_block_pdf(self):
        from unittest.mock import patch
        import fitz

        blank = self._make_blank_pdf('p0_2_blank.pdf', 1)
        # Create student sheet sharing the template's printed header + dark handwriting strokes inside write_box
        student_pdf = Path(self.tmp.name) / 'p0_2_student.pdf'
        doc = fitz.open(blank)
        pg = doc[0]
        pg.insert_text((130, 195), 'It saves water', fontsize=15, color=(0, 0, 0))
        doc.save(student_pdf)
        doc.close()

        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)], 'physical': True})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q1', 'page': 1, 'label': '1', 'type': '开放问答',
                         'prompt': 'Why turn off the tap?', 'answer': 'It saves water.',
                         'rubric': '答出节约用水得满分，答浪费水判错。',
                         'write_box': [0.18, 0.20, 0.65, 0.28], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        _http_json(self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
                   body={'side': 'fronts', 'paths': [str(student_pdf)]})
        _, committed = _http_json(self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
                                  body={'name': 'P02Batch'})
        bid = committed['batch_id']

        _, initial = _http_json(self.base_url, '/api/settings/models', token=self.token)
        hub = initial['hub']
        hub['enabled'] = True
        hub['preset'] = 'cross_family'
        hub['active_vendor'] = 'gemini'
        hub['secondary_vendor'] = 'openai'
        hub['vendors']['gemini']['key'] = 'AIza-gem-p02'
        hub['vendors']['gemini']['model'] = 'gemini-3.5-flash'
        hub['vendors']['openai']['key'] = 'sk-oai-p02'
        hub['vendors']['openai']['model'] = 'gpt-6-luna'
        _http_json(self.base_url, '/api/settings/models', method='PUT', token=self.token,
                   body={'fields': initial['fields'], 'hub': hub})

        def opposite_transport(cfg, prompt, pages):
            is_gem = 'gemini' in cfg['model']
            if pages:
                txt = 'It saves water' if is_gem else 'It wastes water'
                out = json.dumps({'items': [{
                    'id': 'Q1', 'transcription': txt, 'is_blank': False, 'uncertain': False,
                    'answer_bbox': [0.20, 0.21, 0.48, 0.26], 'number_bbox': [0.14, 0.21, 0.17, 0.25],
                    'teacher_marks': '', 'note': '',
                }]})
            else:
                verdict = 'incorrect' if 'It wastes water' in prompt else 'correct'
                out = json.dumps({'items': [{
                    'id': 'Q1', 'verdict': verdict, 'confidence': 'high',
                    'reason': '节约用水正确' if verdict == 'correct' else '含义相反',
                }]})
            return out, {'http_status': 200, 'finish_reason': 'stop', 'usage': {'total_tokens': 25}, 'seconds': 0.05}

        sess = self.app.state.session
        sub_page = sess.project['submissions'][0]['pages'][0]
        fake_aligned = {1: (sub_page, {'alignment_checked': True})}
        fake_ink = {'Q1': {'ink_state': 'ink', 'ink_bbox': [0.20, 0.21, 0.48, 0.26]}}
        out_dir = Path(self.tmp.name) / 'p0_2_out'

        # 1) Default automatic call budget: must allow >=4 calls, detect conflict, and BLOCK PDF export!
        with patch('core.scan_alignment.prepare_submission', return_value=fake_aligned), \
             patch('core.ink.analyze_ink', return_value=fake_ink), \
             patch('core.engine._call_model_network', side_effect=opposite_transport):
            s_g1, t1 = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST', token=self.token,
                                  body={'mode': 'precise'})
            self.assertEqual(s_g1, 200)
            snap1 = self._wait_task(t1['id'])
            self.assertEqual(snap1['status'], 'done', msg=str(snap1))
            self.assertEqual(snap1['result']['failures'], [])

        run1 = sess.project['runs'][0]
        self.assertEqual(run1['dual_review']['items']['Q1']['state'], 'conflict')
        self.assertEqual(run1['results'][0]['verdict'], 'needs_review')
        self.assertFalse(run1['results'][0].get('auto_approved'))
        self.assertEqual(snap1['result']['remaining'], 1)
        s_pdf1, _ = _http_json(self.base_url, '/api/print/face-pdf', method='POST', token=self.token,
                               body={'batch_id': bid, 'side': 1, 'action': 'export', 'folder': str(out_dir)})
        self.assertEqual(s_pdf1, 400)

        # 2) Forced tight budget (call_limit='3') causing dual_review state='missing': MUST STILL BLOCK auto-approve & PDF!
        tight_fields = {**initial['fields'], 'call_limit': '3'}
        _http_json(self.base_url, '/api/settings/models', method='PUT', token=self.token,
                   body={'fields': tight_fields, 'hub': hub})

        with patch('core.scan_alignment.prepare_submission', return_value=fake_aligned), \
             patch('core.ink.analyze_ink', return_value=fake_ink), \
             patch('core.engine._call_model_network', side_effect=opposite_transport):
            s_g2, t2 = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST', token=self.token,
                                  body={'mode': 'precise', 'full': True})
            self.assertEqual(s_g2, 200)
            snap2 = self._wait_task(t2['id'])
            self.assertEqual(snap2['status'], 'done', msg=str(snap2))
            self.assertEqual(snap2['result']['failures'], [])

        run2 = sess.project['runs'][0]
        self.assertEqual(run2['dual_review']['items']['Q1']['state'], 'missing')
        self.assertEqual(run2['auto_review_summary']['unavailable'], 1)
        self.assertEqual(run2['results'][0]['verdict'], 'needs_review')
        self.assertFalse(run2['results'][0].get('reviewed'))
        self.assertFalse(run2['results'][0].get('auto_approved'))
        self.assertEqual(snap2['result']['remaining'], 1)
        s_pdf2, _ = _http_json(self.base_url, '/api/print/face-pdf', method='POST', token=self.token,
                               body={'batch_id': bid, 'side': 1, 'action': 'export', 'folder': str(out_dir)})
        self.assertEqual(s_pdf2, 400)

    def test_audit_p1_1_single_direct_and_disabled_review_make_no_extra_review_calls(self):
        from unittest.mock import patch
        import fitz

        blank = self._make_blank_pdf('p1_1_blank.pdf', 1)
        student_pdf = Path(self.tmp.name) / 'p1_1_student.pdf'
        doc = fitz.open(blank)
        pg = doc[0]
        # Draw ambiguous overlapping strokes inside choice write_box so offline RapidOCR hands off to online primary reader
        pg.draw_line((118, 182), (132, 198), color=(0, 0, 0), width=2.2)
        pg.draw_line((132, 182), (118, 198), color=(0, 0, 0), width=2.2)
        pg.draw_oval((116, 180, 135, 200), color=(0, 0, 0), width=1.8)
        doc.save(student_pdf)
        doc.close()

        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)], 'physical': True})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q1', 'page': 1, 'label': '1', 'type': '选择',
                         'prompt': '( ) 1. A. cat  B. dog', 'answer': 'A', 'rubric': '选 A 得满分',
                         'write_box': [0.18, 0.20, 0.28, 0.26], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        _http_json(self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
                   body={'side': 'fronts', 'paths': [str(student_pdf)]})
        _, committed = _http_json(self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
                                  body={'name': 'P11DirectBatch'})
        bid = committed['batch_id']

        sub_page = self.app.state.session.project['submissions'][0]['pages'][0]
        fake_aligned = {1: (sub_page, {'alignment_checked': True})}
        fake_ink = {'Q1': {'ink_state': 'ink', 'ink_bbox': [0.19, 0.21, 0.25, 0.25]}}
        _, initial = _http_json(self.base_url, '/api/settings/models', token=self.token)

        for preset_kind in ('single_direct', 'custom_disabled'):
            for mode in ('fast', 'precise'):
                hub = json.loads(json.dumps(initial['hub']))
                hub['enabled'] = True
                hub['active_vendor'] = 'gemini'
                hub['vendors']['gemini']['key'] = 'AIza-direct-1'
                hub['vendors']['gemini']['model'] = 'gemini-3.5-flash'
                if preset_kind == 'single_direct':
                    hub['preset'] = 'single_direct'
                else:
                    hub['preset'] = 'custom_stages'
                    hub['stages']['review'] = {'vendor': 'disabled', 'model': '', 'thinking': 'off'}
                _http_json(self.base_url, '/api/settings/models', method='PUT', token=self.token,
                           body={'fields': initial['fields'], 'hub': hub})

                calls = []

                def uncertain_transport(cfg, prompt, pages):
                    calls.append((cfg['model'], bool(pages)))
                    out = json.dumps({'items': [{
                        'id': 'Q1', 'transcription': 'A?', 'is_blank': False, 'uncertain': True,
                        'answer_bbox': [0.19, 0.21, 0.25, 0.25], 'number_bbox': [0.14, 0.21, 0.17, 0.25],
                        'teacher_marks': '', 'note': '字迹模糊',
                    }]})
                    return out, {'http_status': 200, 'finish_reason': 'stop', 'usage': {'total_tokens': 15}, 'seconds': 0.02}

                with patch('core.scan_alignment.prepare_submission', return_value=fake_aligned), \
                     patch('core.ink.analyze_ink', return_value=fake_ink), \
                     patch('core.local_choice.local_choice', return_value=None), \
                     patch('core.engine._call_model_network', side_effect=uncertain_transport):
                    s_g, task = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST', token=self.token,
                                           body={'mode': mode, 'full': True})
                    self.assertEqual(s_g, 200)
                    snap = self._wait_task(task['id'])
                    self.assertEqual(snap['status'], 'done')
                    self.assertEqual(snap['result']['failures'], [])

                # Exactly 1 single pass call, zero extra review / glyph / revision / tie-breaker calls!
                self.assertEqual(len(calls), 1, msg=f'{preset_kind} {mode} made {len(calls)} calls: {calls}')
                run = self.app.state.session.project['runs'][0]
                self.assertEqual(run['auto_review_summary']['attempted'], 0)
                self.assertEqual(run['results'][0]['verdict'], 'needs_review')

    def test_audit_p1_2_ollama_and_openrouter_text_models_never_receive_images(self):
        from core.model_registry import model_supports_vision
        from server.workflow_ops import _build_grade_connections

        self.assertFalse(model_supports_vision('deepseek', 'deepseek-chat'))
        self.assertFalse(model_supports_vision('deepseek', 'deepseek-r1'))
        self.assertFalse(model_supports_vision('ollama', 'deepseek-r1:14b'))
        self.assertFalse(model_supports_vision('openrouter', 'deepseek/deepseek-r1'))
        self.assertFalse(model_supports_vision('deepseek', 'deepseek-v4-pro'))
        self.assertFalse(model_supports_vision('custom', 'some-vision-like-name', vision_override='no'))
        self.assertTrue(model_supports_vision('custom', 'my-private-vl', vision_override='yes'))
        self.assertTrue(model_supports_vision('ollama', 'qwen2.5vl:7b'))

        _, initial = _http_json(self.base_url, '/api/settings/models', token=self.token)
        for judge_vendor, judge_model in (('ollama', 'deepseek-r1:14b'), ('openrouter', 'deepseek/deepseek-r1')):
            hub = json.loads(json.dumps(initial['hub']))
            hub['enabled'] = True
            hub['preset'] = 'custom_stages'
            hub['active_vendor'] = 'gemini'
            hub['vendors']['gemini']['key'] = 'AIza-vis'
            hub['vendors']['gemini']['model'] = 'gemini-3.5-flash'
            hub['vendors']['openrouter']['key'] = 'sk-or-1'
            hub['vendors']['openrouter']['model'] = 'google/gemini-3.5-flash'
            hub['vendors']['ollama']['enabled'] = True
            hub['stages'] = {
                'analyze': {'vendor': 'gemini', 'model': 'gemini-3.8-flash', 'thinking': 'low'},
                'primary': {'vendor': 'gemini', 'model': 'gemini-3.5-flash', 'thinking': 'off'},
                'review': {'vendor': 'openrouter', 'model': 'anthropic/claude-sonnet-5.5', 'thinking': 'off'},
                'judge': {'vendor': judge_vendor, 'model': judge_model, 'thinking': 'low'},
            }
            _, saved = _http_json(self.base_url, '/api/settings/models', method='PUT', token=self.token,
                                  body={'fields': initial['fields'], 'hub': hub})
            self.assertTrue(saved['configured'])
            grader, reviewer, _ = _build_grade_connections(self.app.state.session, 'precise')
            # _text_grader gets the pure-text model, and pure-text model is NEVER attached as visual _tie_breaker!
            self.assertEqual(grader['_text_grader']['model'], judge_model)
            self.assertIsNone(grader.get('_tie_breaker'))

    def test_audit_p1_3_unconfigured_local_daemons_excluded_and_same_family_not_heterogeneous(self):
        from server.workflow_ops import _build_grade_connections

        _, initial = _http_json(self.base_url, '/api/settings/models', token=self.token)
        hub = json.loads(json.dumps(initial['hub']))
        hub['enabled'] = True
        hub['active_vendor'] = 'dashscope'
        hub['preset'] = 'smart_tier'
        hub['vendors']['dashscope']['key'] = 'sk-only-dashscope'
        _, saved = _http_json(self.base_url, '/api/settings/models', method='PUT', token=self.token,
                              body={'fields': initial['fields'], 'hub': hub})

        # Only DashScope is ready — untouched Ollama & LM Studio must NOT appear ready!
        self.assertEqual(saved['route_summary']['ready_vendors'], ['dashscope'])

        # Switching to cross_family with only 1 vendor ready must NOT silently pick Ollama
        hub['preset'] = 'cross_family'
        _, cross_res = _http_json(self.base_url, '/api/settings/models/preview', method='POST', token=self.token,
                                  body={'fields': initial['fields'], 'hub': hub})
        self.assertFalse(cross_res['configured'])
        self.assertEqual(cross_res['effective_secondary'], '')
        self.assertTrue(any('第 2 家' in w for w in cross_res['warnings']))

        _http_json(self.base_url, '/api/settings/models', method='PUT', token=self.token,
                   body={'fields': initial['fields'], 'hub': hub})
        with self.assertRaises(ValueError):
            _build_grade_connections(self.app.state.session, 'fast')

        # Gemini official + OpenRouter google/gemini-3.5-flash share the 'gemini' model family -> heterogeneous=False!
        hub['active_vendor'] = 'gemini'
        hub['secondary_vendor'] = 'openrouter'
        hub['vendors']['gemini']['key'] = 'AIza-1'
        hub['vendors']['gemini']['model'] = 'gemini-3.5-flash'
        hub['vendors']['openrouter']['key'] = 'sk-or-1'
        hub['vendors']['openrouter']['model'] = 'google/gemini-3.5-flash'
        _, same_fam = _http_json(self.base_url, '/api/settings/models/preview', method='POST', token=self.token,
                                 body={'fields': initial['fields'], 'hub': hub})
        self.assertTrue(same_fam['configured'])
        self.assertFalse(same_fam['heterogeneous'])

        # Switching OpenRouter to Claude Sonnet 5.5 makes it genuinely cross-family -> heterogeneous=True!
        hub['vendors']['openrouter']['model'] = 'anthropic/claude-sonnet-5.5'
        _, diff_fam = _http_json(self.base_url, '/api/settings/models/preview', method='POST', token=self.token,
                                 body={'fields': initial['fields'], 'hub': hub})
        self.assertTrue(diff_fam['configured'])
        self.assertTrue(diff_fam['heterogeneous'])

    def test_audit_p1_4_route_badge_preview_matches_actual_calls_and_qwen37_flash(self):
        from server.workflow_ops import _build_grade_connections

        _, initial = _http_json(self.base_url, '/api/settings/models', token=self.token)
        hub = json.loads(json.dumps(initial['hub']))
        hub['enabled'] = True
        hub['preset'] = 'custom_stages'
        hub['active_vendor'] = 'ollama'
        hub['vendors']['ollama']['enabled'] = True
        hub['vendors']['ollama']['model'] = 'qwen2.5vl:7b'
        hub['vendors']['gemini']['key'] = 'AIza-remote-judge'
        hub['vendors']['gemini']['model'] = 'gemini-3.5-flash'
        hub['stages'] = {
            'analyze': {'vendor': 'ollama', 'model': 'qwen2.5vl:7b', 'thinking': 'off'},
            'primary': {'vendor': 'ollama', 'model': 'qwen2.5vl:7b', 'thinking': 'off'},
            'review': {'vendor': 'disabled', 'model': '', 'thinking': 'off'},
            'judge': {'vendor': 'gemini', 'model': 'gemini-3.5-flash', 'thinking': 'low'},
        }
        s_prev, prev = _http_json(self.base_url, '/api/settings/models/preview', method='POST', token=self.token,
                                  body={'fields': initial['fields'], 'hub': hub})
        self.assertEqual(s_prev, 200)
        self.assertFalse(prev['local_only'])
        self.assertEqual(prev['fast_label'], '本地 Ollama · qwen2.5vl:7b → 判分 Gemini · gemini-3.5-flash')
        self.assertEqual(prev['precise_label'], '本地 Ollama · qwen2.5vl:7b → 判分 Gemini · gemini-3.5-flash')

        # DashScope smart_tier with qwen3.7-flash must keep primary model == qwen3.7-flash (not qwen3.8-flash)
        hub2 = json.loads(json.dumps(initial['hub']))
        hub2['enabled'] = True
        hub2['preset'] = 'smart_tier'
        hub2['active_vendor'] = 'dashscope'
        hub2['vendors']['dashscope']['key'] = 'sk-ds-37'
        hub2['vendors']['dashscope']['model'] = 'qwen3.7-flash'
        _, saved2 = _http_json(self.base_url, '/api/settings/models', method='PUT', token=self.token,
                               body={'fields': initial['fields'], 'hub': hub2})
        self.assertIn('qwen3.7-flash', saved2['route_summary']['fast_label'])
        grader, _, _ = _build_grade_connections(self.app.state.session, 'fast')
        self.assertEqual(grader['model'], 'qwen3.7-flash')

    def test_audit_p1_5_abnormal_gemini_and_claude_responses_still_deduct_token_budget(self):
        from unittest.mock import patch
        from core.dual_review import collect_usage
        from core.engine import call_model
        from core.spending import SpendingStop, init_request_runtime

        class _FakeResp:
            def __init__(self, payload: dict):
                self._raw = json.dumps(payload).encode('utf-8')
                self.status = 200
                self.headers = {'Content-Type': 'application/json'}

            def read(self):
                return self._raw

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        cases = [
            # 1) Gemini safety filter (empty candidates) with totalTokenCount=90
            ('gemini', 'https://generativelanguage.googleapis.com/v1beta', 'gemini-3.5-flash',
             {'candidates': [], 'usageMetadata': {'totalTokenCount': 90}}),
            # 2) Gemini empty candidates with only promptTokenCount + candidatesTokenCount (no totalTokenCount)
            ('gemini', 'https://generativelanguage.googleapis.com/v1beta', 'gemini-3.5-flash',
             {'candidates': [], 'usageMetadata': {'promptTokenCount': 55, 'candidatesTokenCount': 35}}),
            # 3) Claude max_tokens with thinking block only and no text block
            ('anthropic', 'https://api.anthropic.com/v1', 'claude-sonnet-5-5',
             {'id': 'msg-1', 'stop_reason': 'max_tokens',
              'content': [{'type': 'thinking', 'thinking': 'long thought'}],
              'usage': {'input_tokens': 50, 'output_tokens': 40}}),
        ]

        for protocol, url, model, payload in cases:
            with self.subTest(protocol=protocol, payload=payload):
                cfg = init_request_runtime({
                    'provider': protocol,
                    'protocol': protocol,
                    'url': url,
                    'model': model,
                    'key': 'secret-key-1',
                    'max_calls': 10,
                    'token_stop': 50,
                    '_meter': {'calls': 0, 'tokens': 0},
                })
                opener = type('_Op', (), {'open': lambda self, req, timeout=None, p=payload: _FakeResp(p)})()
                with patch('urllib.request.build_opener', return_value=opener):
                    _, rec = call_model(cfg, 'test prompt', [])
                    self.assertEqual(rec['usage']['total_tokens'], 90)
                    self.assertEqual(cfg['_meter']['tokens'], 90)
                    with self.assertRaises(SpendingStop):
                        call_model(cfg, 'second prompt must stop', [])

        # Missing usage metadata altogether must set usage_known=False and count as unknown
        cfg_no_usage = init_request_runtime({
            'provider': 'gemini', 'protocol': 'gemini',
            'url': 'https://generativelanguage.googleapis.com/v1beta',
            'model': 'gemini-3.5-flash', 'key': 'secret-key-2',
            'max_calls': 10, 'token_stop': 500, '_meter': {'calls': 0, 'tokens': 0},
        })
        opener_empty = type('_Op2', (), {'open': lambda self, req, timeout=None: _FakeResp({'candidates': []})})()
        with patch('urllib.request.build_opener', return_value=opener_empty):
            _, rec_unknown = call_model(cfg_no_usage, 'no usage', [])
        self.assertFalse(rec_unknown['usage_known'])
        self.assertEqual(collect_usage([rec_unknown])['grading']['unknown'], 1)

    def test_audit_p1_6_legacy_relay_and_custom_configs_preserved_on_budget_edit(self):
        from core.grading_modes import RELAY
        from server.workflow_ops import _build_grade_connections

        # 1) Legacy DashScope + Custom Relay
        _http_json(self.base_url, '/api/settings/models', method='PUT', token=self.token, body={
            'fields': {
                'mode_connection': RELAY,
                'mode_flash_key': 'sk-flash-legacy',
                'mode_relay_url': 'https://relay.custom.invalid/v1',
                'mode_relay_key': 'sk-relay-legacy',
                'legacy_grade': False,
                'token_limit': '100000',
            },
        })
        _, loaded_relay = _http_json(self.base_url, '/api/settings/models', token=self.token)
        self.assertFalse(loaded_relay['hub']['enabled'])
        # Simulate user opening ModelsModal, changing ONLY token_limit, and clicking Save
        loaded_relay['fields']['token_limit'] = '300000'
        s_save1, saved_relay = _http_json(
            self.base_url, '/api/settings/models', method='PUT', token=self.token,
            body={'fields': loaded_relay['fields'], 'hub': loaded_relay['hub']},
        )
        self.assertEqual(s_save1, 200)
        self.assertTrue(saved_relay['configured'])
        g1, r1, _ = _build_grade_connections(self.app.state.session, 'fast')
        self.assertEqual(g1['token_stop'], 300000)
        self.assertEqual(r1['url'], 'https://relay.custom.invalid/v1')
        self.assertIn('_review_fallback', r1)

        # 2) Legacy custom visual model + dual reviewer (legacy_grade=True)
        _http_json(self.base_url, '/api/settings/models', method='PUT', token=self.token, body={
            'fields': {
                'legacy_grade': True,
                'provider': '自定义 OpenAI兼容接口',
                'url': 'https://primary.school.invalid/v1',
                'model': 'school-vl-7b',
                'key': 'sk-school-1',
                'dual_enabled': True,
                'rev_provider': '自定义 OpenAI兼容接口',
                'rev_url': 'https://review.school.invalid/v1',
                'rev_model': 'school-vl-72b',
                'rev_key': 'sk-school-2',
                'token_limit': '120000',
            },
        })
        _, loaded_custom = _http_json(self.base_url, '/api/settings/models', token=self.token)
        self.assertFalse(loaded_custom['hub']['enabled'])
        loaded_custom['fields']['token_limit'] = '450000'
        s_save2, saved_custom = _http_json(
            self.base_url, '/api/settings/models', method='PUT', token=self.token,
            body={'fields': loaded_custom['fields'], 'hub': loaded_custom['hub']},
        )
        self.assertEqual(s_save2, 200)
        self.assertTrue(saved_custom['configured'])
        g2, r2, _ = _build_grade_connections(self.app.state.session, 'fast')
        self.assertEqual(g2['url'], 'https://primary.school.invalid/v1')
        self.assertEqual(g2['model'], 'school-vl-7b')
        self.assertEqual(g2['token_stop'], 450000)
        self.assertEqual(r2['url'], 'https://review.school.invalid/v1')
        self.assertEqual(r2['model'], 'school-vl-72b')

    def test_audit_p1_7_keychain_atomic_generational_chunks_cleanup_and_corrupt_recovery(self):
        import base64
        import os
        import secrets
        from types import SimpleNamespace
        from unittest.mock import patch
        from core.local_preferences import LocalPreferences
        from server.session import WorkspaceSession

        store: dict[str, str] = {}
        fail_on_write_call = {'target': None, 'writes': 0}

        def fake_security(cmd, *, input=None, capture_output=True, text=True, timeout=10):
            if cmd == ['/usr/bin/security', '-i']:
                for line in (input or '').splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    parts = line.split()
                    acct = parts[parts.index('-a') + 1]
                    val = parts[parts.index('-w') + 1]
                    fail_on_write_call['writes'] += 1
                    if fail_on_write_call['target'] == fail_on_write_call['writes']:
                        return SimpleNamespace(returncode=1, stdout='', stderr='simulated keychain write failure')
                    store[acct] = val
                return SimpleNamespace(returncode=0, stdout='', stderr='')
            action = cmd[1]
            acct = cmd[cmd.index('-a') + 1]
            if action == 'find-generic-password':
                if acct not in store:
                    return SimpleNamespace(returncode=44, stdout='', stderr='not found')
                return SimpleNamespace(returncode=0, stdout=store[acct] + '\n', stderr='')
            if action == 'delete-generic-password':
                store.pop(acct, None)
                return SimpleNamespace(returncode=0, stdout='', stderr='')
            raise AssertionError(f'Unexpected command: {cmd}')

        pref_dir = Path(self.tmp.name) / 'kc_mock'
        pref_dir.mkdir(parents=True, exist_ok=True)
        pref_file = pref_dir / 'local_preferences.json'

        with patch.multiple(_local_preferences_mod, os=SimpleNamespace(name='posix'), sys=SimpleNamespace(platform='darwin')), \
             patch('core.local_preferences.subprocess.run', side_effect=fake_security):
            prefs = LocalPreferences(pref_file)

            # 1) Normal short config
            short_cfg = {'fields': {'mode_flash_key': 'sk-short'}, 'tag': 'short'}
            prefs.save_models(short_cfg)
            self.assertEqual(prefs.load_models(), short_cfg)
            self.assertEqual(len(store), 1)

            # 2) Compressed config (>3000 base64 raw, <3000 after zlib)
            comp_cfg = {'fields': {'url': 'https://example.com/v1/' * 180}, 'tag': 'compressed'}
            prefs.save_models(comp_cfg)
            self.assertEqual(prefs.load_models(), comp_cfg)
            self.assertEqual(len(store), 1)

            # 3) Multi-chunk high-entropy config (>3000 even after zlib)
            big_blob_1 = base64.b64encode(secrets.token_bytes(6500)).decode('ascii')
            long_cfg_1 = {'fields': {'key': big_blob_1}, 'tag': 'chunked_v1'}
            prefs.save_models(long_cfg_1)
            self.assertEqual(prefs.load_models(), long_cfg_1)
            self.assertGreater(len(store), 2)
            v1_keys = set(store.keys())

            # 4) Simulated mid-chunk failure on update -> rolls back new chunks & preserves long_cfg_1 intact!
            big_blob_2 = base64.b64encode(secrets.token_bytes(7000)).decode('ascii')
            long_cfg_2 = {'fields': {'key': big_blob_2}, 'tag': 'chunked_v2'}
            fail_on_write_call['writes'] = 0
            fail_on_write_call['target'] = 2
            with self.assertRaises(OSError):
                prefs.save_models(long_cfg_2)
            fail_on_write_call['target'] = None
            self.assertEqual(prefs.load_models(), long_cfg_1)
            self.assertEqual(set(store.keys()), v1_keys)

            # 5) Replacing multi-chunk config with short config deletes ALL old chunks!
            prefs.save_models(short_cfg)
            self.assertEqual(prefs.load_models(), short_cfg)
            self.assertEqual(len(store), 1)

            # 6) Re-save multi-chunk config and call clear_models() -> 0 residual entries!
            prefs.save_models(long_cfg_2)
            self.assertGreater(len(store), 2)
            prefs.clear_models()
            self.assertEqual(len(store), 0)

            # 7) Corrupted GDZ1 payload must NOT crash WorkspaceSession startup with uncaught zlib.error
            prefs.save_models(comp_cfg)
            only_acct = next(iter(store))
            store[only_acct] = base64.b64encode(b'GDZ1not-valid-zlib-stream').decode('ascii')
            recovered_session = WorkspaceSession(data_dir=pref_dir)
            self.assertIsNotNone(recovered_session.state_summary()['model_error'])
            self.assertFalse(recovered_session.model_is_configured())

    def test_audit_p1_8_malformed_ipv6_url_rejected_and_never_bricks_startup(self):
        _, initial = _http_json(self.base_url, '/api/settings/models', token=self.token)
        good_hub = json.loads(json.dumps(initial['hub']))
        good_hub['enabled'] = True
        good_hub['active_vendor'] = 'dashscope'
        good_hub['vendors']['dashscope']['key'] = 'sk-good-1'
        s_ok, _ = _http_json(self.base_url, '/api/settings/models', method='PUT', token=self.token,
                             body={'fields': initial['fields'], 'hub': good_hub})
        self.assertEqual(s_ok, 200)

        # Attempt saving incomplete IPv6 URL in inactive custom vendor -> rejected with 400 before persisting
        bad_hub = json.loads(json.dumps(good_hub))
        bad_hub['vendors']['custom']['url'] = 'https://[2001:db8'
        s_bad, err_body = _http_json(self.base_url, '/api/settings/models', method='PUT', token=self.token,
                                     body={'fields': initial['fields'], 'hub': bad_hub})
        self.assertEqual(s_bad, 400)
        self.assertIn('格式无效', err_body.get('detail', ''))

        # State and model settings remain 200 and preserve good_hub
        s_get, after = _http_json(self.base_url, '/api/settings/models', token=self.token)
        self.assertEqual(s_get, 200)
        self.assertEqual(after['hub']['vendors']['custom']['url'], 'https://')

        # Even if forcibly mutated in memory, state & model endpoints still return HTTP 200
        self.app.state.session.model_profile['hub']['vendors']['custom']['url'] = 'https://[2001:db8'
        self.assertEqual(_http_json(self.base_url, '/api/projects/state', token=self.token)[0], 200)
        self.assertEqual(_http_json(self.base_url, '/api/settings/models', token=self.token)[0], 200)

    def test_audit_p1_9_p2_1_p2_2_catalog_lifecycle_custom_stage_ready_and_auto_parallel(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from server.workflow_ops import _build_grade_connections

        # P1-9: Official catalog must not recommend retired/deprecated 2026 model IDs
        _, info = _http_json(self.base_url, '/api/system/info', token=self.token)
        retired_ids = {
            'deepseek-chat', 'deepseek-reasoner',
            'claude-sonnet-4-20250514', 'claude-3-5-haiku-latest',
            'gemini-2.5-pro', 'gemini-2.5-flash', 'o4-mini',
        }
        catalog_models = {m['id'] for c in info['provider_catalog'] for m in c['models']}
        self.assertTrue(retired_ids.isdisjoint(catalog_models), msg=f'Found retired models: {retired_ids & catalog_models}')

        # Discovery cross-checks current_model against live /models response and warns if retired/missing
        class _ModelsHandler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                return

            def do_GET(self):
                raw = json.dumps({'data': [{'id': 'deepseek-v4-pro'}, {'id': 'deepseek-flash'}]}).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        srv = ThreadingHTTPServer(('127.0.0.1', 0), _ModelsHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            s_d, disc = _http_json(
                self.base_url, '/api/settings/models/discover', method='POST', token=self.token,
                body={
                    'vendor_id': 'ollama',
                    'url': f'http://127.0.0.1:{srv.server_address[1]}/v1',
                    'key': '',
                    'model': 'deepseek-chat',
                },
            )
            self.assertEqual(s_d, 200)
            self.assertFalse(disc['current_model_available'])
            self.assertIn('2026-07-24', disc['warning'])
        finally:
            srv.shutdown()
            srv.server_close()

        # P2-1: Custom vendor with blank vendor.model='' but explicit stage.model='my-judge-v1' is configured=True
        _, initial = _http_json(self.base_url, '/api/settings/models', token=self.token)
        hub = json.loads(json.dumps(initial['hub']))
        hub['enabled'] = True
        hub['preset'] = 'custom_stages'
        hub['active_vendor'] = 'dashscope'
        hub['vendors']['dashscope']['key'] = 'sk-k1\nsk-k2\nsk-k3'
        hub['vendors']['custom']['url'] = 'https://custom-judge.school.invalid/v1'
        hub['vendors']['custom']['key'] = 'sk-custom-judge'
        hub['vendors']['custom']['model'] = ''
        hub['stages'] = {
            'analyze': {'vendor': 'inherit', 'model': '', 'thinking': 'low'},
            'primary': {'vendor': 'inherit', 'model': '', 'thinking': 'off'},
            'review': {'vendor': 'inherit', 'model': '', 'thinking': 'off'},
            'judge': {'vendor': 'custom', 'model': 'my-judge-v1', 'thinking': 'low'},
        }

        # P2-2: parallel_limit '0', '', and '自动' all auto-scale concurrency across the 3 DashScope + 1 Custom keys
        for par_val in ('0', '', '自动'):
            fields = {**initial['fields'], 'parallel_limit': par_val}
            s_save, saved = _http_json(
                self.base_url, '/api/settings/models', method='PUT', token=self.token,
                body={'fields': fields, 'hub': hub},
            )
            self.assertEqual(s_save, 200)
            self.assertTrue(saved['configured'])
            grader, _, _ = _build_grade_connections(self.app.state.session, 'fast')
            self.assertEqual(grader['_text_grader']['model'], 'my-judge-v1')
            self.assertGreaterEqual(grader['grading_max_workers'], 24)

    def test_r2_p0_1_same_canonical_model_across_gateways_cannot_break_ties(self):
        from unittest.mock import patch
        import fitz
        from server.workflow_ops import _build_grade_connections

        blank = self._make_blank_pdf('r2_p01_blank.pdf', 1)
        student_pdf = Path(self.tmp.name) / 'r2_p01_student.pdf'
        doc = fitz.open(blank)
        doc[0].insert_text((130, 195), 'It saves water', fontsize=15, color=(0, 0, 0))
        doc.save(student_pdf)
        doc.close()

        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)], 'physical': True})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q1', 'page': 1, 'label': '1', 'type': '开放问答',
                         'prompt': 'Why turn off the tap?', 'answer': 'It saves water.',
                         'rubric': '答出节约用水得满分，答浪费水判错。',
                         'write_box': [0.18, 0.20, 0.65, 0.28], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        _http_json(self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
                   body={'side': 'fronts', 'paths': [str(student_pdf)]})
        _, committed = _http_json(self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
                                  body={'name': 'R2P01Batch'})
        bid = committed['batch_id']

        sess = self.app.state.session
        sub_page = sess.project['submissions'][0]['pages'][0]
        fake_aligned = {1: (sub_page, {'alignment_checked': True})}
        fake_ink = {'Q1': {'ink_state': 'ink', 'ink_bbox': [0.20, 0.21, 0.48, 0.26]}}
        out_dir = Path(self.tmp.name) / 'r2_p01_out'

        def opposite_transport(cfg, prompt, pages):
            is_gem = 'gemini' in cfg['model']
            if pages:
                # Gemini reads wrong, GPT-6 Luna reads right -> if GPT-6 Luna could vote twice via another gateway it would wrongly award credit!
                txt = 'It wastes water' if is_gem else 'It saves water'
                out = json.dumps({'items': [{
                    'id': 'Q1', 'transcription': txt, 'is_blank': False, 'uncertain': False,
                    'answer_bbox': [0.20, 0.21, 0.48, 0.26], 'number_bbox': [0.14, 0.21, 0.17, 0.25],
                    'teacher_marks': '', 'note': '',
                }]})
            else:
                verdict = 'incorrect' if 'It wastes water' in prompt else 'correct'
                out = json.dumps({'items': [{
                    'id': 'Q1', 'verdict': verdict, 'confidence': 'high',
                    'reason': '含义相反' if verdict == 'incorrect' else '节约用水正确',
                }]})
            return out, {'http_status': 200, 'finish_reason': 'stop', 'usage': {'total_tokens': 20}, 'seconds': 0.03}

        _, initial = _http_json(self.base_url, '/api/settings/models', token=self.token)
        # Test BOTH Custom Gateway GPT-6 Luna AND OpenRouter openai/gpt-6-luna as Stage 4 judge
        for judge_vid, judge_model in (('custom', 'gpt-6-luna'), ('openrouter', 'openai/gpt-6-luna')):
            hub = json.loads(json.dumps(initial['hub']))
            hub['enabled'] = True
            hub['preset'] = 'custom_stages'
            hub['active_vendor'] = 'gemini'
            hub['vendors']['gemini']['key'] = 'AIza-p01'
            hub['vendors']['gemini']['model'] = 'gemini-3.5-flash'
            hub['vendors']['openai']['key'] = 'sk-oai-p01'
            hub['vendors']['openai']['model'] = 'gpt-6-luna'
            hub['vendors']['custom']['url'] = 'https://custom-relay.school.invalid/v1'
            hub['vendors']['custom']['key'] = 'sk-custom-p01'
            hub['vendors']['custom']['model'] = 'gpt-6-luna'
            hub['vendors']['openrouter']['key'] = 'sk-or-p01'
            hub['vendors']['openrouter']['model'] = 'openai/gpt-6-luna'
            hub['stages'] = {
                'analyze': {'vendor': 'gemini', 'model': 'gemini-3.8-flash', 'thinking': 'low'},
                'primary': {'vendor': 'gemini', 'model': 'gemini-3.5-flash', 'thinking': 'off'},
                'review': {'vendor': 'openai', 'model': 'gpt-6-luna', 'thinking': 'off'},
                'judge': {'vendor': judge_vid, 'model': judge_model, 'thinking': 'low'},
            }
            _, saved = _http_json(self.base_url, '/api/settings/models', method='PUT', token=self.token,
                                  body={'fields': initial['fields'], 'hub': hub})
            self.assertTrue(saved['configured'])
            grader, _, _ = _build_grade_connections(sess, 'precise')
            self.assertIsNone(grader.get('_tie_breaker'), msg=f'{judge_vid}:{judge_model} must not become _tie_breaker')

            with patch('core.scan_alignment.prepare_submission', return_value=fake_aligned), \
                 patch('core.ink.analyze_ink', return_value=fake_ink), \
                 patch('core.engine._call_model_network', side_effect=opposite_transport):
                s_g, task = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST', token=self.token,
                                       body={'mode': 'precise', 'full': True})
                self.assertEqual(s_g, 200)
                snap = self._wait_task(task['id'])
                self.assertEqual(snap['status'], 'done')

            run = sess.project['runs'][0]
            self.assertEqual(run['dual_review']['items']['Q1']['state'], 'conflict')
            self.assertEqual(run['results'][0]['verdict'], 'needs_review')
            self.assertFalse(run['results'][0].get('reviewed'))
            self.assertEqual(snap['result']['remaining'], 1)
            s_pdf, _ = _http_json(self.base_url, '/api/print/face-pdf', method='POST', token=self.token,
                                  body={'batch_id': bid, 'side': 1, 'action': 'export', 'folder': str(out_dir)})
            self.assertEqual(s_pdf, 400)

    def test_r2_p0_2_interrupted_partial_regrade_with_local_ocr_preserves_missing_precise_hold(self):
        from unittest.mock import patch
        import fitz

        # Build synthetic choice template + student sheet with crisp printed 'A' inside write_box for real RapidOCR
        blank = Path(self.tmp.name) / 'r2_p02_blank.pdf'
        with fitz.open() as doc:
            pg = doc.new_page(width=595, height=842)
            pg.insert_text((72, 72), 'Unit 2 Quiz')
            pg.insert_text((80, 188), '(     ) 1. A. apple   B. pear')
            doc.save(blank)

        student = Path(self.tmp.name) / 'r2_p02_student.pdf'
        with fitz.open(blank) as doc:
            doc[0].insert_text((95, 188), 'A', fontsize=14, color=(0, 0, 0))
            doc.save(student)

        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)], 'physical': True})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q1', 'page': 1, 'label': '1', 'type': '选择',
                         'prompt': '( ) 1. A. apple  B. pear', 'answer': 'A', 'rubric': '选 A 得满分',
                         'write_box': [0.145, 0.205, 0.195, 0.235], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        _http_json(self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
                   body={'side': 'fronts', 'paths': [str(student)]})
        _, committed = _http_json(self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
                                  body={'name': 'R2P02ChoiceBatch'})
        bid = committed['batch_id']

        _, initial = _http_json(self.base_url, '/api/settings/models', token=self.token)
        hub = json.loads(json.dumps(initial['hub']))
        hub['enabled'] = True
        hub['preset'] = 'cross_family'
        hub['active_vendor'] = 'gemini'
        hub['secondary_vendor'] = 'openai'
        hub['vendors']['gemini']['key'] = 'AIza-p02'
        hub['vendors']['gemini']['model'] = 'gemini-3.5-flash'
        hub['vendors']['openai']['key'] = 'sk-oai-p02'
        hub['vendors']['openai']['model'] = 'gpt-6-luna'

        # Step 1: Precise grading hits call_limit='1' -> Pass 1 finishes, Pass 2 review is state='missing'
        _http_json(self.base_url, '/api/settings/models', method='PUT', token=self.token,
                   body={'fields': {**initial['fields'], 'call_limit': '1'}, 'hub': hub})

        sess = self.app.state.session
        sub_page = sess.project['submissions'][0]['pages'][0]
        fake_aligned = {1: (sub_page, {'alignment_checked': True})}
        fake_ink = {'Q1': {'ink_state': 'ink', 'ink_bbox': [0.155, 0.212, 0.175, 0.228], 'ink_core_fraction': 1.0}}

        def first_pass_transport(cfg, prompt, pages):
            out = json.dumps({'items': [{
                'id': 'Q1', 'transcription': 'A', 'is_blank': False, 'uncertain': False,
                'answer_bbox': [0.155, 0.212, 0.175, 0.228], 'number_bbox': [0.20, 0.21, 0.22, 0.23],
                'teacher_marks': '', 'note': '',
            }]})
            return out, {'http_status': 200, 'finish_reason': 'stop', 'usage': {'total_tokens': 15}, 'seconds': 0.02}

        with patch('core.scan_alignment.prepare_submission', return_value=fake_aligned), \
             patch('core.ink.analyze_ink', return_value=fake_ink), \
             patch('core.local_choice.local_choice', return_value=None), \
             patch('core.engine._call_model_network', side_effect=first_pass_transport):
            _, t1 = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST', token=self.token,
                               body={'mode': 'precise'})
            snap1 = self._wait_task(t1['id'])
            self.assertEqual(snap1['status'], 'done')

        self.assertEqual(sess.project['runs'][0]['dual_review']['items']['Q1']['state'], 'missing')
        self.assertEqual(sess.project['runs'][0]['results'][0]['verdict'], 'needs_review')
        out_dir = Path(self.tmp.name) / 'r2_p02_out'
        self.assertEqual(
            _http_json(self.base_url, '/api/print/face-pdf', method='POST', token=self.token,
                       body={'batch_id': bid, 'side': 1, 'action': 'export', 'folder': str(out_dir)})[0],
            400,
        )

        # Step 2: Raise budget, run partial regrade where real RapidOCR recheck_saved_choices executes, then grade_with_review interrupts!
        _http_json(self.base_url, '/api/settings/models', method='PUT', token=self.token,
                   body={'fields': {**initial['fields'], 'call_limit': '自动'}, 'hub': hub})

        with patch('server.workflow_ops.grade_with_review', side_effect=RuntimeError('模拟网络中断')):
            _, t2 = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST', token=self.token,
                               body={'mode': 'precise'})
            snap2 = self._wait_task(t2['id'])
            self.assertEqual(snap2['status'], 'done')
            self.assertEqual(snap2['result']['failed'], 1)

        # Step 3: Save and reopen project from disk -> missing precise review MUST still hold Q1 and block PDF export!
        proj_path = Path(self.tmp.name) / 'r2_p02_reopen.gradedesk.json'
        _http_json(self.base_url, '/api/projects/save', method='POST', token=self.token,
                   body={'path': str(proj_path)})
        _http_json(self.base_url, '/api/projects/open', method='POST', token=self.token,
                   body={'path': str(proj_path)})

        reopened_run = sess.project['runs'][0]
        self.assertEqual(reopened_run['dual_review']['items']['Q1']['state'], 'missing')
        self.assertEqual(reopened_run['results'][0]['verdict'], 'needs_review')
        self.assertFalse(reopened_run['results'][0].get('reviewed'))
        self.assertEqual(reopened_run['auto_review_summary']['remaining'], 1)
        s_pdf, _ = _http_json(self.base_url, '/api/print/face-pdf', method='POST', token=self.token,
                              body={'batch_id': bid, 'side': 1, 'action': 'export', 'folder': str(out_dir)})
        self.assertEqual(s_pdf, 400)

        # Even if an interrupted disk file had verdict='correct' while dual_review state='missing', reopen + print_plan MUST hold & block!
        disk_raw = json.loads(proj_path.read_text(encoding='utf-8'))
        disk_raw['runs'][0]['results'][0].update(verdict='correct', reviewed=False, local_choice_confirmed=True)
        disk_raw['runs'][0]['results'][0].pop('incomplete_review_hold', None)
        proj_path.write_text(json.dumps(disk_raw, ensure_ascii=False), encoding='utf-8')
        _http_json(self.base_url, '/api/projects/open', method='POST', token=self.token,
                   body={'path': str(proj_path), 'discard_unsaved': True})
        self.assertEqual(sess.project['runs'][0]['results'][0]['verdict'], 'needs_review')
        self.assertEqual(sess.project['runs'][0]['auto_review_summary']['remaining'], 1)
        self.assertEqual(
            _http_json(self.base_url, '/api/print/face-pdf', method='POST', token=self.token,
                       body={'batch_id': bid, 'side': 1, 'action': 'export', 'folder': str(out_dir)})[0],
            400,
        )

        # Once teacher explicitly confirms verdict, PDF export is unblocked
        _http_json(self.base_url, '/api/review/runs/0/items/Q1', method='PUT', token=self.token,
                   body={'verdict': 'correct', 'reviewed': True})
        s_pdf_ok, _ = _http_json(self.base_url, '/api/print/face-pdf', method='POST', token=self.token,
                                 body={'batch_id': bid, 'side': 1, 'action': 'export', 'folder': str(out_dir)})
        self.assertEqual(s_pdf_ok, 200)

    def test_r2_claude55_adaptive_thinking_and_legacy_claude_compatibility(self):
        from unittest.mock import patch
        from core.engine import call_model

        captured = []

        class _FakeResp:
            status = 200
            headers = {'Content-Type': 'application/json'}

            def read(self):
                return json.dumps({
                    'id': 'msg-c55',
                    'stop_reason': 'end_turn',
                    'content': [{'type': 'text', 'text': '{"ok": true}'}],
                    'usage': {'input_tokens': 20, 'output_tokens': 10},
                }).encode('utf-8')

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        class _Op:
            def open(self, req, timeout=None):
                captured.append(json.loads(req.data.decode('utf-8')))
                return _FakeResp()

        with patch('urllib.request.build_opener', return_value=_Op()):
            for th in ('off', 'low', 'auto'):
                call_model({
                    'provider': 'Anthropic Claude',
                    'protocol': 'anthropic',
                    'url': 'https://api.anthropic.com/v1',
                    'model': 'claude-sonnet-5-5',
                    'key': 'sk-ant-55',
                    'thinking_mode': th,
                }, 'test', [])

        # Claude 5.5 must NEVER send budget_tokens or thinking.type in ('enabled', 'disabled')
        body_off, body_low, body_auto = captured
        self.assertNotIn('thinking', body_off)
        self.assertEqual(body_off.get('output_config'), {'effort': 'low'})
        self.assertEqual(body_low.get('thinking'), {'type': 'adaptive'})
        self.assertEqual(body_low.get('output_config'), {'effort': 'low'})
        self.assertNotIn('budget_tokens', json.dumps(body_low))
        self.assertEqual(body_auto.get('thinking'), {'type': 'adaptive'})
        self.assertEqual(body_auto.get('output_config'), {'effort': 'medium'})

    def test_r2_dual_custom_gateways_migration_preserves_both_urls_after_stage_edit(self):
        from server.workflow_ops import _build_grade_connections

        _http_json(self.base_url, '/api/settings/models', method='PUT', token=self.token, body={
            'fields': {
                'legacy_grade': True,
                'provider': '自定义 OpenAI兼容接口',
                'url': 'https://gw-primary.school.invalid/v1',
                'model': 'school-vl-fast',
                'key': 'sk-gw-1',
                'dual_enabled': True,
                'rev_provider': '自定义 OpenAI兼容接口',
                'rev_url': 'https://gw-review.school.invalid/v1',
                'rev_model': 'school-vl-pro',
                'rev_key': 'sk-gw-2',
            },
        })
        _, loaded = _http_json(self.base_url, '/api/settings/models', token=self.token)
        hub = loaded['hub']
        # User enables Hub in Tab 2 and edits Stage 4 thinking mode -> both gateway URLs must remain separate!
        hub['enabled'] = True
        hub['stages']['judge']['thinking'] = 'auto'
        s_put, saved = _http_json(self.base_url, '/api/settings/models', method='PUT', token=self.token,
                                  body={'fields': loaded['fields'], 'hub': hub})
        self.assertEqual(s_put, 200)
        self.assertTrue(saved['configured'])
        grader, reviewer, _ = _build_grade_connections(self.app.state.session, 'fast')
        self.assertEqual(grader['url'], 'https://gw-primary.school.invalid/v1')
        self.assertEqual(grader['model'], 'school-vl-fast')
        self.assertEqual(reviewer['url'], 'https://gw-review.school.invalid/v1')
        self.assertEqual(reviewer['model'], 'school-vl-pro')

    def test_r2_openai_sse_stream_without_total_tokens_enforces_token_budget(self):
        from unittest.mock import patch
        from core.engine import call_model
        from core.spending import SpendingStop, init_request_runtime

        sse_lines = [
            b'data: {"id":"chat-1","choices":[{"index":0,"delta":{"content":"{\\"ok\\":true}"},"finish_reason":null}]}\n',
            b'\n',
            b'data: {"id":"chat-1","choices":[{"index":0,"delta":{},"finish_reason":"stop"}],"usage":{"prompt_tokens":80,"completion_tokens":10}}\n',
            b'\n',
            b'data: [DONE]\n',
            b'\n',
        ]

        class _FakeStreamResp:
            status = 200
            headers = {'Content-Type': 'text/event-stream'}

            def __iter__(self):
                return iter(sse_lines)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        cfg = init_request_runtime({
            'provider': 'Qwen（百炼官方）',
            'protocol': 'openai',
            'url': 'https://dashscope.aliyuncs.com/compatible-mode/v1',
            'model': 'qwen3.8-flash',
            'key': 'sk-sse-test',
            'stream': True,
            'max_calls': 10,
            'token_stop': 50,
            '_meter': {'calls': 0, 'tokens': 0},
        })
        opener = type('_SseOp', (), {'open': lambda self, req, timeout=None: _FakeStreamResp()})()
        with patch('urllib.request.build_opener', return_value=opener):
            out, rec = call_model(cfg, 'stream test', [])
            self.assertEqual(out, '{"ok":true}')
            self.assertEqual(rec['usage']['total_tokens'], 90)
            self.assertEqual(cfg['_meter']['tokens'], 90)
            with self.assertRaises(SpendingStop):
                call_model(cfg, 'second call must stop on token_stop=50', [])

    def test_r2_keychain_post_commit_timeout_keeps_new_chunks_and_ollama_disable_toggle_persists(self):
        import base64
        import os
        import secrets
        import subprocess
        from types import SimpleNamespace
        from unittest.mock import patch
        from core.local_preferences import LocalPreferences, _keychain_account

        # Part A: Keychain master record written just before subprocess.TimeoutExpired -> new chunks MUST NOT be deleted!
        store: dict[str, str] = {}
        pref_dir = Path(self.tmp.name) / 'kc_timeout'
        pref_dir.mkdir(parents=True, exist_ok=True)
        pref_file = pref_dir / 'local_preferences.json'
        master_acct = _keychain_account(pref_file)
        timeout_on_master = {'armed': False}

        def fake_security(cmd, *, input=None, capture_output=True, text=True, timeout=10):
            if cmd == ['/usr/bin/security', '-i']:
                for line in (input or '').splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    parts = line.split()
                    acct = parts[parts.index('-a') + 1]
                    val = parts[parts.index('-w') + 1]
                    store[acct] = val
                    if timeout_on_master['armed'] and acct == master_acct:
                        raise subprocess.TimeoutExpired(cmd, timeout)
                return SimpleNamespace(returncode=0, stdout='', stderr='')
            action = cmd[1]
            acct = cmd[cmd.index('-a') + 1]
            if action == 'find-generic-password':
                if acct not in store:
                    return SimpleNamespace(returncode=44, stdout='', stderr='not found')
                return SimpleNamespace(returncode=0, stdout=store[acct] + '\n', stderr='')
            if action == 'delete-generic-password':
                store.pop(acct, None)
                return SimpleNamespace(returncode=0, stdout='', stderr='')
            raise AssertionError(f'Unexpected command: {cmd}')

        with patch.multiple(_local_preferences_mod, os=SimpleNamespace(name='posix'), sys=SimpleNamespace(platform='darwin')), \
             patch('core.local_preferences.subprocess.run', side_effect=fake_security):
            prefs = LocalPreferences(pref_file)
            cfg_v1 = {'fields': {'key': base64.b64encode(secrets.token_bytes(6200)).decode('ascii')}, 'v': 1}
            prefs.save_models(cfg_v1)

            cfg_v2 = {'fields': {'key': base64.b64encode(secrets.token_bytes(6500)).decode('ascii')}, 'v': 2}
            timeout_on_master['armed'] = True
            prefs.save_models(cfg_v2)
            timeout_on_master['armed'] = False
            # Restarting and loading must succeed with complete cfg_v2 (new chunks were preserved!)
            self.assertEqual(LocalPreferences(pref_file).load_models(), cfg_v2)

        # Part B: Disabling active Ollama in UI and saving MUST persist enabled=False & configured=False!
        _, initial = _http_json(self.base_url, '/api/settings/models', token=self.token)
        hub = json.loads(json.dumps(initial['hub']))
        hub['enabled'] = True
        hub['active_vendor'] = 'ollama'
        hub['preset'] = 'single_direct'
        hub['vendors']['ollama']['enabled'] = True
        _, enabled_res = _http_json(self.base_url, '/api/settings/models', method='PUT', token=self.token,
                                    body={'fields': initial['fields'], 'hub': hub})
        self.assertTrue(enabled_res['configured'])
        self.assertTrue(enabled_res['hub']['vendors']['ollama']['enabled'])

        disabled_hub = json.loads(json.dumps(enabled_res['hub']))
        disabled_hub['vendors']['ollama']['enabled'] = False
        _, disabled_res = _http_json(self.base_url, '/api/settings/models', method='PUT', token=self.token,
                                     body={'fields': initial['fields'], 'hub': disabled_hub})
        self.assertFalse(disabled_res['hub']['vendors']['ollama']['enabled'])
        self.assertFalse(disabled_res['configured'])

        # Part C: Stage-level vision='no' override on Stage 2 primary blocks vision requirement
        stage_vis_hub = json.loads(json.dumps(enabled_res['hub']))
        stage_vis_hub['preset'] = 'custom_stages'
        stage_vis_hub['stages']['primary'] = {'vendor': 'ollama', 'model': 'qwen2.5vl:7b', 'thinking': 'off', 'vision': 'no'}
        _, prev_vis = _http_json(self.base_url, '/api/settings/models/preview', method='POST', token=self.token,
                                 body={'fields': initial['fields'], 'hub': stage_vis_hub})
        self.assertFalse(prev_vis['configured'])
        self.assertFalse(prev_vis['resolved_stages']['primary']['vision'])

    def test_r3_p0_1_iso_date_suffix_same_model_blocks_duplicate_arbitration_and_reopen_pdf(self):
        from unittest.mock import patch
        import fitz
        from core.model_registry import canonical_model_key
        from server.workflow_ops import _build_grade_connections

        self.assertEqual(canonical_model_key('gpt-4.1-mini'), 'gpt-4-1-mini')
        self.assertEqual(canonical_model_key('gpt-4.1-mini-2025-04-14'), 'gpt-4-1-mini')
        self.assertEqual(canonical_model_key('openai/gpt-4.1-mini-2025-04-14:free'), 'gpt-4-1-mini')
        self.assertEqual(canonical_model_key('doubao-seed-2.0-pro'), canonical_model_key('doubao-seed-2-0-pro-260428'))

        blank = Path(self.tmp.name) / 'r3_p01_blank.pdf'
        with fitz.open() as doc:
            pg = doc.new_page(width=595, height=842)
            pg.insert_text((72, 72), 'R3 P0-1 Date Suffix Test')
            pg.insert_text((80, 188), '1. Explain water conservation: ______________________')
            doc.save(blank)

        student = Path(self.tmp.name) / 'r3_p01_student.pdf'
        with fitz.open(blank) as doc:
            doc[0].insert_text((245, 188), 'It saves water', fontsize=12)
            doc.save(student)

        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)], 'physical': True})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q1', 'page': 1, 'label': '1', 'type': '简答',
                         'prompt': 'Explain water conservation', 'answer': 'It saves water',
                         'rubric': '答出节约用水得满分，浪费水不得分',
                         'write_box': [0.38, 0.19, 0.85, 0.25], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        _http_json(self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
                   body={'side': 'fronts', 'paths': [str(student)]})
        _, committed = _http_json(self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
                                  body={'name': 'R3P01Batch'})
        bid = committed['batch_id']

        _, initial = _http_json(self.base_url, '/api/settings/models', token=self.token)
        hub = json.loads(json.dumps(initial['hub']))
        hub['enabled'] = True
        hub['preset'] = 'custom_stages'
        hub['active_vendor'] = 'gemini'
        hub['vendors']['gemini']['key'] = 'AIza-r3p01'
        hub['vendors']['gemini']['model'] = 'gemini-3.5-flash'
        hub['vendors']['openai']['key'] = 'sk-oai-r3p01'
        hub['vendors']['openai']['model'] = 'gpt-4.1-mini'
        hub['vendors']['custom']['url'] = 'https://relay.school.invalid/v1'
        hub['vendors']['custom']['key'] = 'sk-relay-r3p01'
        hub['vendors']['custom']['model'] = 'gpt-4.1-mini-2025-04-14'
        hub['stages'] = {
            'analyze': {'vendor': 'gemini', 'model': 'gemini-3.5-flash', 'thinking': 'low', 'vision': 'auto'},
            'primary': {'vendor': 'gemini', 'model': 'gemini-3.5-flash', 'thinking': 'off', 'vision': 'auto'},
            'review': {'vendor': 'openai', 'model': 'gpt-4.1-mini', 'thinking': 'off', 'vision': 'yes'},
            'judge': {'vendor': 'custom', 'model': 'gpt-4.1-mini-2025-04-14', 'thinking': 'low', 'vision': 'yes'},
        }
        _, saved = _http_json(self.base_url, '/api/settings/models', method='PUT', token=self.token,
                              body={'fields': initial['fields'], 'hub': hub})
        self.assertTrue(saved['configured'])

        sess = self.app.state.session
        grader, _, _ = _build_grade_connections(sess, 'precise')
        self.assertIsNone(grader.get('_tie_breaker'))

        sub_page = sess.project['submissions'][0]['pages'][0]
        fake_aligned = {1: (sub_page, {'alignment_checked': True})}
        fake_ink = {'Q1': {'ink_state': 'ink', 'ink_bbox': [0.42, 0.20, 0.72, 0.24], 'ink_core_fraction': 1.0}}

        def opposite_transport(cfg, prompt, pages):
            is_openai_side = 'gpt-4.1-mini' in cfg.get('model', '')
            if pages:
                txt = 'It wastes water' if is_openai_side else 'It saves water'
                out = json.dumps({'items': [{
                    'id': 'Q1', 'transcription': txt, 'is_blank': False, 'uncertain': False,
                    'answer_bbox': [0.42, 0.20, 0.72, 0.24], 'number_bbox': [0.12, 0.20, 0.16, 0.24],
                    'teacher_marks': '', 'note': '',
                }]})
            else:
                verdict = 'incorrect' if 'It wastes water' in prompt else 'correct'
                out = json.dumps({'items': [{'id': 'Q1', 'verdict': verdict, 'reason': '模拟判分'}]})
            return out, {'http_status': 200, 'finish_reason': 'stop', 'usage': {'total_tokens': 20}, 'seconds': 0.02}

        with patch('core.scan_alignment.prepare_submission', return_value=fake_aligned), \
             patch('core.ink.analyze_ink', return_value=fake_ink), \
             patch('core.model_registry.call_gemini_network', side_effect=lambda cfg, p, imgs, sys: opposite_transport(cfg, p, imgs)), \
             patch('core.engine._call_model_network', side_effect=opposite_transport):
            s_g, task = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST', token=self.token,
                                   body={'mode': 'precise', 'full': True})
            self.assertEqual(s_g, 200)
            snap = self._wait_task(task['id'])
            self.assertEqual(snap['status'], 'done')
            self.assertEqual(snap['result']['remaining'], 1)

        proj_path = Path(self.tmp.name) / 'r3_p01_reopen.gradedesk.json'
        _http_json(self.base_url, '/api/projects/save', method='POST', token=self.token, body={'path': str(proj_path)})
        _http_json(self.base_url, '/api/projects/open', method='POST', token=self.token, body={'path': str(proj_path)})

        run = sess.project['runs'][0]
        self.assertEqual(run['results'][0]['verdict'], 'needs_review')
        self.assertFalse(run['results'][0].get('reviewed'))
        out_dir = Path(self.tmp.name) / 'r3_p01_out'
        s_pdf, _ = _http_json(self.base_url, '/api/print/face-pdf', method='POST', token=self.token,
                              body={'batch_id': bid, 'side': 1, 'action': 'export', 'folder': str(out_dir)})
        self.assertEqual(s_pdf, 400)

    def test_r3_p0_2_historical_uncertain_dual_review_with_duplicate_arbiter_blocks_pdf_on_reopen(self):
        import fitz

        blank = Path(self.tmp.name) / 'r3_p02_blank.pdf'
        with fitz.open() as doc:
            pg = doc.new_page(width=595, height=842)
            pg.insert_text((72, 72), 'Historical Uncertain Run')
            pg.insert_text((80, 188), '(     ) 1. A. cat   B. dog')
            doc.save(blank)

        student = Path(self.tmp.name) / 'r3_p02_student.pdf'
        with fitz.open(blank) as doc:
            doc[0].insert_text((95, 188), 'A', fontsize=13)
            doc.save(student)

        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)], 'physical': True})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q1', 'page': 1, 'label': '1', 'type': '选择',
                         'prompt': '( ) 1. A. cat B. dog', 'answer': 'A', 'rubric': '选 A 得满分',
                         'write_box': [0.145, 0.205, 0.195, 0.235], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        _http_json(self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
                   body={'side': 'fronts', 'paths': [str(student)]})
        _, committed = _http_json(self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
                                  body={'name': 'R3P02HistBatch'})
        bid = committed['batch_id']

        proj_path = Path(self.tmp.name) / 'r3_p02_historical.gradedesk.json'
        _http_json(self.base_url, '/api/projects/save', method='POST', token=self.token, body={'path': str(proj_path)})

        # Inject a historical precise run where dual_review state was 'uncertain' and 3rd-pass precision_review
        # marked 'resolved' + verdict='correct' using the SAME underlying model as Pass 1 via gateway/date alias.
        disk_raw = json.loads(proj_path.read_text(encoding='utf-8'))
        rev = disk_raw['revision']
        disk_raw['runs'] = [{
            'submission': 0,
            'revision': rev,
            'grading_mode': 'precise',
            'model': 'gpt-4.1-mini',
            'provider': 'OpenAI 官方',
            'grading_connection': {'model': 'gpt-4.1-mini', 'provider': 'OpenAI 官方'},
            'auto_review_model': 'gemini-3.5-flash',
            'auto_review_summary': {'attempted': 2, 'resolved': 1, 'remaining': 0},
            'results': [{
                'id': 'Q1',
                'page': 1,
                'label': '1',
                'transcription': 'A',
                'is_blank': False,
                'uncertain': False,
                'verdict': 'correct',
                'reviewed': True,
                'auto_approved': True,
                'reason': '旧版重复三审通过',
                'mark_box': [0.15, 0.20, 0.20, 0.24],
            }],
            'dual_review': {
                'scope': 'all',
                'reviewer': {'model': 'gemini-3.5-flash', 'provider': 'Google Gemini'},
                'items': {
                    'Q1': {
                        'state': 'uncertain',
                        'first': {'transcription': 'A', 'verdict': 'correct', 'uncertain': False},
                        'second': {'transcription': 'A', 'verdict': 'needs_review', 'uncertain': True},
                    },
                },
            },
            'precision_review': {
                'model': {'model': 'openai/gpt-4.1-mini-2025-04-14', 'provider': 'OpenRouter'},
                'items': {
                    'Q1': {
                        'state': 'resolved',
                        'third': {'transcription': 'A', 'verdict': 'correct', 'uncertain': False},
                    },
                },
            },
        }]
        proj_path.write_text(json.dumps(disk_raw, ensure_ascii=False), encoding='utf-8')

        s_open, _ = _http_json(self.base_url, '/api/projects/open', method='POST', token=self.token,
                               body={'path': str(proj_path), 'discard_unsaved': True})
        self.assertEqual(s_open, 200)
        reopened_run = self.app.state.session.project['runs'][0]
        self.assertEqual(reopened_run['results'][0]['verdict'], 'needs_review')
        self.assertFalse(reopened_run['results'][0].get('reviewed'))
        self.assertTrue(reopened_run['results'][0].get('incomplete_review_hold'))
        self.assertEqual(reopened_run['auto_review_summary']['remaining'], 1)

        out_dir = Path(self.tmp.name) / 'r3_p02_out'
        s_pdf, _ = _http_json(self.base_url, '/api/print/face-pdf', method='POST', token=self.token,
                              body={'batch_id': bid, 'side': 1, 'action': 'export', 'folder': str(out_dir)})
        self.assertEqual(s_pdf, 400)

    def test_r3_p1_3_disabled_local_service_with_optional_key_never_ready_or_auto_selected(self):
        from core.model_registry import build_hub_grade_connections, normalize_hub_config

        _, initial = _http_json(self.base_url, '/api/settings/models', token=self.token)
        hub = json.loads(json.dumps(initial['hub']))
        hub['enabled'] = True
        hub['active_vendor'] = 'dashscope'
        hub['preset'] = 'cross_family'
        hub['secondary_vendor'] = ''
        hub['vendors']['dashscope']['key'] = 'sk-ds-only'
        # Both local services have optional keys filled in, yet enabled=False!
        hub['vendors']['ollama']['key'] = 'ollama-local-token'
        hub['vendors']['ollama']['enabled'] = False
        hub['vendors']['lmstudio']['key'] = 'lms-local-token'
        hub['vendors']['lmstudio']['enabled'] = False

        s_prev, preview = _http_json(self.base_url, '/api/settings/models/preview', method='POST', token=self.token,
                                     body={'fields': initial['fields'], 'hub': hub})
        self.assertEqual(s_prev, 200)
        self.assertEqual(preview['ready_vendors'], ['dashscope'])
        self.assertEqual(preview['effective_secondary'], '')
        self.assertFalse(preview['configured'])

        norm = normalize_hub_config(hub, initial['fields'])
        with self.assertRaisesRegex(ValueError, '跨厂商异构双盲模式需要配置并启用第 2 家'):
            build_hub_grade_connections(norm, {'timeout_seconds': 60, 'parallel_limit': 0}, 'fast')

        # Even if active_vendor directly points to disabled Ollama with an optional key, it must refuse to call it
        hub_direct = json.loads(json.dumps(hub))
        hub_direct['active_vendor'] = 'ollama'
        hub_direct['preset'] = 'single_direct'
        _, prev_direct = _http_json(self.base_url, '/api/settings/models/preview', method='POST', token=self.token,
                                    body={'fields': initial['fields'], 'hub': hub_direct})
        self.assertFalse(prev_direct['configured'])
        with self.assertRaisesRegex(ValueError, '停用'):
            build_hub_grade_connections(
                normalize_hub_config(hub_direct, initial['fields']),
                {'timeout_seconds': 60, 'parallel_limit': 0},
                'fast',
            )

    def test_r3_p1_4_streaming_error_chunk_with_usage_deducts_tokens_and_enforces_budget(self):
        from unittest.mock import patch
        from core.engine import call_model
        from core.spending import SpendingStop, init_request_runtime

        sse_error_with_usage = [
            b'data: {"id":"chat-err-1","error":{"message":"upstream content filter"},"usage":{"prompt_tokens":80,"completion_tokens":10}}\n',
            b'\n',
            b'data: [DONE]\n',
            b'\n',
        ]

        class _ErrStreamResp:
            status = 200
            headers = {'Content-Type': 'text/event-stream'}

            def __iter__(self):
                return iter(sse_error_with_usage)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        cfg = init_request_runtime({
            'provider': 'Qwen（百炼官方）',
            'protocol': 'openai',
            'url': 'https://dashscope.aliyuncs.com/compatible-mode/v1',
            'model': 'qwen3.8-flash',
            'key': 'sk-sse-err-budget',
            'stream': True,
            'max_calls': 10,
            'token_stop': 50,
            '_meter': {'calls': 0, 'tokens': 0},
        })
        opener = type('_ErrSseOp', (), {'open': lambda self, req, timeout=None: _ErrStreamResp()})()
        with patch('urllib.request.build_opener', return_value=opener):
            _, rec = call_model(cfg, 'stream error with usage', [])
            self.assertTrue(rec.get('error'))
            self.assertEqual(rec['usage']['total_tokens'], 90)
            self.assertEqual(cfg['_meter']['tokens'], 90)
            with self.assertRaises(SpendingStop):
                call_model(cfg, 'must stop immediately after error usage exceeded 50 tokens', [])

    def test_r3_p1_5_keychain_consecutive_write_and_readback_timeouts_preserve_all_new_chunks(self):
        import base64
        import os
        import secrets
        import subprocess
        from types import SimpleNamespace
        from unittest.mock import patch
        from core.local_preferences import LocalPreferences, _keychain_account

        store: dict[str, str] = {}
        deleted_accounts: list[str] = []
        pref_dir = Path(self.tmp.name) / 'kc_double_timeout'
        pref_dir.mkdir(parents=True, exist_ok=True)
        pref_file = pref_dir / 'local_preferences.json'
        master_acct = _keychain_account(pref_file)
        double_timeout = {'armed': False}

        def fake_security(cmd, *, input=None, capture_output=True, text=True, timeout=10):
            if cmd == ['/usr/bin/security', '-i']:
                for line in (input or '').splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    parts = line.split()
                    acct = parts[parts.index('-a') + 1]
                    val = parts[parts.index('-w') + 1]
                    store[acct] = val
                    if double_timeout['armed'] and acct == master_acct:
                        raise subprocess.TimeoutExpired(cmd, timeout)
                return SimpleNamespace(returncode=0, stdout='', stderr='')
            action = cmd[1]
            acct = cmd[cmd.index('-a') + 1]
            if action == 'find-generic-password':
                if double_timeout['armed'] and acct == master_acct:
                    raise subprocess.TimeoutExpired(cmd, timeout)
                if acct not in store:
                    return SimpleNamespace(returncode=44, stdout='', stderr='could not be found')
                return SimpleNamespace(returncode=0, stdout=store[acct] + '\n', stderr='')
            if action == 'delete-generic-password':
                deleted_accounts.append(acct)
                store.pop(acct, None)
                return SimpleNamespace(returncode=0, stdout='', stderr='')
            raise AssertionError(f'Unexpected command: {cmd}')

        with patch.multiple(_local_preferences_mod, os=SimpleNamespace(name='posix'), sys=SimpleNamespace(platform='darwin')), \
             patch('core.local_preferences.subprocess.run', side_effect=fake_security):
            prefs = LocalPreferences(pref_file)
            cfg_v1 = {'fields': {'key': base64.b64encode(secrets.token_bytes(6100)).decode('ascii')}, 'v': 1}
            prefs.save_models(cfg_v1)
            deleted_accounts.clear()

            cfg_v2 = {'fields': {'key': base64.b64encode(secrets.token_bytes(6400)).decode('ascii')}, 'v': 2}
            double_timeout['armed'] = True
            with self.assertRaisesRegex(OSError, '超时'):
                prefs.save_models(cfg_v2)
            # Zero chunks may be deleted when both master write and readback time out!
            self.assertEqual(deleted_accounts, [])

            # Once Keychain stops timing out on restart, all 3 new chunks are present and cfg_v2 loads intact!
            double_timeout['armed'] = False
            self.assertEqual(LocalPreferences(pref_file).load_models(), cfg_v2)

            # A subsequent clean save sweeps the stale v1 chunks so no orphan chunks remain
            cfg_v3 = {'fields': {'key': 'short-v3'}, 'v': 3}
            prefs.save_models(cfg_v3)
            self.assertEqual(list(store.keys()), [master_acct])
            self.assertEqual(LocalPreferences(pref_file).load_models(), cfg_v3)

    def test_r3_p1_6_keychain_read_timeout_on_startup_does_not_crash_create_app(self):
        import os
        import subprocess
        from unittest.mock import patch
        from core.project_store import write_json_atomic
        from server.app import create_app

        ws_dir = Path(self.tmp.name) / 'startup_kc_timeout_ws'
        ws_dir.mkdir(parents=True, exist_ok=True)
        write_json_atomic(ws_dir / 'local_preferences.json', {'models_keychain': 'deadbeef' * 4})

        def timeout_security(cmd, **kwargs):
            raise subprocess.TimeoutExpired(cmd, kwargs.get('timeout', 10))

        with patch.multiple(_local_preferences_mod, os=SimpleNamespace(name='posix'), sys=SimpleNamespace(platform='darwin')), \
             patch('core.local_preferences.subprocess.run', side_effect=timeout_security):
            booted_app = create_app(data_dir=ws_dir)
            sess = booted_app.state.session
            self.assertTrue(sess._model_error)
            state = sess.state_summary()
            self.assertFalse(state['model_configured'])
            models_payload = sess.get_model_settings()
            self.assertTrue(models_payload.get('error'))

    def test_r3_p2_7_interrupted_regrade_reports_live_remaining_review_count(self):
        from unittest.mock import patch
        import fitz

        blank = Path(self.tmp.name) / 'r3_p27_blank.pdf'
        with fitz.open() as doc:
            pg = doc.new_page(width=595, height=842)
            pg.insert_text((72, 72), 'R3 P2-7 Regrade Failure Count')
            pg.insert_text((80, 188), '(     ) 1. A. red   B. blue')
            doc.save(blank)

        student = Path(self.tmp.name) / 'r3_p27_student.pdf'
        with fitz.open(blank) as doc:
            doc[0].insert_text((95, 188), 'A', fontsize=13)
            doc.save(student)

        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)], 'physical': True})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q1', 'page': 1, 'label': '1', 'type': '选择',
                         'prompt': '( ) 1. A. red B. blue', 'answer': 'A', 'rubric': '选 A 得满分',
                         'write_box': [0.145, 0.205, 0.195, 0.235], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        _http_json(self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
                   body={'side': 'fronts', 'paths': [str(student)]})
        _, committed = _http_json(self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
                                  body={'name': 'R3P27Batch'})
        bid = committed['batch_id']

        _http_json(self.base_url, '/api/settings/models', method='PUT', token=self.token,
                   body={'fields': {'mode_flash_key': 'sk-r3p27'}})

        sess = self.app.state.session
        sess.project['layout_engine_version'] = 86
        sess.project['runs'] = [{
            'submission': 0,
            'revision': sess.project['revision'],
            'grading_mode': 'fast',
            'model': 'qwen3.8-flash',
            'provider': 'Qwen（百炼官方）',
            'auto_review_summary': {'attempted': 1, 'resolved': 0, 'remaining': 1},
            'results': [{
                'id': 'Q1',
                'page': 1,
                'label': '1',
                'transcription': 'A或B',
                'is_blank': False,
                'uncertain': True,
                'verdict': 'needs_review',
                'reviewed': False,
                'reason': '字迹存在涂改待复核',
                'mark_box': [0.15, 0.20, 0.20, 0.24],
            }],
        }]

        with patch('server.workflow_ops.grade_with_review', side_effect=RuntimeError('模拟重批中途断网')):
            s_g, task = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST', token=self.token,
                                   body={'mode': 'fast'})
            self.assertEqual(s_g, 200)
            snap = self._wait_task(task['id'])
            self.assertEqual(snap['status'], 'done')
            self.assertEqual(snap['result']['completed'], 0)
            self.assertEqual(snap['result']['failed'], 1)
            self.assertEqual(snap['result']['remaining'], 1)

        out_dir = Path(self.tmp.name) / 'r3_p27_out'
        s_pdf, _ = _http_json(self.base_url, '/api/print/face-pdf', method='POST', token=self.token,
                              body={'batch_id': bid, 'side': 1, 'action': 'export', 'folder': str(out_dir)})
        self.assertEqual(s_pdf, 400)

    def test_r4_p1_1_partial_regrade_with_switched_reviewer_preserves_other_question_arbitration(self):
        from unittest.mock import patch
        import fitz

        blank = Path(self.tmp.name) / 'r4_p11_blank.pdf'
        with fitz.open() as doc:
            pg = doc.new_page(width=595, height=842)
            pg.insert_text((72, 72), 'R4 P1-1 Cross-Model Partial Regrade')
            pg.insert_text((80, 188), '1. Water conservation: ______________________')
            pg.insert_text((80, 268), '(     ) 2. A. sun   B. moon')
            doc.save(blank)

        student = Path(self.tmp.name) / 'r4_p11_student.pdf'
        with fitz.open(blank) as doc:
            doc[0].insert_text((240, 188), 'It saves water', fontsize=12)
            doc[0].insert_text((95, 268), 'A', fontsize=12)
            doc.save(student)

        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)], 'physical': True})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q1', 'page': 1, 'label': '1', 'type': '简答',
                         'prompt': 'Water conservation', 'answer': 'It saves water',
                         'rubric': '答出节约用水得满分，浪费水不得分',
                         'write_box': [0.38, 0.19, 0.85, 0.25], 'confirm': True})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q2', 'page': 1, 'label': '2', 'type': '选择',
                         'prompt': '( ) 2. A. sun B. moon', 'answer': 'A', 'rubric': '选 A 得满分',
                         'write_box': [0.145, 0.30, 0.195, 0.335], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        _http_json(self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
                   body={'side': 'fronts', 'paths': [str(student)]})
        _, committed = _http_json(self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
                                  body={'name': 'R4P11Batch'})
        bid = committed['batch_id']

        _, initial = _http_json(self.base_url, '/api/settings/models', token=self.token)
        hub = json.loads(json.dumps(initial['hub']))
        hub['enabled'] = True
        hub['preset'] = 'custom_stages'
        hub['active_vendor'] = 'gemini'
        hub['vendors']['gemini']['key'] = 'AIza-r4p11'
        hub['vendors']['gemini']['model'] = 'gemini-3.5-flash'
        hub['vendors']['openai']['key'] = 'sk-oai-r4p11'
        hub['vendors']['openai']['model'] = 'gpt-6-luna'
        hub['vendors']['anthropic']['key'] = 'sk-ant-r4p11'
        hub['vendors']['anthropic']['model'] = 'claude-sonnet-5-5'
        hub['stages'] = {
            'analyze': {'vendor': 'gemini', 'model': 'gemini-3.5-flash', 'thinking': 'low', 'vision': 'auto'},
            'primary': {'vendor': 'gemini', 'model': 'gemini-3.5-flash', 'thinking': 'off', 'vision': 'auto'},
            'review': {'vendor': 'openai', 'model': 'gpt-6-luna', 'thinking': 'off', 'vision': 'auto'},
            'judge': {'vendor': 'anthropic', 'model': 'claude-sonnet-5-5', 'thinking': 'low', 'vision': 'auto'},
        }
        _http_json(self.base_url, '/api/settings/models', method='PUT', token=self.token,
                   body={'fields': initial['fields'], 'hub': hub})

        sess = self.app.state.session
        sub_page = sess.project['submissions'][0]['pages'][0]
        fake_aligned = {1: (sub_page, {'alignment_checked': True})}
        fake_ink = {
            'Q1': {'ink_state': 'ink', 'ink_bbox': [0.42, 0.20, 0.72, 0.24], 'ink_core_fraction': 1.0},
            'Q2': {'ink_state': 'ink', 'ink_bbox': [0.155, 0.308, 0.175, 0.328], 'ink_core_fraction': 1.0},
        }
        requested_qids: list[list[str]] = []

        def _extract_qids_from_prompt(prompt: str) -> list[str]:
            out = []
            for qid in ('Q1', 'Q2'):
                if f'"{qid}"' in prompt:
                    out.append(qid)
            return out

        def fake_transport(cfg, prompt, pages):
            model_name = cfg.get('model', '')
            qids = _extract_qids_from_prompt(prompt)
            if pages:
                requested_qids.append(qids)
                items = []
                for qid in qids:
                    if qid == 'Q1':
                        # Gemini & Claude read 'It saves water' (correct); OpenAI reads 'It wastes water' (conflict -> Claude breaks tie!)
                        txt = 'It wastes water' if 'gpt-' in model_name else 'It saves water'
                        items.append({
                            'id': 'Q1', 'transcription': txt, 'is_blank': False, 'uncertain': False,
                            'answer_bbox': [0.42, 0.20, 0.72, 0.24], 'number_bbox': [0.12, 0.20, 0.16, 0.24],
                            'teacher_marks': '', 'note': '',
                        })
                    elif qid == 'Q2':
                        items.append({
                            'id': 'Q2', 'transcription': 'A', 'is_blank': False, 'uncertain': False,
                            'answer_bbox': [0.155, 0.308, 0.175, 0.328], 'number_bbox': [0.20, 0.305, 0.22, 0.328],
                            'teacher_marks': '', 'note': '',
                        })
                out = json.dumps({'items': items})
            else:
                verdict = 'incorrect' if 'It wastes water' in prompt else 'correct'
                out = json.dumps({'items': [{'id': 'Q1', 'verdict': verdict, 'reason': '语义评分'}]})
            return out, {'http_status': 200, 'finish_reason': 'stop', 'usage': {'total_tokens': 25}, 'seconds': 0.02}

        with patch('core.scan_alignment.prepare_submission', return_value=fake_aligned), \
             patch('core.ink.analyze_ink', return_value=fake_ink), \
             patch('core.local_choice.local_choice', return_value=None), \
             patch('core.model_registry.call_gemini_network', side_effect=lambda cfg, p, imgs, sys: fake_transport(cfg, p, imgs)), \
             patch('core.model_registry.call_anthropic_network', side_effect=lambda cfg, p, imgs, sys: fake_transport(cfg, p, imgs)), \
             patch('core.engine._call_model_network', side_effect=fake_transport):
            _, t1 = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST', token=self.token,
                               body={'mode': 'precise', 'full': True})
            snap1 = self._wait_task(t1['id'])
            self.assertEqual(snap1['status'], 'done')
            self.assertEqual(snap1['result']['remaining'], 0)

        run1 = sess.project['runs'][0]
        by_id1 = {r['id']: r for r in run1['results']}
        self.assertEqual(by_id1['Q1']['verdict'], 'correct')
        self.assertEqual(by_id1['Q2']['verdict'], 'correct')
        self.assertEqual(run1['precision_review']['items']['Q1']['state'], 'resolved')
        out_dir = Path(self.tmp.name) / 'r4_p11_out'
        self.assertEqual(
            _http_json(self.base_url, '/api/print/face-pdf', method='POST', token=self.token,
                       body={'batch_id': bid, 'side': 1, 'action': 'export', 'folder': str(out_dir)})[0],
            200,
        )

        # Now adjust ONLY Q2's write_box and switch Stage 3 review to Claude!
        _http_json(self.base_url, '/api/questions/Q2', method='PUT', token=self.token,
                   body={'write_box': [0.140, 0.298, 0.200, 0.338], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        hub['stages']['review'] = {'vendor': 'anthropic', 'model': 'claude-sonnet-5-5', 'thinking': 'off', 'vision': 'auto'}
        _http_json(self.base_url, '/api/settings/models', method='PUT', token=self.token,
                   body={'fields': initial['fields'], 'hub': hub})

        requested_qids.clear()
        with patch('core.scan_alignment.prepare_submission', return_value=fake_aligned), \
             patch('core.ink.analyze_ink', return_value=fake_ink), \
             patch('core.local_choice.local_choice', return_value=None), \
             patch('core.model_registry.call_gemini_network', side_effect=lambda cfg, p, imgs, sys: fake_transport(cfg, p, imgs)), \
             patch('core.model_registry.call_anthropic_network', side_effect=lambda cfg, p, imgs, sys: fake_transport(cfg, p, imgs)), \
             patch('core.engine._call_model_network', side_effect=fake_transport):
            _, t2 = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST', token=self.token,
                               body={'mode': 'precise'})
            snap2 = self._wait_task(t2['id'])
            self.assertEqual(snap2['status'], 'done')
            self.assertEqual(snap2['result']['remaining'], 0)

        # Confirm ONLY Q2 was sent during partial regrade
        self.assertTrue(requested_qids)
        for q_batch in requested_qids:
            self.assertEqual(q_batch, ['Q2'])

        # Q1's valid Claude 3rd-pass arbitration (against Gemini + GPT) MUST remain valid!
        proj_path = Path(self.tmp.name) / 'r4_p11_reopen.gradedesk.json'
        _http_json(self.base_url, '/api/projects/save', method='POST', token=self.token, body={'path': str(proj_path)})
        _http_json(self.base_url, '/api/projects/open', method='POST', token=self.token, body={'path': str(proj_path)})

        run2 = sess.project['runs'][0]
        by_id2 = {r['id']: r for r in run2['results']}
        self.assertEqual(by_id2['Q1']['verdict'], 'correct')
        self.assertTrue(by_id2['Q1']['reviewed'])
        self.assertEqual(by_id2['Q2']['verdict'], 'correct')
        self.assertTrue(by_id2['Q2']['reviewed'])
        self.assertEqual(run2['auto_review_summary']['remaining'], 0)
        s_pdf2, _ = _http_json(self.base_url, '/api/print/face-pdf', method='POST', token=self.token,
                               body={'batch_id': bid, 'side': 1, 'action': 'export', 'folder': str(out_dir)})
        self.assertEqual(s_pdf2, 200)

    def test_r4_p1_2_batch_budget_exhaustion_reports_unprocessed_count_and_stop_reason(self):
        from unittest.mock import patch
        import fitz

        blank = Path(self.tmp.name) / 'r4_p12_blank.pdf'
        with fitz.open() as doc:
            pg = doc.new_page(width=595, height=842)
            pg.insert_text((72, 72), 'R4 P1-2 Batch Budget Stop')
            pg.insert_text((80, 188), '(     ) 1. A. yes   B. no')
            doc.save(blank)

        student_paths = []
        for idx in range(10):
            sp = Path(self.tmp.name) / f'r4_p12_student_{idx}.pdf'
            with fitz.open(blank) as doc:
                doc[0].insert_text((95, 188), 'A', fontsize=12)
                doc.save(sp)
            student_paths.append(str(sp))

        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)], 'physical': True})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q1', 'page': 1, 'label': '1', 'type': '选择',
                         'prompt': '( ) 1. A. yes B. no', 'answer': 'A', 'rubric': '选 A 得满分',
                         'write_box': [0.145, 0.205, 0.195, 0.235], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        _http_json(self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
                   body={'side': 'fronts', 'paths': student_paths})
        _, committed = _http_json(self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
                                  body={'name': 'R4P12Batch10'})
        bid = committed['batch_id']

        _, initial = _http_json(self.base_url, '/api/settings/models', token=self.token)
        hub = json.loads(json.dumps(initial['hub']))
        hub['enabled'] = True
        hub['preset'] = 'cross_family'
        hub['active_vendor'] = 'gemini'
        hub['secondary_vendor'] = 'openai'
        hub['vendors']['gemini']['key'] = 'AIza-r4p12'
        hub['vendors']['gemini']['model'] = 'gemini-3.5-flash'
        hub['vendors']['openai']['key'] = 'sk-oai-r4p12'
        hub['vendors']['openai']['model'] = 'gpt-6-luna'
        _http_json(self.base_url, '/api/settings/models', method='PUT', token=self.token, body={
            'fields': {**initial['fields'], 'parallel_limit': '1', 'call_limit': '1'},
            'hub': hub,
        })

        sess = self.app.state.session
        sub_page = sess.project['submissions'][0]['pages'][0]
        fake_aligned = {1: (sub_page, {'alignment_checked': True})}
        fake_ink = {'Q1': {'ink_state': 'ink', 'ink_bbox': [0.155, 0.212, 0.175, 0.228], 'ink_core_fraction': 1.0}}

        def one_call_transport(cfg, prompt, pages):
            out = json.dumps({'items': [{
                'id': 'Q1', 'transcription': 'A', 'is_blank': False, 'uncertain': False,
                'answer_bbox': [0.155, 0.212, 0.175, 0.228], 'number_bbox': [0.20, 0.21, 0.22, 0.23],
                'teacher_marks': '', 'note': '',
            }]})
            return out, {'http_status': 200, 'finish_reason': 'stop', 'usage': {'total_tokens': 15}, 'seconds': 0.01}

        with patch('core.scan_alignment.prepare_submission', return_value=fake_aligned), \
             patch('core.ink.analyze_ink', return_value=fake_ink), \
             patch('core.local_choice.local_choice', return_value=None), \
             patch('core.model_registry.call_gemini_network', side_effect=lambda cfg, p, imgs, sys: one_call_transport(cfg, p, imgs)), \
             patch('core.engine._call_model_network', side_effect=one_call_transport):
            s_g, task = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST', token=self.token,
                                   body={'mode': 'precise'})
            self.assertEqual(s_g, 200)
            snap = self._wait_task(task['id'])

        self.assertEqual(snap['status'], 'done')
        self.assertEqual(snap['result']['total'], 10)
        self.assertEqual(snap['result']['completed'], 1)
        self.assertEqual(snap['result']['failed'], 0)
        self.assertEqual(snap['result']['unprocessed'], 9)
        self.assertEqual(snap['result']['stop_reason'], 'budget_reached')
        self.assertLess(snap['progress'], 1.0)
        self.assertNotEqual(snap['message'], '已完成')
        self.assertIn('剩余 9 份未批改', snap['message'])
        self.assertEqual(len(sess.project['runs']), 1)

    def test_r4_p1_3_split_chunks_zero_tail_empty_outer_and_http_429_multiline_sse_enforce_token_budget(self):
        import io
        import urllib.error
        from email.message import Message
        from unittest.mock import patch
        from core.engine import call_model
        from core.spending import SpendingStop, init_request_runtime

        def _make_cfg(stream=True):
            return init_request_runtime({
                'provider': 'Qwen（百炼官方）',
                'protocol': 'openai',
                'url': 'https://dashscope.aliyuncs.com/compatible-mode/v1',
                'model': 'qwen3.8-flash',
                'key': 'sk-r4-p13',
                'stream': stream,
                'max_calls': 10,
                'token_stop': 50,
                '_meter': {'calls': 0, 'tokens': 0},
            })

        class _LinesResp:
            status = 200
            headers = {'Content-Type': 'text/event-stream'}

            def __init__(self, lines):
                self._buf = io.BytesIO(b''.join(lines))

            def __iter__(self):
                return iter(self._buf)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        # Case 1: Input (80) and output (10) usage split across two separate SSE chunks
        split_lines = [
            b'data: {"id":"c1","choices":[{"index":0,"delta":{"content":"{\\"ok\\":true}"},"finish_reason":null}],"usage":{"prompt_tokens":80}}\n\n',
            b'data: {"id":"c1","choices":[{"index":0,"delta":{},"finish_reason":"stop"}],"usage":{"completion_tokens":10}}\n\n',
            b'data: [DONE]\n\n',
        ]
        cfg1 = _make_cfg(stream=True)
        op1 = type('_Op1', (), {'open': lambda self, req, timeout=None: _LinesResp(split_lines)})()
        with patch('urllib.request.build_opener', return_value=op1):
            _, rec1 = call_model(cfg1, 'split usage', [])
            self.assertEqual(rec1['usage']['total_tokens'], 90)
            self.assertEqual(cfg1['_meter']['tokens'], 90)
            with self.assertRaises(SpendingStop):
                call_model(cfg1, 'must stop after split 90 tokens', [])

        # Case 2: Full usage (90) followed by trailing zero-usage chunk
        zero_tail_lines = [
            b'data: {"id":"c2","choices":[{"index":0,"delta":{"content":"{\\"ok\\":true}"},"finish_reason":"stop"}],"usage":{"prompt_tokens":80,"completion_tokens":10,"total_tokens":90}}\n\n',
            b'data: {"id":"c2","choices":[],"usage":{"prompt_tokens":0,"completion_tokens":0,"total_tokens":0}}\n\n',
            b'data: [DONE]\n\n',
        ]
        cfg2 = _make_cfg(stream=True)
        op2 = type('_Op2', (), {'open': lambda self, req, timeout=None: _LinesResp(zero_tail_lines)})()
        with patch('urllib.request.build_opener', return_value=op2):
            _, rec2 = call_model(cfg2, 'zero tail', [])
            self.assertEqual(rec2['usage']['total_tokens'], 90)
            self.assertEqual(cfg2['_meter']['tokens'], 90)
            with self.assertRaises(SpendingStop):
                call_model(cfg2, 'must stop after zero-tail 90 tokens', [])

        # Case 3: Outer usage={} while error object carries complete usage (both SSE & JSON)
        empty_outer_lines = [
            b'data: {"id":"c3","usage":{},"error":{"message":"upstream abort","usage":{"prompt_tokens":80,"completion_tokens":10}}}\n\n',
            b'data: [DONE]\n\n',
        ]
        cfg3 = _make_cfg(stream=True)
        op3 = type('_Op3', (), {'open': lambda self, req, timeout=None: _LinesResp(empty_outer_lines)})()
        with patch('urllib.request.build_opener', return_value=op3):
            _, rec3 = call_model(cfg3, 'empty outer usage', [])
            self.assertEqual(rec3['usage']['total_tokens'], 90)
            self.assertEqual(cfg3['_meter']['tokens'], 90)
            with self.assertRaises(SpendingStop):
                call_model(cfg3, 'must stop after error.usage 90 tokens', [])

        # Case 4: HTTP 429 returning multi-line SSE usage event
        multiline_sse_429 = (
            b'event: error\n'
            b'data: {\n'
            b'data:   "error": {"message": "rate limit after generation"},\n'
            b'data:   "usage": {"prompt_tokens": 80,\n'
            b'data:             "completion_tokens": 10}\n'
            b'data: }\n\n'
            b'data: [DONE]\n\n'
        )
        hdrs = Message()
        hdrs['Content-Type'] = 'text/event-stream'

        def raise_429(self, req, timeout=None):
            raise urllib.error.HTTPError(req.full_url, 429, 'Too Many Requests', hdrs, io.BytesIO(multiline_sse_429))

        cfg4 = _make_cfg(stream=True)
        op4 = type('_Op4', (), {'open': raise_429})()
        with patch('urllib.request.build_opener', return_value=op4):
            _, rec4 = call_model(cfg4, 'http 429 multiline sse', [])
            self.assertEqual(rec4['http_status'], 429)
            self.assertEqual(rec4['usage']['total_tokens'], 90)
            self.assertEqual(cfg4['_meter']['tokens'], 90)
            with self.assertRaises(SpendingStop):
                call_model(cfg4, 'must stop after HTTP 429 multiline SSE 90 tokens', [])

        # Bonus check: Cumulative usage chunks (80+5=85 then 80+10=90) must record 90, NOT double-count 175!
        cum_lines = [
            b'data: {"id":"c5","choices":[{"index":0,"delta":{"content":"{\\"ok\\":"},"finish_reason":null}],"usage":{"prompt_tokens":80,"completion_tokens":5,"total_tokens":85}}\n\n',
            b'data: {"id":"c5","choices":[{"index":0,"delta":{"content":"true}"},"finish_reason":"stop"}],"usage":{"prompt_tokens":80,"completion_tokens":10,"total_tokens":90}}\n\n',
            b'data: [DONE]\n\n',
        ]
        cfg5 = _make_cfg(stream=True)
        op5 = type('_Op5', (), {'open': lambda self, req, timeout=None: _LinesResp(cum_lines)})()
        with patch('urllib.request.build_opener', return_value=op5):
            _, rec5 = call_model(cfg5, 'cumulative chunks', [])
            self.assertEqual(rec5['usage']['total_tokens'], 90)
            self.assertEqual(cfg5['_meter']['tokens'], 90)

    def test_r4_p1_4_keychain_early_chunk_timeout_and_first_short_save_timeout_leave_zero_orphans(self):
        import base64
        import os
        import secrets
        import subprocess
        from types import SimpleNamespace
        from unittest.mock import patch
        from core.local_preferences import LocalPreferences, _keychain_account

        # Part A: Chunk #2 (idx=1) writes to simulated Keychain and immediately times out before returning!
        store: dict[str, str] = {}
        pref_dir = Path(self.tmp.name) / 'kc_early_chunk_timeout'
        pref_dir.mkdir(parents=True, exist_ok=True)
        pref_file = pref_dir / 'local_preferences.json'
        master_acct = _keychain_account(pref_file)
        trap = {'chunk_idx_1_timeout': False, 'delete_also_timeout_once': False}

        def fake_security_a(cmd, *, input=None, capture_output=True, text=True, timeout=10):
            if cmd == ['/usr/bin/security', '-i']:
                for line in (input or '').splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    parts = line.split()
                    acct = parts[parts.index('-a') + 1]
                    val = parts[parts.index('-w') + 1]
                    store[acct] = val
                    if trap['chunk_idx_1_timeout'] and acct.endswith(':1'):
                        trap['chunk_idx_1_timeout'] = False
                        raise subprocess.TimeoutExpired(cmd, timeout)
                return SimpleNamespace(returncode=0, stdout='', stderr='')
            action = cmd[1]
            acct = cmd[cmd.index('-a') + 1]
            if action == 'find-generic-password':
                if acct not in store:
                    return SimpleNamespace(returncode=44, stdout='', stderr='could not be found')
                return SimpleNamespace(returncode=0, stdout=store[acct] + '\n', stderr='')
            if action == 'delete-generic-password':
                if trap['delete_also_timeout_once'] and acct.endswith(':1'):
                    trap['delete_also_timeout_once'] = False
                    raise subprocess.TimeoutExpired(cmd, timeout)
                store.pop(acct, None)
                return SimpleNamespace(returncode=0, stdout='', stderr='')
            raise AssertionError(f'Unexpected command: {cmd}')

        with patch.multiple(_local_preferences_mod, os=SimpleNamespace(name='posix'), sys=SimpleNamespace(platform='darwin')), \
             patch('core.local_preferences.subprocess.run', side_effect=fake_security_a):
            prefs = LocalPreferences(pref_file)
            cfg_v1 = {'fields': {'key': base64.b64encode(secrets.token_bytes(6200)).decode('ascii')}, 'v': 1}
            prefs.save_models(cfg_v1)
            v1_keys = set(store.keys())

            # Sub-test A1: Chunk #2 writes then times out -> rollback immediately deletes both chunk 0 and chunk 1!
            cfg_v2 = {'fields': {'key': base64.b64encode(secrets.token_bytes(6500)).decode('ascii')}, 'v': 2}
            trap['chunk_idx_1_timeout'] = True
            with self.assertRaisesRegex(OSError, '超时'):
                prefs.save_models(cfg_v2)
            self.assertEqual(LocalPreferences(pref_file).load_models(), cfg_v1)
            self.assertEqual(set(store.keys()), v1_keys, 'Zero orphan chunks may remain after chunk-2 write timeout!')

            # Sub-test A2: Even if rollback delete ALSO timed out on chunk #2, next save / short save / clear_models sweeps it!
            trap['chunk_idx_1_timeout'] = True
            trap['delete_also_timeout_once'] = True
            with self.assertRaisesRegex(OSError, '超时'):
                prefs.save_models(cfg_v2)
            self.assertEqual(LocalPreferences(pref_file).load_models(), cfg_v1)
            short_cfg = {'fields': {'key': 'short-clean'}, 'v': 3}
            prefs.save_models(short_cfg)
            self.assertEqual(set(store.keys()), {master_acct})
            prefs.clear_models()
            self.assertEqual(store, {})

        # Part B: First-time short config save where master writes and then times out
        store_b: dict[str, str] = {}
        pref_file_b = pref_dir / 'fresh_short_preferences.json'
        master_b = _keychain_account(pref_file_b)
        short_trap = {'write_timeout': True, 'post_write_read_timeout': True}

        def fake_security_b(cmd, *, input=None, capture_output=True, text=True, timeout=10):
            if cmd == ['/usr/bin/security', '-i']:
                for line in (input or '').splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    parts = line.split()
                    acct = parts[parts.index('-a') + 1]
                    val = parts[parts.index('-w') + 1]
                    store_b[acct] = val
                    if short_trap['write_timeout'] and acct == master_b:
                        short_trap['write_timeout'] = False
                        raise subprocess.TimeoutExpired(cmd, timeout)
                return SimpleNamespace(returncode=0, stdout='', stderr='')
            action = cmd[1]
            acct = cmd[cmd.index('-a') + 1]
            if action == 'find-generic-password':
                if short_trap['post_write_read_timeout'] and acct == master_b and master_b in store_b:
                    short_trap['post_write_read_timeout'] = False
                    raise subprocess.TimeoutExpired(cmd, timeout)
                if acct not in store_b:
                    return SimpleNamespace(returncode=44, stdout='', stderr='could not be found')
                return SimpleNamespace(returncode=0, stdout=store_b[acct] + '\n', stderr='')
            if action == 'delete-generic-password':
                store_b.pop(acct, None)
                return SimpleNamespace(returncode=0, stdout='', stderr='')
            raise AssertionError(f'Unexpected command: {cmd}')

        with patch.multiple(_local_preferences_mod, os=SimpleNamespace(name='posix'), sys=SimpleNamespace(platform='darwin')), \
             patch('core.local_preferences.subprocess.run', side_effect=fake_security_b):
            prefs_b = LocalPreferences(pref_file_b)
            first_short = {'fields': {'mode_flash_key': 'sk-first-short'}}
            # B1: Consecutive write + post-write readback timeout raises OSError, yet restart loads intact & clear_models wipes store!
            with self.assertRaisesRegex(OSError, '超时'):
                prefs_b.save_models(first_short)
            restarted_b = LocalPreferences(pref_file_b)
            self.assertEqual(restarted_b.load_models(), first_short)
            restarted_b.clear_models()
            self.assertEqual(store_b, {})

            # B2: Write timeout with working post-write readback auto-recovers & clear_models wipes store!
            pref_file_b2 = pref_dir / 'fresh_short_preferences_2.json'
            master_b = _keychain_account(pref_file_b2)
            short_trap['write_timeout'] = True
            short_trap['post_write_read_timeout'] = False
            prefs_b2 = LocalPreferences(pref_file_b2)
            prefs_b2.save_models(first_short)
            self.assertEqual(LocalPreferences(pref_file_b2).load_models(), first_short)
            prefs_b2.clear_models()
            self.assertEqual(store_b, {})

    def test_r4_p2_1_reopened_duplicate_arbitration_project_invalidates_historical_print_job(self):
        import fitz

        blank = Path(self.tmp.name) / 'r4_p21_blank.pdf'
        with fitz.open() as doc:
            pg = doc.new_page(width=595, height=842)
            pg.insert_text((72, 72), 'R4 P2-1 Historical Print Job')
            pg.insert_text((80, 188), '(     ) 1. A. one   B. two')
            doc.save(blank)

        student = Path(self.tmp.name) / 'r4_p21_student.pdf'
        with fitz.open(blank) as doc:
            doc[0].insert_text((95, 188), 'A', fontsize=12)
            doc.save(student)

        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)], 'physical': True})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q1', 'page': 1, 'label': '1', 'type': '选择',
                         'prompt': '( ) 1. A. one B. two', 'answer': 'A', 'rubric': '选 A 得满分',
                         'write_box': [0.145, 0.205, 0.195, 0.235], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        _http_json(self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
                   body={'side': 'fronts', 'paths': [str(student)]})
        _, committed = _http_json(self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
                                  body={'name': 'R4P21Batch'})
        bid = committed['batch_id']

        proj_path = Path(self.tmp.name) / 'r4_p21_hist_print.gradedesk.json'
        _http_json(self.base_url, '/api/projects/save', method='POST', token=self.token, body={'path': str(proj_path)})

        disk_raw = json.loads(proj_path.read_text(encoding='utf-8'))
        rev = disk_raw['revision']
        disk_raw['runs'] = [{
            'submission': 0,
            'revision': rev,
            'grading_mode': 'precise',
            'model': 'gpt-4.1-mini',
            'provider': 'OpenAI 官方',
            'auto_review_summary': {'attempted': 2, 'resolved': 1, 'remaining': 0},
            'results': [{
                'id': 'Q1', 'page': 1, 'label': '1', 'transcription': 'A',
                'is_blank': False, 'uncertain': False, 'verdict': 'correct',
                'reviewed': True, 'auto_approved': True, 'reason': '旧版重复三审通过',
                'mark_box': [0.15, 0.20, 0.20, 0.24],
            }],
            'dual_review': {
                'scope': 'all',
                'reviewer': {'model': 'gemini-3.5-flash', 'provider': 'Google Gemini'},
                'items': {
                    'Q1': {
                        'state': 'conflict',
                        'first': {'transcription': 'A', 'verdict': 'correct', 'uncertain': False},
                        'second': {'transcription': 'B', 'verdict': 'incorrect', 'uncertain': False},
                    },
                },
            },
            'precision_review': {
                'model': {'model': 'openai/gpt-4.1-mini-2025-04-14', 'provider': 'OpenRouter'},
                'items': {
                    'Q1': {
                        'state': 'resolved',
                        'third': {'transcription': 'A', 'verdict': 'correct', 'uncertain': False},
                    },
                },
            },
        }]
        disk_raw['print_jobs'] = [{
            'id': 'hist-job-dup-arb',
            'batch_id': bid,
            'side': 1,
            'mode': 'simplex',
            'path': str(Path(self.tmp.name) / 'old_exported.pdf'),
            'order': ['第1份'],
            'status': '已导出未确认打印',
            'revision': rev,
            'sha256': '00' * 32,
        }]
        proj_path.write_text(json.dumps(disk_raw, ensure_ascii=False), encoding='utf-8')

        s_open, _ = _http_json(self.base_url, '/api/projects/open', method='POST', token=self.token,
                               body={'path': str(proj_path), 'discard_unsaved': True})
        self.assertEqual(s_open, 200)
        sess = self.app.state.session
        self.assertEqual(sess.project['runs'][0]['results'][0]['verdict'], 'needs_review')
        self.assertTrue(sess.project['print_jobs'][0].get('stale'))

        s_conf, _ = _http_json(self.base_url, '/api/print/jobs/hist-job-dup-arb/confirm', method='POST', token=self.token)
        self.assertEqual(s_conf, 400)
        self.assertNotEqual(sess.project['print_jobs'][0]['status'], '教师确认完成')

    def test_r4_p2_2_answer_revision_bump_followed_by_failed_regrade_reports_legacy_remaining_and_incomplete(self):
        from unittest.mock import patch
        import fitz

        blank = Path(self.tmp.name) / 'r4_p22_blank.pdf'
        with fitz.open() as doc:
            pg = doc.new_page(width=595, height=842)
            pg.insert_text((72, 72), 'R4 P2-2 Revision Bump Regrade Fail')
            pg.insert_text((80, 188), '(     ) 1. A. cat   B. dog')
            doc.save(blank)

        student = Path(self.tmp.name) / 'r4_p22_student.pdf'
        with fitz.open(blank) as doc:
            doc[0].insert_text((95, 188), 'A', fontsize=12)
            doc.save(student)

        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)], 'physical': True})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q1', 'page': 1, 'label': '1', 'type': '选择',
                         'prompt': '( ) 1. A. cat B. dog', 'answer': 'A', 'rubric': '选 A 得满分',
                         'write_box': [0.145, 0.205, 0.195, 0.235], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        _http_json(self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
                   body={'side': 'fronts', 'paths': [str(student)]})
        _, committed = _http_json(self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
                                  body={'name': 'R4P22Batch'})
        bid = committed['batch_id']
        _http_json(self.base_url, '/api/settings/models', method='PUT', token=self.token,
                   body={'fields': {'mode_flash_key': 'sk-r4p22'}})

        sess = self.app.state.session
        sess.project['layout_engine_version'] = 86
        rev0 = sess.project['revision']
        sess.project['runs'] = [{
            'submission': 0,
            'revision': rev0,
            'grading_mode': 'fast',
            'model': 'qwen3.8-flash',
            'provider': 'Qwen（百炼官方）',
            'auto_review_summary': {'attempted': 1, 'resolved': 0, 'remaining': 1},
            'results': [{
                'id': 'Q1', 'page': 1, 'label': '1', 'transcription': 'A或B',
                'is_blank': False, 'uncertain': True, 'verdict': 'needs_review',
                'reviewed': False, 'reason': '涂改待复核',
                'mark_box': [0.15, 0.20, 0.20, 0.24],
            }],
        }]

        # Bump project revision by changing Q1's reference answer from A to B!
        _http_json(self.base_url, '/api/questions/Q1', method='PUT', token=self.token,
                   body={'answer': 'B', 'rubric': '选 B 得满分', 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        self.assertGreater(sess.project['revision'], rev0)

        with patch('server.workflow_ops.grade_with_review', side_effect=RuntimeError('修改答案后重批失败')):
            s_g, task = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST', token=self.token,
                                   body={'mode': 'fast'})
            self.assertEqual(s_g, 200)
            snap = self._wait_task(task['id'])

        self.assertEqual(snap['status'], 'done')
        self.assertEqual(snap['result']['completed'], 0)
        self.assertEqual(snap['result']['failed'], 1)
        self.assertEqual(snap['result']['remaining'], 1)
        self.assertEqual(snap['result']['current_remaining'], 0)
        self.assertEqual(snap['result']['legacy_remaining'], 1)
        self.assertEqual(snap['result']['incomplete_regrade'], 1)

    def test_r5_p1_1_default_auto_concurrency_budget_stop_never_counts_unstarted_placeholder_papers(self):
        from threading import Lock
        from unittest.mock import patch
        import fitz
        from core.app_state import WORKING

        for paper_count in (5, 10):
            with self.subTest(paper_count=paper_count):
                _http_json(self.base_url, '/api/projects/new', method='POST', token=self.token,
                           body={'discard_unsaved': True})
                blank = Path(self.tmp.name) / f'r5_p11_blank_{paper_count}.pdf'
                with fitz.open() as doc:
                    pg = doc.new_page(width=595, height=842)
                    pg.insert_text((72, 72), f'R5 P1-1 Auto Concurrency ({paper_count})')
                    pg.insert_text((80, 188), '(     ) 1. A. yes   B. no')
                    doc.save(blank)

                student_paths = []
                for idx in range(paper_count):
                    sp = Path(self.tmp.name) / f'r5_p11_student_{paper_count}_{idx}.pdf'
                    with fitz.open(blank) as doc:
                        # Distinct handwriting placement/stroke inside write_box so every sheet's crop hash is unique
                        doc[0].insert_text((89 + idx * 1.3, 187 + (idx % 4) * 0.8), 'A', fontsize=11 + (idx % 3) * 0.4)
                        doc.save(sp)
                    student_paths.append(str(sp))

                _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                           body={'kind': 'blank', 'paths': [str(blank)], 'physical': True})
                _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                           body={'id': 'Q1', 'page': 1, 'label': '1', 'type': '选择',
                                 'prompt': '( ) 1. A. yes B. no', 'answer': 'A', 'rubric': '选 A 得满分',
                                 'write_box': [0.145, 0.205, 0.195, 0.235], 'confirm': True})
                _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
                _http_json(self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
                           body={'side': 'fronts', 'paths': student_paths})
                _, committed = _http_json(self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
                                          body={'name': f'R5P11_{paper_count}'})
                bid = committed['batch_id']

                _, initial = _http_json(self.base_url, '/api/settings/models', token=self.token)
                hub = json.loads(json.dumps(initial['hub']))
                hub['enabled'] = True
                hub['preset'] = 'cross_family'
                hub['active_vendor'] = 'gemini'
                hub['secondary_vendor'] = 'openai'
                hub['vendors']['gemini']['key'] = 'AIza-r5p11'
                hub['vendors']['gemini']['model'] = 'gemini-3.5-flash'
                hub['vendors']['openai']['key'] = 'sk-oai-r5p11'
                hub['vendors']['openai']['model'] = 'gpt-6-luna'
                # Use software DEFAULT automatic concurrency ('自动') + call_limit='1'!
                _http_json(self.base_url, '/api/settings/models', method='PUT', token=self.token, body={
                    'fields': {**initial['fields'], 'parallel_limit': '自动', 'call_limit': '1'},
                    'hub': hub,
                })

                call_counter = {'n': 0}
                call_lock = Lock()
                fake_ink = {'Q1': {'ink_state': 'ink', 'ink_bbox': [0.155, 0.212, 0.175, 0.228], 'ink_core_fraction': 1.0}}

                def fake_prepare(templates, sub, planned, progress):
                    return {1: (sub['pages'][0], {'alignment_checked': True})}

                def fake_transport(cfg, prompt, pages):
                    with call_lock:
                        call_counter['n'] += 1
                    out = json.dumps({'items': [{
                        'id': 'Q1', 'transcription': 'A', 'is_blank': False, 'uncertain': False,
                        'answer_bbox': [0.155, 0.212, 0.175, 0.228], 'number_bbox': [0.20, 0.21, 0.22, 0.23],
                        'teacher_marks': '', 'note': '',
                    }]})
                    return out, {'http_status': 200, 'finish_reason': 'stop', 'usage': {'total_tokens': 15}, 'seconds': 0.02}

                with patch('core.scan_alignment.prepare_submission', side_effect=fake_prepare), \
                     patch('core.ink.analyze_ink', return_value=fake_ink), \
                     patch('core.local_choice.local_choice', return_value=None), \
                     patch('core.model_registry.call_gemini_network', side_effect=lambda cfg, p, imgs, sys: fake_transport(cfg, p, imgs)), \
                     patch('core.engine._call_model_network', side_effect=fake_transport):
                    s_g, task = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST', token=self.token,
                                           body={'mode': 'precise'})
                    self.assertEqual(s_g, 200)
                    snap = self._wait_task(task['id'])

                sess = self.app.state.session
                self.assertEqual(call_counter['n'], 1)
                self.assertEqual(len(sess.project['runs']), 1)
                self.assertEqual(snap['result']['fully_completed'], 0)
                self.assertEqual(snap['result']['partial'], 1)
                self.assertEqual(snap['result']['completed'], 1)
                self.assertEqual(snap['result']['unprocessed'], paper_count - 1)
                self.assertEqual(snap['result']['stop_reason'], 'budget_reached')
                self.assertLess(snap['progress'], 1.0)
                self.assertNotEqual(snap['message'], '已完成')
                # Step 3 MUST remain WORKING (never DONE when 4 or 9 papers haven't even started!)
                state_sum = sess.state_summary()
                self.assertEqual(state_sum['steps']['states'][2], WORKING)

    def test_r5_p1_2_budget_paused_continue_and_reopen_reuse_pass1_without_duplicate_requests(self):
        from unittest.mock import patch
        import fitz
        from core.image_store import image_base64_hash

        blank = Path(self.tmp.name) / 'r5_p12_blank.pdf'
        with fitz.open() as doc:
            pg = doc.new_page(width=595, height=842)
            pg.insert_text((72, 72), 'R5 P1-2 Resume Without Duplicate Billing')
            pg.insert_text((80, 188), '(     ) 1. A. apple   B. pear')
            doc.save(blank)

        student_paths = []
        for idx in range(10):
            sp = Path(self.tmp.name) / f'r5_p12_student_{idx}.pdf'
            with fitz.open(blank) as doc:
                # Distinct handwriting placement inside write_box so every student sheet has a unique crop hash
                doc[0].insert_text((89 + idx * 1.3, 187 + (idx % 4) * 0.8), 'A', fontsize=11 + (idx % 3) * 0.4)
                doc.save(sp)
            student_paths.append(str(sp))

        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)], 'physical': True})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q1', 'page': 1, 'label': '1', 'type': '选择',
                         'prompt': '( ) 1. A. apple B. pear', 'answer': 'A', 'rubric': '选 A 得满分',
                         'write_box': [0.145, 0.205, 0.195, 0.235], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        _http_json(self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
                   body={'side': 'fronts', 'paths': student_paths})
        _, committed = _http_json(self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
                                  body={'name': 'R5P12Resume10'})
        bid = committed['batch_id']

        _, initial = _http_json(self.base_url, '/api/settings/models', token=self.token)
        hub = json.loads(json.dumps(initial['hub']))
        hub['enabled'] = True
        hub['preset'] = 'cross_family'
        hub['active_vendor'] = 'gemini'
        hub['secondary_vendor'] = 'openai'
        hub['vendors']['gemini']['key'] = 'AIza-r5p12'
        hub['vendors']['gemini']['model'] = 'gemini-3.5-flash'
        hub['vendors']['openai']['key'] = 'sk-oai-r5p12'
        hub['vendors']['openai']['model'] = 'gpt-6-luna'
        _http_json(self.base_url, '/api/settings/models', method='PUT', token=self.token, body={
            'fields': {**initial['fields'], 'parallel_limit': '1', 'call_limit': '1'},
            'hub': hub,
        })

        seen_requests: list[tuple] = []
        fake_ink = {'Q1': {'ink_state': 'ink', 'ink_bbox': [0.155, 0.212, 0.175, 0.228], 'ink_core_fraction': 1.0}}

        def fake_prepare(templates, sub, planned, progress):
            return {1: (sub['pages'][0], {'alignment_checked': True})}

        def tracking_transport(cfg, prompt, pages):
            sig = (cfg.get('model'), prompt, tuple(image_base64_hash(p) for p in pages))
            seen_requests.append(sig)
            out = json.dumps({'items': [{
                'id': 'Q1', 'transcription': 'A', 'is_blank': False, 'uncertain': False,
                'answer_bbox': [0.155, 0.212, 0.175, 0.228], 'number_bbox': [0.20, 0.21, 0.22, 0.23],
                'teacher_marks': '', 'note': '',
            }]})
            return out, {'http_status': 200, 'finish_reason': 'stop', 'usage': {'total_tokens': 15}, 'seconds': 0.01}

        sess = self.app.state.session
        proj_path = Path(self.tmp.name) / 'r5_p12_resume.gradedesk.json'

        with patch('core.scan_alignment.prepare_submission', side_effect=fake_prepare), \
             patch('core.ink.analyze_ink', return_value=fake_ink), \
             patch('core.local_choice.local_choice', return_value=None), \
             patch('core.model_registry.call_gemini_network', side_effect=lambda cfg, p, imgs, sys: tracking_transport(cfg, p, imgs)), \
             patch('core.engine._call_model_network', side_effect=tracking_transport):
            # Step 1: First run (call_limit=1) -> Paper 1 Pass 1 (Gemini)
            _, t1 = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST', token=self.token,
                               body={'mode': 'precise'})
            snap1 = self._wait_task(t1['id'])
            self.assertEqual(len(seen_requests), 1)
            self.assertEqual(seen_requests[0][0], 'gemini-3.5-flash')
            self.assertEqual(len(sess.project['runs']), 1)
            self.assertEqual(snap1['result']['partial'], 1)
            self.assertEqual(snap1['result']['unprocessed'], 9)

            # Step 2: Click Continue WITHOUT raising call_limit=1 -> MUST advance to Paper 1 Pass 2 (OpenAI), NOT repeat Pass 1!
            _, t2 = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST', token=self.token,
                               body={'mode': 'precise'})
            snap2 = self._wait_task(t2['id'])
            self.assertEqual(len(seen_requests), 2)
            self.assertEqual(seen_requests[1][0], 'gpt-6-luna')
            self.assertNotEqual(seen_requests[1], seen_requests[0])
            self.assertEqual(snap2['result']['fully_completed'], 1)
            self.assertEqual(snap2['result']['partial'], 0)
            self.assertEqual(snap2['result']['unprocessed'], 9)
            self.assertTrue(sess.project['runs'][0]['results'][0]['reviewed'])

            # Step 3: Save & reopen project, click Continue (still call_limit=1) -> MUST advance to Paper 2 Pass 1!
            _http_json(self.base_url, '/api/projects/save', method='POST', token=self.token, body={'path': str(proj_path)})
            _http_json(self.base_url, '/api/projects/open', method='POST', token=self.token, body={'path': str(proj_path)})
            _, t3 = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST', token=self.token,
                               body={'mode': 'precise'})
            snap3 = self._wait_task(t3['id'])
            self.assertEqual(len(seen_requests), 3)
            self.assertEqual(seen_requests[2][0], 'gemini-3.5-flash')
            self.assertNotEqual(seen_requests[2], seen_requests[0], 'Must grade Paper 2, NOT re-read Paper 1!')
            self.assertEqual(len(sess.project['runs']), 2)
            self.assertEqual(snap3['result']['unprocessed'], 8)

            # Step 4: Raise call_limit to 100 and continue -> completes Paper 2 Pass 2 + Papers 3..10 with ZERO duplicate requests!
            _http_json(self.base_url, '/api/settings/models', method='PUT', token=self.token, body={
                'fields': {**initial['fields'], 'parallel_limit': '1', 'call_limit': '100'},
                'hub': hub,
            })
            _, t4 = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST', token=self.token,
                               body={'mode': 'precise'})
            snap4 = self._wait_task(t4['id'])
            self.assertEqual(snap4['result']['unprocessed'], 0)
            self.assertEqual(snap4['result']['partial'], 0)
            self.assertEqual(len(sess.project['runs']), 10)
            # Total calls for 10 single-question papers in 2-pass precise mode MUST be exactly 20 (zero duplicates!)
            self.assertEqual(len(seen_requests), 20)
            self.assertEqual(len(set(seen_requests)), 20)

    def test_r5_p1_3_clear_models_chunk_delete_timeout_retains_tracking_and_cleans_on_retry_or_resave(self):
        import base64
        import os
        import secrets
        import subprocess
        from types import SimpleNamespace
        from unittest.mock import patch
        from core.local_preferences import LocalPreferences

        store: dict[str, str] = {}
        pref_dir = Path(self.tmp.name) / 'kc_clear_timeout'
        pref_dir.mkdir(parents=True, exist_ok=True)
        pref_file = pref_dir / 'local_preferences.json'
        trap = {'timeout_chunk_1_delete': False}

        def fake_security(cmd, *, input=None, capture_output=True, text=True, timeout=10):
            if cmd == ['/usr/bin/security', '-i']:
                for line in (input or '').splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    parts = line.split()
                    acct = parts[parts.index('-a') + 1]
                    val = parts[parts.index('-w') + 1]
                    store[acct] = val
                return SimpleNamespace(returncode=0, stdout='', stderr='')
            action = cmd[1]
            acct = cmd[cmd.index('-a') + 1]
            if action == 'find-generic-password':
                if acct not in store:
                    return SimpleNamespace(returncode=44, stdout='', stderr='could not be found')
                return SimpleNamespace(returncode=0, stdout=store[acct] + '\n', stderr='')
            if action == 'delete-generic-password':
                if trap['timeout_chunk_1_delete'] and acct.endswith(':1'):
                    trap['timeout_chunk_1_delete'] = False
                    raise subprocess.TimeoutExpired(cmd, timeout)
                store.pop(acct, None)
                return SimpleNamespace(returncode=0, stdout='', stderr='')
            raise AssertionError(f'Unexpected command: {cmd}')

        with patch.multiple(_local_preferences_mod, os=SimpleNamespace(name='posix'), sys=SimpleNamespace(platform='darwin')), \
             patch('core.local_preferences.subprocess.run', side_effect=fake_security):
            prefs = LocalPreferences(pref_file)
            long_cfg = {'fields': {'key': base64.b64encode(secrets.token_bytes(6400)).decode('ascii')}, 'v': 1}

            # Path A: Clear hits timeout on chunk #2 (:1) -> retains tracking -> retry clear_models() deletes the last chunk!
            prefs.save_models(long_cfg)
            self.assertEqual(len([k for k in store if ':g' in k]), 3)
            trap['timeout_chunk_1_delete'] = True
            res1 = prefs.clear_models()
            self.assertFalse(res1['cleared'])
            self.assertEqual(res1['remaining_chunks'], 1)
            self.assertTrue(res1['warning'])
            self.assertTrue(prefs.pending_cleanup_warning())
            raw_pref = json.loads(pref_file.read_text(encoding='utf-8'))
            self.assertEqual(len(raw_pref.get('models_keychain_chunks', [])), 1)

            res2 = prefs.clear_models()
            self.assertTrue(res2['cleared'])
            self.assertIsNone(res2['warning'])
            self.assertEqual(store, {})
            self.assertNotIn('models_keychain_chunks', json.loads(pref_file.read_text(encoding='utf-8')))

            # Path B: Clear hits timeout on chunk #2 (:1) -> user saves a new config and clears -> 0 residual chunks!
            prefs.save_models(long_cfg)
            trap['timeout_chunk_1_delete'] = True
            self.assertFalse(prefs.clear_models()['cleared'])
            self.assertEqual(len(store), 1)
            long_cfg_2 = {'fields': {'key': base64.b64encode(secrets.token_bytes(6400)).decode('ascii')}, 'v': 2}
            prefs.save_models(long_cfg_2)
            self.assertIsNone(prefs.pending_cleanup_warning())
            res3 = prefs.clear_models()
            self.assertTrue(res3['cleared'])
            self.assertEqual(store, {})

    def test_r5_p2_1_old_revision_duplicate_arbitration_never_invalidates_current_revision_confirmed_print(self):
        from unittest.mock import patch
        import fitz
        from core.app_state import DONE

        blank = Path(self.tmp.name) / 'r5_p21_blank.pdf'
        with fitz.open() as doc:
            pg = doc.new_page(width=595, height=842)
            pg.insert_text((72, 72), 'R5 P2-1 Multi-Revision Print Protection')
            pg.insert_text((80, 188), '(     ) 1. A. one   B. two')
            doc.save(blank)

        student = Path(self.tmp.name) / 'r5_p21_student.pdf'
        with fitz.open(blank) as doc:
            doc[0].insert_text((95, 188), 'A', fontsize=12)
            doc.save(student)

        _http_json(self.base_url, '/api/setup/import', method='POST', token=self.token,
                   body={'kind': 'blank', 'paths': [str(blank)], 'physical': True})
        _http_json(self.base_url, '/api/questions', method='POST', token=self.token,
                   body={'id': 'Q1', 'page': 1, 'label': '1', 'type': '选择',
                         'prompt': '( ) 1. A. one B. two', 'answer': 'A', 'rubric': '选 A 得满分',
                         'write_box': [0.145, 0.205, 0.195, 0.235], 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        _http_json(self.base_url, '/api/batches/pending/import', method='POST', token=self.token,
                   body={'side': 'fronts', 'paths': [str(student)]})
        _, committed = _http_json(self.base_url, '/api/batches/pending/commit', method='POST', token=self.token,
                                  body={'name': 'R5P21Batch'})
        bid = committed['batch_id']

        sess = self.app.state.session
        rev0 = sess.project['revision']
        # Step 1: Historical revision 0 run has a duplicate-arbitration record
        sess.project['runs'] = [{
            'submission': 0,
            'revision': rev0,
            'grading_mode': 'precise',
            'model': 'gpt-4.1-mini',
            'provider': 'OpenAI 官方',
            'auto_review_summary': {'attempted': 2, 'resolved': 1, 'remaining': 0},
            'results': [{
                'id': 'Q1', 'page': 1, 'label': '1', 'transcription': 'A',
                'is_blank': False, 'uncertain': False, 'verdict': 'correct',
                'reviewed': True, 'auto_approved': True, 'reason': '旧版重复三审通过',
                'mark_box': [0.15, 0.20, 0.20, 0.24],
            }],
            'dual_review': {
                'scope': 'all',
                'reviewer': {'model': 'gemini-3.5-flash', 'provider': 'Google Gemini'},
                'items': {
                    'Q1': {
                        'state': 'conflict',
                        'first': {'transcription': 'A', 'verdict': 'correct', 'uncertain': False},
                        'second': {'transcription': 'B', 'verdict': 'incorrect', 'uncertain': False},
                    },
                },
            },
            'precision_review': {
                'model': {'model': 'openai/gpt-4.1-mini-2025-04-14', 'provider': 'OpenRouter'},
                'items': {
                    'Q1': {
                        'state': 'resolved',
                        'third': {'transcription': 'A', 'verdict': 'correct', 'uncertain': False},
                    },
                },
            },
        }]

        # Step 2: Upgrade rubric to revision 1
        _http_json(self.base_url, '/api/questions/Q1', method='PUT', token=self.token,
                   body={'rubric': '选 A 得满分（新细则）', 'confirm': True})
        _http_json(self.base_url, '/api/questions/approve-layout', method='POST', token=self.token)
        rev1 = sess.project['revision']
        self.assertGreater(rev1, rev0)

        # Step 3: Grade revision 1 with 3 truly independent models (Gemini + OpenAI + Claude)
        _, initial = _http_json(self.base_url, '/api/settings/models', token=self.token)
        hub = json.loads(json.dumps(initial['hub']))
        hub['enabled'] = True
        hub['preset'] = 'custom_stages'
        hub['active_vendor'] = 'gemini'
        hub['vendors']['gemini']['key'] = 'AIza-r5p21'
        hub['vendors']['gemini']['model'] = 'gemini-3.5-flash'
        hub['vendors']['openai']['key'] = 'sk-oai-r5p21'
        hub['vendors']['openai']['model'] = 'gpt-6-luna'
        hub['vendors']['anthropic']['key'] = 'sk-ant-r5p21'
        hub['vendors']['anthropic']['model'] = 'claude-sonnet-5-5'
        hub['stages'] = {
            'analyze': {'vendor': 'gemini', 'model': 'gemini-3.5-flash', 'thinking': 'low', 'vision': 'auto'},
            'primary': {'vendor': 'gemini', 'model': 'gemini-3.5-flash', 'thinking': 'off', 'vision': 'auto'},
            'review': {'vendor': 'openai', 'model': 'gpt-6-luna', 'thinking': 'off', 'vision': 'auto'},
            'judge': {'vendor': 'anthropic', 'model': 'claude-sonnet-5-5', 'thinking': 'low', 'vision': 'auto'},
        }
        _http_json(self.base_url, '/api/settings/models', method='PUT', token=self.token,
                   body={'fields': initial['fields'], 'hub': hub})

        sub_page = sess.project['submissions'][0]['pages'][0]
        fake_aligned = {1: (sub_page, {'alignment_checked': True})}
        fake_ink = {'Q1': {'ink_state': 'ink', 'ink_bbox': [0.155, 0.212, 0.175, 0.228], 'ink_core_fraction': 1.0}}

        def agree_transport(cfg, prompt, pages):
            out = json.dumps({'items': [{
                'id': 'Q1', 'transcription': 'A', 'is_blank': False, 'uncertain': False,
                'answer_bbox': [0.155, 0.212, 0.175, 0.228], 'number_bbox': [0.20, 0.21, 0.22, 0.23],
                'teacher_marks': '', 'note': '',
            }]})
            return out, {'http_status': 200, 'finish_reason': 'stop', 'usage': {'total_tokens': 15}, 'seconds': 0.01}

        with patch('core.scan_alignment.prepare_submission', return_value=fake_aligned), \
             patch('core.ink.analyze_ink', return_value=fake_ink), \
             patch('core.local_choice.local_choice', return_value=None), \
             patch('core.model_registry.call_gemini_network', side_effect=lambda cfg, p, imgs, sys: agree_transport(cfg, p, imgs)), \
             patch('core.model_registry.call_anthropic_network', side_effect=lambda cfg, p, imgs, sys: agree_transport(cfg, p, imgs)), \
             patch('core.engine._call_model_network', side_effect=agree_transport):
            _, tg = _http_json(self.base_url, f'/api/batches/{bid}/grade', method='POST', token=self.token,
                               body={'mode': 'precise'})
            snap = self._wait_task(tg['id'])
            self.assertEqual(snap['result']['remaining'], 0)

        # Step 4: Export new PDF at revision 1 and confirm print completed
        out_dir = Path(self.tmp.name) / 'r5_p21_out'
        s_exp, exp_res = _http_json(self.base_url, '/api/print/face-pdf', method='POST', token=self.token,
                                    body={'batch_id': bid, 'side': 1, 'action': 'export', 'folder': str(out_dir)})
        self.assertEqual(s_exp, 200)
        job_id = exp_res['job']['id']
        s_conf, conf_res = _http_json(self.base_url, f'/api/print/jobs/{job_id}/confirm', method='POST', token=self.token)
        self.assertEqual(s_conf, 200)
        self.assertEqual(conf_res['state']['steps']['states'][4], DONE)

        # Step 5: Save & reopen project -> revision 0's auto-hold MUST NOT invalidate revision 1's confirmed print job!
        proj_path = Path(self.tmp.name) / 'r5_p21_reopen.gradedesk.json'
        _http_json(self.base_url, '/api/projects/save', method='POST', token=self.token, body={'path': str(proj_path)})
        s_open, reopened_state = _http_json(self.base_url, '/api/projects/open', method='POST', token=self.token,
                                            body={'path': str(proj_path)})
        self.assertEqual(s_open, 200)
        self.assertEqual(reopened_state['steps']['pending_review'], 0)
        self.assertEqual(reopened_state['steps']['states'][4], DONE)
        rev1_job = next(j for j in sess.project['print_jobs'] if j['id'] == job_id)
        self.assertFalse(rev1_job.get('stale'))
        self.assertEqual(rev1_job['status'], '教师确认完成')


if __name__ == '__main__':
    unittest.main()
