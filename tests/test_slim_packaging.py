import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import ocr_setup, pinyin_lite, roster_matcher


class SlimPackagingTests(unittest.TestCase):
    def test_backend_smoke_uses_isolated_workspace_and_cleans_up(self):
        from scripts.desktop_smoke import check_backend

        with tempfile.TemporaryDirectory() as tmp, patch.object(tempfile, 'tempdir', tmp):
            root = Path(tmp)
            with patch.dict(os.environ, {'GRADEDESK_LOG_DIR': str(root / 'real-logs'),
                                         'LOCALAPPDATA': str(root / 'real-data')}):
                result = check_backend([sys.executable, '-m', 'server.main'])
            self.assertTrue(result['url'].startswith('http://127.0.0.1:'))
            self.assertEqual(list(root.iterdir()), [])

    def test_backend_smoke_timeout_cleans_up_before_handshake(self):
        from scripts.desktop_smoke import check_backend

        with tempfile.TemporaryDirectory() as tmp, patch.object(tempfile, 'tempdir', tmp):
            with self.assertRaisesRegex(TimeoutError, '握手超时'):
                check_backend([sys.executable, '-c', 'import time; time.sleep(10)'], timeout_seconds=.2)
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_pinyin_lite_matches_common_names_and_non_hanzi(self):
        cases = {
            '王': 'wang',
            '林': 'lin',
            '梓': 'zi',
            '子': 'zi',
            '轩': 'xuan',
            '宣': 'xuan',
            '宇': 'yu',
            '羽': 'yu',
            '吕': 'lv',
            '女': 'nv',
            'A': 'A',
            '5': '5',
            '': '',
        }
        for ch, expected in cases.items():
            self.assertEqual(pinyin_lite.single_pinyin(ch), expected, ch)

    def test_pinyin_lite_full_parity_with_pypinyin_if_installed(self):
        try:
            from pypinyin import lazy_pinyin
            from pypinyin.pinyin_dict import pinyin_dict
        except ImportError:
            self.skipTest('pypinyin not installed')
        for cp in sorted(pinyin_dict.keys()):
            ch = chr(cp)
            self.assertEqual(pinyin_lite.single_pinyin(ch), lazy_pinyin(ch)[0])

    def test_roster_matcher_sounds_without_pypinyin(self):
        roster_matcher._sounds.cache_clear()
        with patch.dict(sys.modules, {'pypinyin': None}):
            self.assertEqual(roster_matcher._sounds('梓'), 'zi')
            self.assertEqual(roster_matcher._sounds('子'), 'zi')
            self.assertEqual(roster_matcher._sounds('轩'), roster_matcher._sounds('萱'))
        roster_matcher._sounds.cache_clear()

    def test_ocr_model_dir_env_override_and_search_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env_dir = root / 'env_models'
            extra_dir = root / 'extra_models'
            env_dir.mkdir()
            extra_dir.mkdir()
            (env_dir / 'PP-OCRv6_rec_small.onnx').write_bytes(b'rec-env')
            (extra_dir / 'PP-OCRv6_rec_small.onnx').write_bytes(b'rec-extra')
            (extra_dir / 'PP-OCRv6_det_small.onnx').write_bytes(b'det-extra')
            (extra_dir / 'ch_ppocr_cls_mobile.onnx').write_bytes(b'cls-extra')

            with patch.dict(os.environ, {'GRADEDESK_OCR_MODEL_DIR': str(env_dir)}), \
                 patch.object(ocr_setup, '_bundled_model_dir', return_value=None):
                self.assertEqual(ocr_setup.ocr_model_dir(), env_dir)
                found = ocr_setup.find_local_models(search_dirs=(extra_dir,))
                self.assertEqual(found['Rec.model_path'], str(env_dir / 'PP-OCRv6_rec_small.onnx'))
                self.assertEqual(found['Det.model_path'], str(extra_dir / 'PP-OCRv6_det_small.onnx'))
                self.assertEqual(found['Cls.model_path'], str(extra_dir / 'ch_ppocr_cls_mobile.onnx'))

    def test_create_rapidocr_targets_writable_cache_dir_when_unbundled(self):
        captured = {}

        class FakeRapidOCR:
            def __init__(self, params=None):
                captured['params'] = dict(params or {})

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / 'nested' / 'ocr-models'
            with patch.dict(os.environ, {'GRADEDESK_OCR_MODEL_DIR': str(target)}), \
                 patch.object(ocr_setup, '_bundled_model_dir', return_value=None), \
                 patch.dict(sys.modules, {'rapidocr': type('M', (), {'RapidOCR': FakeRapidOCR})()}):
                ocr_setup.create_rapidocr({'Det.limit_side_len': 1600})
            self.assertTrue(target.is_dir())
            self.assertEqual(captured['params']['Global.model_root_dir'], str(target))
            self.assertEqual(captured['params']['Det.limit_side_len'], 1600)
            self.assertNotIn('Det.model_path', captured['params'])

    def test_wrap_ocr_error_normalizes_to_oserror(self):
        err = ocr_setup.wrap_ocr_error(RuntimeError('network down'))
        self.assertIsInstance(err, OSError)
        self.assertIn('本地 OCR 模型不可用', str(err))

    def test_duplex_order_falls_back_to_pil_for_webp(self):
        import base64
        import io
        from PIL import Image, ImageDraw
        from core import duplex_order

        img = Image.new('RGB', (400, 560), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        for i in range(10, 380, 28):
            draw.rectangle((i, 40, i + 16, 180), outline=(0, 0, 0), width=3)
            draw.line((20, i + 120, 370, i + 140), fill=(0, 0, 0), width=2)
        buf = io.BytesIO()
        img.save(buf, format='WEBP')
        page = {'image': base64.b64encode(buf.getvalue()).decode('ascii')}

        with patch('core.duplex_order.cv2.imdecode', return_value=None):
            pts, desc = duplex_order._features(page)
        self.assertGreater(len(pts), 0)
        self.assertIsNotNone(desc)

        with patch('core.duplex_order.cv2.imdecode', return_value=None):
            with self.assertRaises(ValueError):
                duplex_order._features({'image': base64.b64encode(b'not-an-image').decode('ascii')})

    def test_win_backend_pruner_respects_pe_imports(self):
        import struct
        from scripts import prune_win_backend as pwb

        def make_pe64(import_dlls: list[str]) -> bytes:
            # Minimal valid PE32+ image with one section at RVA 0x1000 (file offset 0x200)
            pe_off = 0x80
            opt_size = 240  # PE32+ optional header with 16 data directories
            sec_rva = 0x1000
            sec_raw = 0x200

            # Build import descriptor table + ASCII DLL names inside section
            desc_count = len(import_dlls) + 1
            names_rel = desc_count * 20
            names_buf = bytearray()
            descs = bytearray()
            for dll in import_dlls:
                name_rva = sec_rva + names_rel + len(names_buf)
                names_buf.extend(dll.encode('ascii') + b'\0')
                descs.extend(struct.pack('<IIIII', 0, 0, 0, name_rva, 0))
            descs.extend(b'\0' * 20)
            section_data = bytes(descs + names_buf)

            buf = bytearray(sec_raw + len(section_data))
            buf[0:2] = b'MZ'
            struct.pack_into('<I', buf, 0x3C, pe_off)
            buf[pe_off:pe_off + 4] = b'PE\0\0'
            struct.pack_into('<HH', buf, pe_off + 6, 1, 0)  # NumberOfSections=1
            struct.pack_into('<H', buf, pe_off + 20, opt_size)
            opt_off = pe_off + 24
            struct.pack_into('<H', buf, opt_off, 0x20B)  # PE32+
            struct.pack_into('<I', buf, opt_off + 108, 16)  # NumberOfRvaAndSizes
            if import_dlls:
                struct.pack_into('<II', buf, opt_off + 112 + 8, sec_rva, len(descs))
            sec_off = opt_off + opt_size
            buf[sec_off:sec_off + 8] = b'.rdata\0\0'
            struct.pack_into('<IIII', buf, sec_off + 8, len(section_data), sec_rva, len(section_data), sec_raw)
            buf[sec_raw:sec_raw + len(section_data)] = section_data
            return bytes(buf)

        with tempfile.TemporaryDirectory() as tmp:
            backend = Path(tmp) / 'backend'
            internal = backend / '_internal'
            for rel, payload in (
                ('rapidocr/models/PP-OCRv6_rec_small.onnx', b'model' * 100),
                ('onnxruntime/transformers/foo.py', b'x' * 50),
                ('onnxruntime/ThirdPartyNotices.txt', b'notice'),
                ('onnxruntime/capi/onnxruntime_pybind11_state.pyd', make_pe64(['python312.dll', 'dxgi.dll'])),
                ('onnxruntime/capi/onnxruntime.dll', make_pe64(['dxgi.dll'])),
                ('cv2/cv2.pyd', make_pe64(['python3.dll'])),
                ('cv2/opencv_videoio_ffmpeg4110_64.dll', make_pe64(['msvcrt.dll'])),
                ('cv2/data/haarcascade_frontalface_default.xml', b'<xml/>'),
                ('PIL/_avif.cp312-win_amd64.pyd', make_pe64(['python312.dll'])),
                ('pymupdf/mupdf-devel/lib/mupdfcpp64.lib', b'libdata'),
                ('cv2/__init__.pyi', b'stub'),
            ):
                p = internal / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(payload)

            self.assertEqual(
                pwb.pe_imported_dlls(internal / 'onnxruntime/capi/onnxruntime_pybind11_state.pyd'),
                {'python312.dll', 'dxgi.dll'},
            )
            saved = pwb.prune_backend(backend, bundle_ocr=False)
            self.assertIn('onnxruntime_dead_dll', saved)
            self.assertIn('cv2_ffmpeg_dll', saved)
            self.assertIn('pil_avif', saved)
            self.assertIn('pymupdf_devel', saved)
            self.assertFalse((internal / 'onnxruntime/capi/onnxruntime.dll').exists())
            self.assertFalse((internal / 'cv2/opencv_videoio_ffmpeg4110_64.dll').exists())
            self.assertFalse((internal / 'rapidocr/models').exists())
            self.assertTrue((internal / 'onnxruntime/capi/onnxruntime_pybind11_state.pyd').exists())
            self.assertTrue((internal / 'cv2/cv2.pyd').exists())

            # Safety check: if a .pyd actually imports onnxruntime.dll, pruner MUST keep it!
            (internal / 'onnxruntime/capi/onnxruntime_pybind11_state.pyd').write_bytes(
                make_pe64(['python312.dll', 'onnxruntime.dll'])
            )
            (internal / 'onnxruntime/capi/onnxruntime.dll').write_bytes(make_pe64(['dxgi.dll']))
            (internal / 'rapidocr/models').mkdir(parents=True, exist_ok=True)
            (internal / 'rapidocr/models/det.onnx').write_bytes(b'det')
            saved2 = pwb.prune_backend(backend, bundle_ocr=True)
            self.assertNotIn('onnxruntime_dead_dll', saved2)
            self.assertTrue((internal / 'onnxruntime/capi/onnxruntime.dll').exists())
            self.assertTrue((internal / 'rapidocr/models/det.onnx').exists())

            wheels = Path(tmp) / 'wheels'
            wheels.mkdir()
            whl = wheels / 'opencv_python_headless-4.11.0.86-cp312-cp312-win_amd64.whl'
            whl.write_bytes(b'PK')
            self.assertEqual(pwb.find_slim_wheel(wheels, py_tag='cp312'), whl)
            self.assertIsNone(pwb.find_slim_wheel(wheels, py_tag='cp311'))


if __name__ == '__main__':
    unittest.main()
