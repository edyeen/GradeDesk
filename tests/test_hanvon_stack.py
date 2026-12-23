import base64
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch,Mock

import fitz
from PIL import Image

from core.hanvon_stack import scan_stack, split_stack, read_stack_pdf, TWAIN_DEVICE
from core.devices import print_pdf


class EquipmentTests(unittest.TestCase):
    def test_duplex_is_paired_in_feed_order_even_when_a_back_is_blank(self):
        teacher,students=split_stack(['tf','tb','f1','blank','f2','b2'],True)
        self.assertEqual(teacher,['tf','tb'])
        self.assertEqual([s['pages'] for s in students],[['f1','blank'],['f2','b2']])
        with self.assertRaises(ValueError):split_stack(['tf','tb','f1','b1','f2'],True)
        with self.assertRaises(ValueError):split_stack(['tf'],False)

    def test_driver_receives_colour_adf_mode_and_pages_keep_original_pixels(self):
        for duplex in (False,True):
            with self.subTest(duplex=duplex),tempfile.TemporaryDirectory() as d:
                directory=Path(d)
                exe=directory/'console.exe';exe.touch()
                def driver(args,**kwargs):
                    self.assertIn(TWAIN_DEVICE,args)
                    self.assertEqual(args[args.index('--source')+1],'duplex' if duplex else 'feeder')
                    self.assertIn('color',args);self.assertIn('300',args)
                    self.assertEqual(args[args.index('--jpegquality')+1],'95')
                    for n in (2,1,3):
                        Image.new('RGB',(60,80),(n,0,0)).save(directory/f'page-{n:04d}.jpg')
                    return Mock(returncode=0)
                with patch('core.hanvon_stack.subprocess.run',side_effect=driver):
                    pages=scan_stack(exe,directory,[60*25.4/300,80*25.4/300],duplex,Mock())
                for i,p in enumerate(pages,1):
                    self.assertEqual(base64.b64decode(p['image']),(directory/f'page-{i:04d}.jpg').read_bytes())

    def test_wrong_driver_image_size_cannot_be_labelled_a4(self):
        with tempfile.TemporaryDirectory() as d:
            folder=Path(d);exe=folder/'console.exe';exe.touch()
            Image.new('RGB',(40,60)).save(folder/'page-0001.jpg')
            with patch('core.hanvon_stack.subprocess.run',return_value=Mock(returncode=0)):
                with self.assertRaisesRegex(ValueError,'第 1 面图像尺寸'):scan_stack(exe,folder,[210,297],False,Mock())

    def test_guided_batch_confirm_uses_its_own_first_active_paper(self):
        from app import App
        app=Mock()
        app.project={'teacher_stack_batch':'new','submissions':[{'batch_id':'old'},
                     {'batch_id':'new','excluded':True},{'batch_id':'new'}]}
        App.grade_confirmed_stack(app)
        app.stree.selection_set.assert_called_once_with('2')
        app.run_batch.assert_not_called()

    def test_partial_driver_failure_does_not_commit_a_truncated_batch(self):
        with tempfile.TemporaryDirectory() as d:
            executable=Path(d)/'scan.exe';executable.touch()
            with patch('core.hanvon_stack.subprocess.run',return_value=Mock(returncode=1,stderr=b'jam')):
                with self.assertRaisesRegex(ValueError,'jam'):scan_stack(executable,d,[210,297],True,Mock())

    def test_textwang_pdf_keeps_text_hints_only_on_teacher_and_renders_at_300dpi(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'stack.pdf'
            with fitz.open() as doc:
                for _ in range(4):doc.new_page(width=144,height=216).insert_text((20,30),'1. ramp')
                doc.save(path)
            pages=read_stack_pdf(path,True,Mock())
            self.assertEqual([p.get('native_size') for p in pages],[[144,216],[144,216],None,None])
            with Image.open(io.BytesIO(base64.b64decode(pages[0]['image']))) as image:self.assertEqual(image.size,(600,900))

    def test_pantum_uses_named_a4_single_sided_colour_actual_size(self):
        with tempfile.TemporaryDirectory() as d:
            exe=Path(d)/'sumatra.exe';exe.touch()
            with patch('core.devices.os.name','nt'),patch('core.devices.subprocess.run',return_value=Mock(returncode=0)) as bridge:
                print_pdf(str(exe),'Pantum ST313W series','output.pdf',[210,297])
            self.assertIn('noscale,simplex,color,disable-auto-rotation,paper=A4',bridge.call_args.args[0])
