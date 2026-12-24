"""Offline checks for ordinary file bounds and staged desktop PDF imports."""
import copy
import errno
import io
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import mock_open, patch

import fitz
from PIL import Image

from core.engine import load_pages
from core.image_store import AssetWriter, asset_directory, image_bytes
from core.project_store import load_project, project_id
from server.session import ProjectConflictError, WorkspaceSession
from server.workflow_ops import import_stack, pdf_import_status


class OrdinaryImportTests(unittest.TestCase):
    def test_size_checked_before_read(self):
        for path, hint in [('large.PDF', '整叠.*200 面'), ('large.jpg', '缩小')]:
            with self.subTest(path=path), patch('core.engine.open', mock_open()) as stream, \
                    patch('core.engine.os.fstat', return_value=SimpleNamespace(st_size=100*1024**2+1)):
                with self.assertRaisesRegex(ValueError, hint):
                    load_pages(path)
                stream().read.assert_not_called()

    def test_growing_file(self):
        with patch('core.engine.open', mock_open(read_data=b'abcd')) as stream, \
                patch('core.engine.os.fstat', return_value=SimpleNamespace(st_size=2)):
            with self.assertRaisesRegex(ValueError, '大小发生变化'):
                load_pages('growing.pdf')
            stream().read.assert_called_once_with(3)


class StagedPdfTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.session = WorkspaceSession(folder.name)
        project_id(self.session.project)
        self.path = Path(folder.name) / 'scan.pdf'
        self.images = []
        with fitz.open() as doc:
            for i in range(4):
                buf = io.BytesIO()
                Image.new('RGB', (300, 400), (220, 220, 220 - i*30)).save(buf, 'JPEG', dpi=(300, 300))
                self.images.append(buf.getvalue())
                page = doc.new_page(width=72, height=96)
                xref = page.insert_image(page.rect, stream=self.images[-1])
                doc.xref_set_key(xref, 'ColorSpace', '/DeviceRGB')
                if i == 1:
                    page.draw_rect((10, 10, 35, 35), fill=(1, 0, 0))
            doc.save(self.path)
        self.staged = []
        stage = AssetWriter.stage_image

        def record(writer, data, label):
            self.staged.append(writer.root.parent)
            return stage(writer, data, label)

        self.enterContext(patch.object(AssetWriter, 'stage_image', record))

    def run_stack(self, **opts):
        return import_stack(self.session, source='pdf', paths=[str(self.path)], duplex=True,
                            answer_source='student', import_id='current', **opts)

    def assert_clean(self):
        self.assertTrue(self.staged)
        self.assertFalse(any(directory.exists() for directory in self.staged))
        self.assertIsNone(self.session._pdf_import)

    def test_duplex_reopen_preserves_jpeg_and_rendered_overlay(self):
        checkpoint = self.session.checkpoint

        def save():
            status = pdf_import_status(self.session, 'current', cancel=True)
            self.assertFalse(status['cancellable'])
            self.assertIn('保存', status['message'])
            return checkpoint()

        with patch.object(self.session, 'checkpoint', save):
            self.assertEqual(self.run_stack()['count'], 2)
        self.assert_clean()
        for project in (self.session.project, load_project(self.session.path)):
            pages = [p for row in project['submissions'] for p in row['pages']]
            self.assertEqual([p['name'] for p in pages], [f'整叠扫描第 {i} 面' for i in range(1, 5)])
            for p in project['blank'] + pages:
                self.assertNotIn('image', p)
                self.assertEqual(p['image_ref'].root, asset_directory(self.session.path))
            for i in (0, 2, 3):
                self.assertEqual(image_bytes(pages[i]), self.images[i])
            with Image.open(io.BytesIO(image_bytes(pages[1]))) as im:
                self.assertEqual(im.format, 'PNG')
                self.assertEqual(im.getpixel((im.width//4, im.height//4)), (255, 0, 0))

    def test_cancel_only_current_then_retry(self):
        before = copy.deepcopy(self.session.project)

        def cancel(message):
            self.assertFalse(pdf_import_status(self.session, 'stale', cancel=True)['cancellable'])
            self.assertTrue(pdf_import_status(self.session, 'current')['cancellable'])
            if self.staged:
                pdf_import_status(self.session, 'current', cancel=True)

        with self.assertRaisesRegex(ValueError, '已取消'):
            self.run_stack(progress=cancel)
        self.assert_clean()
        self.assertEqual(len(self.staged), 1)
        self.assertEqual(before, self.session.project)
        self.assertIsNone(self.session.path)
        self.assertEqual(self.run_stack()['count'], 2)

    def test_project_switched(self):
        before = copy.deepcopy(self.session.project)

        def switch(message):
            self.session.project_generation += 1

        with self.assertRaises(ProjectConflictError):
            self.run_stack(progress=switch)
        self.assert_clean()
        self.assertEqual(self.session.project, before)

    def test_no_space_during_staging(self):
        before = copy.deepcopy(self.session.project)
        with patch('core.image_store._write_once', side_effect=OSError(errno.ENOSPC, 'full')):
            with self.assertRaisesRegex(ValueError, '空间不足'):
                self.run_stack()
        self.assert_clean()
        self.assertEqual(self.session.project, before)
        self.assertIsNone(self.session.path)

    def test_save_failure_preserves_existing_manifest_and_shared_asset(self):
        self.session.project['notes'] = ['保留']
        self.session.checkpoint()
        target = self.session.path
        original = target.read_bytes()
        root = asset_directory(target)
        AssetWriter(target).stage_image(self.images[0], 'existing')
        self.staged.clear()
        existing = list(root.iterdir())
        self.session.dirty = True
        before = copy.deepcopy(self.session.project)
        with patch('core.project_store._write_atomic', side_effect=OSError(errno.ENOSPC, 'full')):
            with self.assertRaisesRegex(ValueError, '空间不足'):
                self.run_stack()
        self.assert_clean()
        self.assertEqual(target.read_bytes(), original)
        self.assertEqual(list(root.iterdir()), existing)
        self.assertEqual(existing[0].read_bytes(), self.images[0])
        self.assertEqual(self.session.project, before)
        self.assertTrue(self.session.dirty)

    def test_preview_failure_after_checkpoint_keeps_readable_project(self):
        with patch('server.workflow_ops.get_batches_state', side_effect=ValueError('preview')):
            with self.assertRaisesRegex(ValueError, '已保存'):
                self.run_stack()
        self.assert_clean()
        for project in (self.session.project, load_project(self.session.path)):
            self.assertEqual(image_bytes(project['submissions'][1]['pages'][1]), self.images[3])

    def test_reject_invalid_pdf_before_staging(self):
        self.path.write_bytes(b'%PDF-broken')
        with self.assertRaisesRegex(ValueError, '检查文件'):
            self.run_stack()
        self.assertIsNone(self.session._pdf_import)
        for count, encrypted, reason in [(3, False, '奇数'), (202, False, '200'), (4, True, '未加密')]:
            self.path = self.path.with_name(f'invalid-{count}.pdf')
            with fitz.open() as doc:
                for _ in range(count):
                    doc.new_page()
                options = dict(encryption=fitz.PDF_ENCRYPT_AES_256, user_pw='test') if encrypted else {}
                doc.save(self.path, **options)
            with self.assertRaisesRegex(ValueError, reason):
                self.run_stack()
            self.assertFalse(self.staged)
            self.assertIsNone(self.session._pdf_import)
