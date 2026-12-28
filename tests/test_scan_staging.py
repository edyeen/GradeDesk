"""Synthetic scans only. No scanner, project files or online services required."""
import base64
import copy
import errno
import hashlib
import io
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from PIL import Image

from core import image_store
from core.image_store import AssetWriter, ImageRef, asset_directory, image_base64_hash, image_bytes
from core.project_store import load_project, write_project
from core.scan_staging import ScanStaging


def page(index, fmt='PNG', size=(20, 25)):
    data = io.BytesIO()
    Image.new('RGB', size, (index, 10, 70)).save(data, fmt, compress_level=0)
    return {'name': f'第 {index} 面', 'image': base64.b64encode(data.getvalue()).decode('ascii')}


def spool_path(saved):
    ref = saved['image_ref']
    return ref.root / Path(ref).name


class ScanStagingTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.target = Path(folder.name) / 'scan.gradedesk.json'
        self.assets = asset_directory(self.target)

    def test_cumulative_duplex_rebind_and_reopen(self):
        pages = []
        with ScanStaging() as stage:
            with patch('core.scan_staging.stage_scan_image', wraps=image_store.stage_scan_image) as stage_one:
                for i in range(80):
                    # 40 identical blank backs remain 40 distinct physical pages.
                    shade = i if i % 2 == 0 else 255
                    pages.append(dict(page(shade, 'JPEG'), raw_scan=page(shade), sequence=i))
                    stage.push(pages)
                original = copy.deepcopy(pages)
                saved = stage.finish(pages)
                self.assertEqual(stage_one.call_count, 160)
            root = spool_path(saved[0]).parent
            self.assertNotIn('image', saved[0]['raw_scan'])
            self.assertEqual(image_base64_hash(saved[0]), image_base64_hash(pages[0]))
            with patch('core.image_store._write_chunks_once', wraps=image_store._write_chunks_once) as writes:
                write_project(self.target, {'pending_scan': {'fronts': saved[::2], 'backs': saved[1::2]}})
                self.assertEqual(writes.call_count, 0)
        self.assertFalse(root.exists())
        self.assertEqual(original, pages)
        distinct = {image_bytes(part) for p in pages for part in (p, p['raw_scan'])}
        self.assertEqual(len(list(self.assets.iterdir())), len(distinct))
        loaded = load_project(self.target)['pending_scan']
        for group in (saved, [p for pair in zip(loaded['fronts'], loaded['backs']) for p in pair]):
            self.assertEqual([p['sequence'] for p in group], list(range(80)))
            for row, source in zip(group, pages):
                for result, expected in ((row, source), (row['raw_scan'], source['raw_scan'])):
                    self.assertIs(type(result['image_ref']), ImageRef)
                    self.assertEqual(result['image_ref'].root, self.assets)
                    self.assertEqual(image_bytes(result), image_bytes(expected))

    def test_incomplete_notifications_and_final_selection(self):
        a, b, c = page(1), page(2), page(3)
        a['raw_scan'] = page(4)
        with ScanStaging() as stage:
            stage.push([a, b])
            a['image'] = page(5)['image']
            final = [b, c, a, b]
            saved = stage.finish(final)
            self.assertIn('image_ref', saved[0])
            self.assertIn('image', saved[1])
            self.assertIn('image', saved[2])
            self.assertIn('image_ref', saved[2]['raw_scan'])
            write_project(self.target, {'blank': saved})
        self.assertEqual([image_bytes(p) for p in saved], [image_bytes(p) for p in final])
        self.assertEqual(image_bytes(saved[2]['raw_scan']), image_bytes(a['raw_scan']))
        self.assertIn('image', a['raw_scan'])

    def test_push_does_not_wait_and_abort_cleans_owned_files(self):
        started, release, timed_out = Event(), Event(), Event()
        roots = []

        def blocked(root, encoded):
            roots.append(root)
            started.set()
            if not release.wait(5):
                timed_out.set()
            return image_store.stage_scan_image(root, encoded)

        with patch('core.scan_staging.stage_scan_image', side_effect=blocked), self.assertRaisesRegex(ValueError, 'stop'):
            with ScanStaging() as stage:
                try:
                    stage.push([page(1)])
                    self.assertTrue(started.wait(5))
                    raise ValueError('stop')
                finally:
                    release.set()
        self.assertFalse(timed_out.is_set(), 'push waited for disk I/O')
        self.assertFalse(roots[0].exists())
        self.assertFalse(self.assets.exists())

    def test_disabled_no_notifications_and_disk_full(self):
        pages = [page(1)]
        with ScanStaging(enabled=False) as stage:
            stage.push(pages)
            self.assertIs(stage.finish(pages), pages)
        with ScanStaging() as stage:
            saved = stage.finish(pages)
            self.assertEqual(saved, pages)
            self.assertIsNot(saved[0], pages[0])
            with patch('core.project_store._write_atomic', side_effect=OSError('full')), self.assertRaises(OSError):
                write_project(self.target, {'blank': saved})
            self.assertFalse(self.assets.exists())
        with patch('core.scan_staging.tempfile.TemporaryDirectory', side_effect=PermissionError()), ScanStaging() as stage:
            stage.push(pages)
            self.assertIs(stage.finish(pages), pages)
        with ScanStaging() as stage:
            with patch('core.image_store.os.fsync', side_effect=OSError(errno.ENOSPC, 'full')):
                stage.push(pages)
                self.assertEqual(stage.finish(pages), pages)

    def test_short_cleanup_lock_retries(self):
        with patch('core.scan_staging.time.sleep') as sleep, ScanStaging() as stage:
            pages = [page(1)]
            stage.push(pages)
            root = spool_path(stage.finish(pages)[0]).parent
            cleanup = stage._folder.cleanup
            attempts = []

            def locked_once():
                if not attempts:
                    attempts.append(1)
                    raise PermissionError()
                cleanup()

            stage._folder.cleanup = locked_once
        self.assertFalse(root.exists())
        sleep.assert_called_once()

    def test_large_scan_decoded_in_chunks(self):
        original = page(1, size=(1000, 900))
        with ScanStaging() as stage:
            with patch('core.image_store.base64.b64decode', wraps=base64.b64decode) as decode:
                stage.push([original])
                saved = stage.finish([original])
                write_project(self.target, {'blank': saved})
                self.assertGreater(decode.call_count, 1)
                self.assertLess(max(len(call.args[0]) for call in decode.call_args_list), len(original['image']))
        self.assertEqual(image_bytes(saved[0]), image_bytes(original))

    def test_changed_stamp_content_or_missing_file_falls_back_to_original(self):
        pages = [page(1), page(2), page(3)]
        with ScanStaging() as stage:
            stage.push(pages)
            saved = stage.finish(pages)
            spool_path(saved[0]).unlink()
            saved[1]['image_ref'].stamp = (0, 0, 0, 0)
            damaged = spool_path(saved[2])
            damaged.write_bytes(image_bytes(page(7)))
            saved[2]['image_ref'].stamp = image_store._file_stamp(damaged, None)
            with patch('core.image_store._write_chunks_once', wraps=image_store._write_chunks_once) as writes:
                write_project(self.target, {'blank': saved})
                self.assertEqual(writes.call_count, 3)
        self.assertEqual([image_bytes(p) for p in saved], [image_bytes(p) for p in pages])

    def test_different_volume_and_short_name_collision(self):
        pages = [page(1)]
        digest = hashlib.sha256(image_bytes(pages[0])).hexdigest()
        other = image_bytes(page(9))
        self.assets.mkdir()
        short = self.assets / (digest[:16] + '.png')
        short.write_bytes(other)
        existing = {'image_ref': ImageRef('assets/' + short.name, self.assets)}
        with ScanStaging() as stage:
            stage.push(pages)
            saved = stage.finish(pages)
            operation = 'os.rename' if os.name == 'nt' else 'os.link'
            with patch(operation, side_effect=OSError(errno.EXDEV, 'other volume')):
                write_project(self.target, {'blank': saved + [existing]})
        self.assertEqual(image_bytes(saved[0]), image_bytes(pages[0]))
        self.assertEqual(saved[0]['image_ref'], 'assets/' + digest + '.png')
        self.assertEqual(short.read_bytes(), other)

    def test_failed_manifest_does_not_remove_existing_asset_and_can_retry(self):
        write_project(self.target, {'blank': [page(1)]})
        before = self.target.read_bytes()
        files = list(self.assets.iterdir())
        pages = [dict(page(1), raw_scan=page(2)), dict(page(3), raw_scan=page(4))]
        with ScanStaging() as stage:
            stage.push(pages[:1])
            saved = stage.finish(pages)
            self.assertIn('image', saved[1]['raw_scan'])
            with patch('core.project_store._write_atomic', side_effect=OSError('full')), self.assertRaises(OSError):
                write_project(self.target, {'blank': saved})
            self.assertEqual(before, self.target.read_bytes())
            self.assertEqual(files, list(self.assets.iterdir()))
            write_project(self.target, {'blank': saved})
        for row, original in zip(saved, pages):
            self.assertEqual(image_bytes(row['raw_scan']), image_bytes(original['raw_scan']))

    def test_pdf_temporary_page_still_copied(self):
        data = image_bytes(page(1))
        pdf = AssetWriter(self.target.parent / 'pdf').stage_image(data, 'PDF')
        source = spool_path(pdf)
        with ScanStaging() as stage:
            stage.push([pdf])
            saved = stage.finish([pdf])
            write_project(self.target, {'blank': saved})
        self.assertEqual(source.read_bytes(), data)
        self.assertEqual(image_bytes(saved[0]), data)
        self.assertEqual(saved[0]['image_ref'].root, self.assets)
