import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from core import devices, discovery, platform_utils, theme
from core.local_preferences import LocalPreferences, MODEL_FIELDS, apply_models, capture_models
from core.view_zoom import bind_navigation


class MacOSCompatTests(unittest.TestCase):
    def test_wheel_steps_and_scroll_units_on_macos_and_windows(self):
        with patch.object(platform_utils.sys, 'platform', 'darwin'):
            self.assertEqual(platform_utils.wheel_steps(SimpleNamespace(num=None, delta=1)), 1.0)
            self.assertEqual(platform_utils.wheel_steps(SimpleNamespace(num=None, delta=-3)), -3.0)
            self.assertEqual(platform_utils.wheel_steps(SimpleNamespace(num=None, delta=120)), 1.0)
            self.assertEqual(platform_utils.wheel_scroll_units(SimpleNamespace(num=None, delta=1)), -1)
            self.assertEqual(platform_utils.wheel_scroll_units(SimpleNamespace(num=None, delta=-2)), 2)
            self.assertEqual(platform_utils.wheel_scroll_units(SimpleNamespace(num=None, delta=0)), 0)
        with patch.object(platform_utils.sys, 'platform', 'win32'):
            self.assertEqual(platform_utils.wheel_steps(SimpleNamespace(num=None, delta=120)), 1.0)
            self.assertEqual(platform_utils.wheel_scroll_units(SimpleNamespace(num=None, delta=-240)), 2)
            self.assertEqual(platform_utils.wheel_steps(SimpleNamespace(num=4, delta=0)), 1.0)
            self.assertEqual(platform_utils.wheel_steps(SimpleNamespace(num=5, delta=0)), -1.0)

    def test_view_zoom_command_modifier_and_trackpad_delta_on_macos(self):
        canvas = Mock()
        zoom = Mock()
        with patch.object(sys, 'platform', 'darwin'):
            bind_navigation(canvas, zoom)
            bindings = dict(call.args for call in canvas.bind.call_args_list)
            self.assertIn('<Button-3>', bindings)
            canvas.yview.return_value = (0.2, 0.8)
            bindings['<MouseWheel>'](SimpleNamespace(num=None, delta=2, state=0, x=40, y=50))
            canvas.yview_scroll.assert_called_once_with(-2, 'units')
            bindings['<MouseWheel>'](SimpleNamespace(num=None, delta=1, state=0x8, x=40, y=50))
            self.assertAlmostEqual(zoom.call_args.args[0], 1.15)

    def test_macos_cups_print_pdf_arguments(self):
        with tempfile.TemporaryDirectory() as d:
            fake_lp = Path(d) / 'lp'
            fake_lp.touch()
            with patch.object(devices.os, 'name', 'posix'), \
                 patch.object(devices.sys, 'platform', 'darwin'), \
                 patch.object(devices.subprocess, 'run', return_value=Mock(returncode=0)) as run:
                devices.print_pdf(str(fake_lp), 'EPSON_L3250_Series', 'sheet.pdf', [210, 297], mode='simplex')
                args = run.call_args.args[0]
                self.assertEqual(args, [
                    str(fake_lp), '-d', 'EPSON_L3250_Series',
                    '-o', 'fit-to-page=false', '-o', 'media=A4', '-o', 'sides=one-sided', 'sheet.pdf',
                ])
                devices.print_pdf(str(fake_lp), 'EPSON_L3250_Series', 'sheet.pdf', [195, 270], mode='duplexlong')
                args = run.call_args.args[0]
                self.assertIn('media=Custom.195x270mm', args)
                self.assertIn('sides=two-sided-long-edge', args)

    def test_macos_discovery_parses_cups_printers(self):
        def fake_run(args, **_kwargs):
            if args[:2] == ['lpstat', '-e']:
                return Mock(stdout=b'EPSON_L3250_Series\nOffice_Duplex\n')
            if args[:3] == ['lpoptions', '-p', 'EPSON_L3250_Series']:
                return Mock(stdout=b'ColorModel/ColorModel: *RGB Mono\n')
            if args[:3] == ['lpoptions', '-p', 'Office_Duplex']:
                return Mock(stdout=b'ColorModel/ColorModel: *Gray\nDuplex/2-Sided: *None DuplexNoTumble DuplexTumble\n')
            return Mock(stdout=b'')

        with patch.object(discovery.os, 'name', 'posix'), \
             patch.object(discovery.sys, 'platform', 'darwin'), \
             patch.object(discovery.subprocess, 'run', side_effect=fake_run), \
             patch('core.mac_scanner.detect', return_value=[('mac-ic:Canon MF750C Series', 'ImageCaptureCore · 共享/网络扫描仪')]):
            scanners, printers = discovery.detect('')
        self.assertEqual(scanners, [('mac-ic:Canon MF750C Series', 'ImageCaptureCore · 共享/网络扫描仪')])
        self.assertEqual(printers, [
            ('EPSON_L3250_Series', '彩色 · 单面'),
            ('Office_Duplex', '黑白 · 可翻面，默认单面'),
        ])

    def test_open_path_and_print_settings_on_macos(self):
        with patch.object(platform_utils.os, 'name', 'posix'), \
             patch.object(platform_utils.sys, 'platform', 'darwin'), \
             patch.object(platform_utils.shutil, 'which', return_value='/usr/bin/open'), \
             patch.object(platform_utils.subprocess, 'Popen') as popen:
            platform_utils.open_path('/tmp/demo.pdf')
            popen.assert_called_with(['/usr/bin/open', '/tmp/demo.pdf'])
            platform_utils.open_print_settings()
            popen.assert_called_with([
                '/usr/bin/open', 'x-apple.systempreferences:com.apple.Print-Scan-Settings.extension'
            ])

    def test_lan_ipv4_fallback_when_hostname_returns_loopback(self):
        fake_sock = Mock()
        fake_sock.getsockname.return_value = ('192.168.1.42', 54321)
        with patch.object(platform_utils.socket, 'gethostbyname_ex', return_value=('mac.local', [], ['127.0.0.1'])), \
             patch.object(platform_utils.socket, 'socket', return_value=fake_sock):
            self.assertEqual(platform_utils.lan_ipv4(), '192.168.1.42')
        fake_sock.close.assert_called_once()

    @unittest.skipUnless(os.name != 'nt' and sys.platform == 'darwin', 'macOS keychain')
    def test_macos_keychain_roundtrip_and_no_plaintext(self):
        def variables():
            app = SimpleNamespace(connections={}, review_connections={})
            for key in MODEL_FIELDS:
                var = Mock()
                var.get.return_value = ''
                var.set.side_effect = lambda value, var=var: setattr(var.get, 'return_value', value)
                setattr(app, key, var)
            app.rev_stream.get.return_value = True
            app.provider.set('current')
            app.rev_provider.set('current')
            return app

        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'local_preferences.json'
            prefs = LocalPreferences(path)
            self.addCleanup(prefs.clear_models)

            app = variables()
            app.mode_flash_key.set('macos-keychain-test-key')
            app.mode_connection.set('official')
            app.connections['previous'] = ('https://local.invalid', 'inactive', 'inactive-mac-key')
            prefs.save_models(capture_models(app))

            raw = path.read_text(encoding='utf-8')
            self.assertIn('models_keychain', json.loads(raw))
            self.assertNotIn('macos-keychain-test-key', raw)
            self.assertNotIn('inactive-mac-key', raw)

            restored = variables()
            restarted = LocalPreferences(path)
            apply_models(restored, restarted.load_models(), {'current', 'previous'})
            self.assertEqual(restored.mode_flash_key.get(), 'macos-keychain-test-key')
            self.assertEqual(restored.mode_connection.get(), 'official')
            self.assertEqual(restored.connections['previous'], app.connections['previous'])

    @unittest.skipUnless(sys.platform == 'darwin', 'macOS Tk runtime')
    def test_macos_theme_fonts_and_sidebar_nav_buttons(self):
        import tkinter as tk
        import tkinter.font as tkfont
        import app as app_mod

        self.assertEqual(theme.FAMILY, 'PingFang SC')
        self.assertEqual(theme.MONO, 'Menlo')
        root = tk.Tk()
        root.withdraw()
        try:
            application = app_mod.App(root)
            root.update_idletasks()
            self.assertEqual(tkfont.nametofont('TkFixedFont', root=root).actual('family'), 'Menlo')
            for _row, _dot, label, _badge in application.shell.steps:
                self.assertIsInstance(label, tk.Label)
            if getattr(application, 'poll_id', None):
                root.after_cancel(application.poll_id)
        finally:
            root.destroy()


if __name__ == '__main__':
    unittest.main()
