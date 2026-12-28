"""Anonymous scanner routing tests. Never invoke a physical device."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from core.hanvon_stack import HANVON_PROFILE
from core.hanvon_webscan import DRIVER_UI, PROFILE
from core.scan_capture import capture_scan
from server import workflow_ops as wf
from server.session import WorkspaceSession


PAPER = [195, 270]


class ScanSessionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.session = WorkspaceSession(tmp.name)
        self.session.project['blank'] = [{'name': 'front'}, {'name': 'back'}]

    @patch('sys.platform', 'darwin')
    @patch('core.mac_scanner.scan_pages', return_value=['page'])
    def test_missing_device_does_not_block_next_scan(self, mac):
        for profile in ('', 'mac-ic:', 'mac-ic:   ', 'wia:Other'):
            self.session.local_preferences.devices['scanner_profile'] = profile
            with self.assertRaisesRegex(ValueError, '选择 macOS'):
                wf.capture(self.session, PAPER, False, 'flatbed')
            self.assertIsNone(self.session.scan_stop)
        mac.assert_not_called()
        self.session.local_preferences.devices['scanner_profile'] = 'mac-ic:Test'
        self.assertEqual(wf.capture(self.session, PAPER, False, 'flatbed'), ['page'])
        self.assertEqual(mac.call_args.kwargs['settings']['scan_unit'], 'flatbed')
        self.assertIsNone(self.session.scan_stop)

    def test_cancelled_driver_cannot_replace_template_or_append_student_pages(self):
        self.session.local_preferences.devices['scanner_profile'] = 'mac-ic:Test'
        original = self.session.project['blank']

        def stopped(*args, **kwargs):
            self.session.scan_stop.set()
            return [{'name': 'discard'}]

        for platform, target in (('darwin', 'core.mac_scanner.scan_pages'),
                                 ('win32', 'core.scan_capture.capture_scan')):
            with self.subTest(platform=platform), patch('sys.platform', platform), \
                    patch(target, side_effect=stopped), patch.object(wf, '_checkpoint') as save:
                with self.assertRaisesRegex(ValueError, '已取消'):
                    wf.import_setup_files(self.session, kind='blank', paths=[], scan=True)
                self.assertIs(self.session.project['blank'], original)
                self.assertIsNone(self.session.scan_stop)
                with self.assertRaisesRegex(ValueError, '已取消'):
                    wf.import_pending_pages(self.session, side='fronts', paths=[], scan=True)
                self.assertFalse(self.session.project.get('pending_scan'))
                self.assertIsNone(self.session.scan_stop)
                save.assert_not_called()

    @patch('sys.platform', 'win32')
    @patch('core.scan_capture.capture_scan', return_value=[])
    def test_setup_mode_only_duplex_and_separate_batch_backs(self, driver):
        with self.assertRaisesRegex(ValueError, '没有可导入'):
            wf.import_setup_files(self.session, kind='blank', paths=[], scan=True, scan_mode='feeder_duplex')
        self.assertTrue(driver.call_args.args[3])
        with self.assertRaisesRegex(ValueError, '没有可导入'):
            wf.import_pending_pages(self.session, side='backs', paths=[], scan=True, scan_mode='feeder')
        self.assertFalse(driver.call_args.args[3])

    @patch('sys.platform', 'win32')
    @patch('core.scan_capture.capture_scan')
    def test_invalid_mode_or_wrong_side_is_rejected_before_motor_start(self, driver):
        for side, mode in (('duplex', 'flatbed'), ('duplex', 'feeder'), ('fronts', 'feeder_duplex'),
                           ('backs', 'feeder_duplex'), ('fronts', 'unknown')):
            with self.subTest(side=side, mode=mode), self.assertRaisesRegex(ValueError, '扫描方式'):
                wf.import_pending_pages(self.session, side=side, paths=[], scan=True, scan_mode=mode)
        driver.assert_not_called()
        self.assertFalse(self.session.project.get('pending_scan'))


class WindowsScannerTests(unittest.TestCase):
    def test_hanvon_flatbed_never_starts_feeder(self):
        with patch('core.hanvon_webscan.scan_web') as web, patch('core.hanvon_stack.scan_stack') as stack, \
                patch('core.scan_capture.scan') as named:
            for profile in (PROFILE, DRIVER_UI, HANVON_PROFILE):
                with self.subTest(profile=profile), self.assertRaisesRegex(ValueError, '仅支持输稿器'):
                    capture_scan({'scanner_profile': profile}, PAPER, Mock(), False, None, scan_mode='flatbed')
            web.assert_not_called()
            stack.assert_not_called()
            named.assert_not_called()

    @patch('sys.platform', 'win32')
    def test_existing_webscan_defaults_to_driver_and_preserves_profile_on_restart(self):
        with tempfile.TemporaryDirectory() as tmp, patch('core.hanvon_webscan.scan_web', return_value=['page']) as web, \
                patch('core.scan_quality.enhanced_scan', return_value=['enhanced']) as enhanced:
            session = WorkspaceSession(tmp)
            session.save_equipment_settings([], PAPER, {'scanner_profile': PROFILE})
            self.assertEqual(wf.capture(session, PAPER, False, 'feeder'), ['page'])
            self.assertTrue(web.call_args.kwargs['driver_ui'])
            enhanced.assert_not_called()
            for quality, expected in [('software', ['enhanced']), ('driver', ['page'])]:
                session.save_equipment_settings([], PAPER, {'scanner_profile': PROFILE, 'hanvon_quality': quality})
                session = WorkspaceSession(tmp)
                self.assertEqual(session.local_preferences.devices['scanner_profile'], PROFILE)
                self.assertEqual(wf.capture(session, PAPER, True, 'feeder_duplex'), expected)
            self.assertEqual(web.call_count, 2)
            enhanced.assert_called_once()

    def test_hanvon_feeder_preserves_enhancement_and_driver_ui(self):
        with patch('core.scan_quality.enhanced_scan') as enhanced, patch('core.hanvon_webscan.scan_web') as web:
            capture_scan({'scanner_profile': PROFILE, 'hanvon_quality': 'software'}, PAPER, Mock(), True, None, scan_mode='feeder_duplex')
            self.assertTrue(enhanced.call_args.args[3])
            web.assert_not_called()
            capture_scan({'scanner_profile': DRIVER_UI}, PAPER, Mock(), False, None, scan_mode='feeder')
            self.assertTrue(web.call_args.kwargs['driver_ui'])
            self.assertFalse(web.call_args.args[2])

    def test_explicit_devices_keep_driver_and_scan_parameters_on_flatbed(self):
        paper = [60 * 25.4 / 300, 80 * 25.4 / 300]

        def device(args, *unused, **kwargs):
            output = Path(args[args.index('-o') + 1])
            Image.new('RGB', (60, 80), 'white').save(output.with_name('page-0001.jpg'), format='JPEG')
            return Mock(returncode=0)

        with patch('core.scan_control.console', side_effect=device) as run:
            for driver in ('twain', 'wia'):
                settings = {'scanner_exe': __file__, 'scanner_profile': driver + ':Test:01'}
                pages = capture_scan(settings, paper, Mock(), False, None, scan_mode='flatbed')
                self.assertEqual(pages[0]['scan_dpi'], 300)
                args = run.call_args.args[0]
                output = Path(args[args.index('-o') + 1])
                self.assertEqual(output.suffix, '.jpg')
                self.assertEqual(args[args.index('--jpegquality') + 1], '92')
                self.assertNotIn('-p', args)
                self.assertIn('--noprofile', args)
                for key, value in (('--driver', driver), ('--device', 'Test:01'), ('--source', 'glass'),
                                   ('--dpi', '300'), ('--bitdepth', 'color'),
                                   ('--pagesize', f'{paper[0]:g}x{paper[1]:g}mm')):
                    self.assertEqual(args[args.index(key) + 1], value)

    def test_named_profile_keeps_default_unless_source_requested(self):
        settings = {'scanner_exe': __file__, 'scanner_profile': 'Test profile'}

        def device(args, *unused, **kwargs):
            Path(args[args.index('-o') + 1]).touch()
            return Mock(returncode=0)

        with patch('core.devices.os', name='nt', path=os.path) as windows, \
                patch('core.scan_control.console', side_effect=device) as run, \
                patch('core.scan_capture.load_pages', return_value=['page']):
            windows.name = 'nt'
            for mode, duplex, source in ((None, False, None), (None, True, 'duplex'), ('flatbed', False, 'glass'),
                                         ('feeder', False, 'feeder'), ('feeder_duplex', True, 'duplex')):
                self.assertEqual(capture_scan(settings, PAPER, Mock(), duplex, None, scan_mode=mode), ['page'])
                args = run.call_args.args[0]
                self.assertEqual(args[args.index('-p') + 1], 'Test profile')
                self.assertEqual(args[args.index('--pagesize') + 1], '195x270mm')
                if source:
                    self.assertEqual(args[args.index('--source') + 1], source)
                else:
                    self.assertNotIn('--source', args)
