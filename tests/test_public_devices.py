import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock,patch

from core.device_help import AI_REQUEST, GUIDE
from core.equipment import OPTIONS,can_print,can_scan,input_actions,preferences,update_actions
from core.local_preferences import LocalPreferences
from core.hanvon_stack import scan_stack
from core.platform_utils import TOOL_DOWNLOAD_PAGES, open_download_page


class PublicDeviceTests(unittest.TestCase):
    def test_clean_setup_has_no_device_requirements(self):
        with TemporaryDirectory() as d:
            config=preferences(LocalPreferences(Path(d)/'prefs.json'))
            self.assertEqual(config,dict(items=['computer'],paper=[210,297]))
            self.assertEqual([source for _,source in input_actions(config)],[False,'photos'])

    def test_all_combinations_keep_both_file_inputs(self):
        for flags in range(1<<len(OPTIONS)):
            items=[key for i,(key,_) in enumerate(OPTIONS) if flags&(1<<i)]
            config=dict(items=items)
            sources=[source for _,source in input_actions(config)]
            self.assertIn(False,sources)
            self.assertIn('photos',sources)
            self.assertEqual('mobile' in sources,'phone' in items)
            self.assertEqual(True in sources,can_scan(config))
            self.assertEqual(can_print(config),bool({'printer','mfp'}&set(items)))

    def test_no_printer_and_later_upgrade(self):
        direct=Mock();pdf=Mock();order=Mock()
        app=SimpleNamespace(equipment={'items':['phone']},print_faces={1:(None,None,direct,pdf)},
                            stack_button=Mock(),output_hint=Mock(),digital_export=Mock(),feed_options=[order])
        update_actions(app)
        order.pack_forget.assert_called_once()
        direct.pack_forget.assert_called_once()
        app.digital_export.configure.assert_called_once_with(style='Primary.TButton')
        app.equipment['items'].append('mfp')
        direct.winfo_manager.return_value=order.winfo_manager.return_value=''
        update_actions(app)
        direct.pack.assert_called_once()
        order.pack.assert_called_once()
        self.assertIn('扫描',app.stack_button.configure.call_args.kwargs['text'])

    def test_other_twain_and_wia_devices_use_selected_model(self):
        with TemporaryDirectory() as d:
            exe=Path(d)/'test.exe';exe.touch()
            for driver in ['wia','twain']:
                with patch('core.scan_control.console',return_value=Mock(returncode=1,stderr=b'jam',stdout=b'')) as bridge:
                    with self.assertRaisesRegex(ValueError,'PDF'):
                        scan_stack(exe,d,[210,297],False,Mock(),driver+':Office ADF')
                    args=bridge.call_args.args[0]
                    self.assertEqual(args[args.index('--driver')+1],driver)
                    self.assertEqual(args[args.index('--device')+1],'Office ADF')
                    self.assertEqual(bridge.call_count,1)

    def test_support_template_only_has_placeholders(self):
        for text in ('PDF','TWAIN','WIA','SDK','打印队列'):self.assertIn(text,GUIDE)
        self.assertIn('[品牌和完整型号]',AI_REQUEST)
        self.assertNotIn('sk-',AI_REQUEST)
        self.assertNotIn('Users',AI_REQUEST)

    def test_tool_download_pages_only_open_official_links(self):
        self.assertEqual(TOOL_DOWNLOAD_PAGES, {
            'sumatra': 'https://www.sumatrapdfreader.org/download-free-pdf-viewer',
            'naps2': 'https://www.naps2.com/download',
        })
        with patch('core.platform_utils.open_path') as opened:
            for target, url in TOOL_DOWNLOAD_PAGES.items():
                open_download_page(target)
                opened.assert_called_with(url)
            with self.assertRaises(ValueError):
                open_download_page('https://example.com')
            self.assertEqual(opened.call_count, 2)
