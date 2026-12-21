"""Synthetic helper protocol tests. No scanner, subprocess or student data."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from core import mac_scanner as mac
from core.scan_control import ScanStopped


class HelperTests(unittest.TestCase):
    def setUp(self):
        self.popen = self.enterContext(patch.object(mac.subprocess, 'Popen'))
        self.proc = self.popen.return_value
        self.proc.poll.return_value = self.proc.returncode = 0
        self.proc.communicate.return_value = ('{"ok":true}', '')
        self.cancel = threading.Event()

    def test_frozen_helper_ignores_environment_and_saved_executable(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        helper = root / 'mac_scanner_helper'
        other = root / 'other'
        other.touch(mode=0o700)
        with patch.object(sys, 'frozen', True, create=True), patch.object(sys, 'executable', str(root / 'backend')), \
                patch.dict(os.environ, {'GRADEDESK_MAC_SCANNER_HELPER': str(other)}), \
                patch.object(mac, 'is_macos', return_value=True):
            self.assertEqual(mac.detect(str(other)), [])
            self.popen.assert_not_called()
            helper.touch(mode=0o700)
            mac.detect(str(other))
            self.assertEqual(Path(self.popen.call_args.args[0][0]), helper.resolve())

    def test_cancel_before_start(self):
        self.cancel.set()
        with self.assertRaises(ScanStopped):
            mac.run_helper(['scan'], cancel=self.cancel)
        self.popen.assert_not_called()

    @patch.object(mac, 'default_helper_path', return_value='helper')
    def test_cancel_during_scan_stops_and_reaps(self, _):
        def respond(timeout):
            if not self.cancel.is_set():
                self.assertLessEqual(timeout, 0.25)
                self.cancel.set()
                raise subprocess.TimeoutExpired('helper', timeout)
            return '', ''

        self.proc.poll.return_value = None
        self.proc.communicate.side_effect = respond
        with self.assertRaises(ScanStopped):
            mac.run_helper(['scan'], cancel=self.cancel)
        self.proc.terminate.assert_called_once()
        self.proc.kill.assert_not_called()
        self.assertEqual(self.proc.communicate.call_count, 2)

    @patch.object(mac, 'default_helper_path', return_value='helper')
    def test_cancel_at_completion_discards_result(self, _):
        def respond(timeout):
            self.cancel.set()
            return '{"ok":true}', ''

        self.proc.communicate.side_effect = respond
        with self.assertRaises(ScanStopped):
            mac.run_helper(['scan'], cancel=self.cancel)

    @patch.object(mac, 'default_helper_path', return_value='helper')
    def test_unresponsive_discovery_killed_and_reaped_without_cancel_event(self, _):
        self.proc.poll.return_value = None
        self.proc.communicate.side_effect = [subprocess.TimeoutExpired('helper', 2), ('', '')]
        with self.assertRaisesRegex(RuntimeError, '没有响应'):
            mac.run_helper(['list'], timeout=0)
        self.proc.terminate.assert_called_once()
        self.proc.kill.assert_called_once()
        self.proc.communicate.assert_called_with()

    @patch.object(mac, 'default_helper_path', return_value='helper')
    def test_long_batch_with_page_progress_has_no_total_deadline(self, _):
        self.proc.communicate.side_effect = [
            subprocess.TimeoutExpired('helper', .25, stderr=b'page 1\n'),
            subprocess.TimeoutExpired('helper', .25, stderr=b'page 1\npage 2\n'),
            ('{"ok":true}', ''),
        ]
        with patch.object(mac.time, 'monotonic', side_effect=[0, 0, 100, 200, 300, 400]):
            self.assertTrue(mac.run_helper(['scan'], timeout=300)['ok'])

    @patch.object(mac, 'default_helper_path', return_value='helper')
    def test_abnormal_exit_rejects_success_payload(self, _):
        self.proc.returncode = 1
        with self.assertRaises(RuntimeError):
            mac.run_helper(['scan'])


class ScanFilesTests(unittest.TestCase):
    def setUp(self):
        self.notify = Mock()
        self.cancel = threading.Event()
        self.decode = Mock(side_effect=lambda path: [Path(path).name])
        self.enterContext(patch.dict(sys.modules, {'core.engine': SimpleNamespace(load_pages=self.decode)}))
        self.helper = self.enterContext(patch.object(mac, 'run_helper', side_effect=self.scan))

    def scan(self, args, **kwargs):
        self.directory = Path(args[args.index('--output') + 1])
        files = [self.directory / name for name in ('b.jpeg', 'a.jpg')]
        for item in files:
            item.write_bytes(b'test')
        return dict(files=list(map(str, files)), unit='feeder', duplex='on', pages=2)

    def capture(self, unit='feeder', duplex=True):
        return mac.scan_pages('mac-ic:Test', [195.5, 270.0], duplex, Mock(), self.cancel,
                              settings={'scan_unit': unit, '_notify_pages': self.notify})

    def test_duplex_order_fractional_dimensions_and_cleanup(self):
        pages = self.capture()
        self.assertEqual(pages, ['b.jpeg', 'a.jpg'])
        self.notify.assert_called_once_with(pages)
        args = self.helper.call_args.args[0]
        self.assertEqual(args[args.index('--width') + 1], '195.5')
        self.assertEqual(args[args.index('--height') + 1], '270.0')
        self.assertFalse(self.directory.exists())

    def test_invalid_manifest_discards_entire_batch_before_decode(self):
        outside = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'external.jpg'
        outside.write_bytes(b'test')
        for invalid in (
            lambda a, b: dict(files=[a, str(outside)]),
            lambda a, b: dict(files=[a, a]),
            lambda a, b: dict(files=[a, b + '.missing.jpg']),
            lambda a, b: dict(files=[a], pages=1),
            lambda a, b: dict(pages=3),
            lambda a, b: dict(duplex='off'),
            lambda a, b: dict(unit='flatbed'),
        ):
            def broken(*args, **kwargs):
                payload = self.scan(*args, **kwargs)
                payload.update(invalid(*payload['files']))
                return payload

            self.helper.side_effect = broken
            with self.subTest(invalid=invalid), self.assertRaises(RuntimeError):
                self.capture()
            self.assertFalse(self.directory.exists())
        self.decode.assert_not_called()
        self.notify.assert_not_called()

    def test_unreported_page_is_not_silently_dropped(self):
        def extra(*args, **kwargs):
            result = self.scan(*args, **kwargs)
            (self.directory / 'extra.jpg').write_bytes(b'test')
            return result

        self.helper.side_effect = extra
        with self.assertRaisesRegex(RuntimeError, '清单'):
            self.capture()
        self.decode.assert_not_called()

    def test_cancel_while_decoding_and_empty_page_discard_whole_batch(self):
        def cancel(path):
            self.cancel.set()
            return [path]

        self.decode.side_effect = cancel
        with self.assertRaises(ScanStopped):
            self.capture()
        self.assertEqual(self.decode.call_count, 1)
        self.cancel.clear()
        self.decode.side_effect = [['page'], []]
        with self.assertRaises(RuntimeError):
            self.capture()
        self.notify.assert_not_called()

    def test_invalid_duplex_request_never_starts_flatbed(self):
        with self.assertRaises(ValueError):
            self.capture('flatbed')
        self.helper.assert_not_called()
