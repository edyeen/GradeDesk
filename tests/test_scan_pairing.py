"""第 3 步的模拟进纸和按份分组，不调用真实扫描仪。"""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from server.session import WorkspaceSession
from server import workflow_ops as wf


def pages(*names):
    return [{'name': name} for name in names]


class ScanPairingTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.session = WorkspaceSession(self.root)
        self.session.project.update(blank=[{}, {}], batches=[], submissions=[])
        self.enterContext(patch.object(wf, '_checkpoint'))
        self.enterContext(patch.object(self.session, 'state_summary', return_value={}))
        self.enterContext(patch.object(wf, 'paper_ok', return_value=True))
        self.enterContext(patch.object(self.session.class_register, 'list', return_value=[{'id': 'a', 'name': '一班'}]))

    def files(self, *names):
        paths = []
        for name in names:
            path = self.root / name
            path.touch()
            paths.append(str(path))
        return paths

    def test_front_then_back_reversed_preview_and_moves(self):
        with patch.object(wf, 'capture', side_effect=[pages('f1', 'f2'), pages('b2', 'b1')]) as scan:
            wf.import_pending_pages(self.session, side='fronts', paths=[], scan=True, name='周练', class_id='a')
            wf.import_pending_pages(self.session, side='backs', paths=[], scan=True)
        self.assertEqual([call.args[-1] for call in scan.call_args_list], [False, False])
        with patch.object(wf, 'image_bytes', side_effect=lambda p: p['name'].encode()):
            self.assertEqual(wf.read_extra_media(self.session, 'pending_back', 0)[0], b'b2')
            pending = wf.update_pending_options(self.session, reverse=True)['batches']['pending']
            self.assertEqual(pending['rows'][0]['back']['name'], 'b1')
            self.assertEqual(wf.read_extra_media(self.session, 'pending_back', 0)[0], b'b1')
            wf.edit_pending_item(self.session, side='backs', row=0, action='move', target_row=1)
            self.assertEqual(wf.read_extra_media(self.session, 'pending_back', 0)[0], b'b2')
            wf.edit_pending_item(self.session, side='backs', row=1, action='move', target_row=0)
        result = wf.commit_pending_batch(self.session)
        self.assertEqual(result['count'], 2)
        batch = self.session.project['batches'][0]
        self.assertEqual((batch['name'], batch['classroom']['id']), ('周练', 'a'))
        self.assertEqual([s['pages'] for s in self.session.project['submissions']], [pages('f1', 'b1'), pages('f2', 'b2')])

    def test_missing_back_can_be_filled_after_move(self):
        with patch.object(wf, 'capture', side_effect=[pages('f1', 'f2'), pages('b2'), pages('b1')]):
            wf.import_pending_pages(self.session, side='fronts', paths=[], scan=True)
            wf.import_pending_pages(self.session, side='backs', paths=[], scan=True)
            with self.assertRaisesRegex(ValueError, '缺少正面或背面'):
                wf.commit_pending_batch(self.session)
            wf.edit_pending_item(self.session, side='backs', row=0, action='move', target_row=1)
            wf.import_pending_pages(self.session, side='backs', paths=[], scan=True)
        wf.commit_pending_batch(self.session)
        self.assertEqual([s['pages'] for s in self.session.project['submissions']], [pages('f1', 'b1'), pages('f2', 'b2')])

    def test_no_pairing_across_odd_duplex_pdfs(self):
        paths = self.files('a.pdf', 'b.pdf')
        with patch.object(wf, 'load_pages', side_effect=[pages('f1'), pages('b1', 'f2', 'b2')]):
            with self.assertRaisesRegex(ValueError, 'a.pdf.*偶数'):
                wf.import_pending_pages(self.session, side='duplex', paths=paths)
        self.assertFalse(self.session.project.get('pending_scan'))

    def test_no_booklet_split_across_pdfs(self):
        self.session.project['blank'] = [{}] * 3
        paths = self.files('a.pdf', 'b.pdf')
        with patch.object(wf, 'load_pages', side_effect=[pages('1', '2'), pages('3', '4', '5', '6')]):
            with self.assertRaisesRegex(ValueError, 'a.pdf.*完整分组'):
                wf.import_pending_pages(self.session, side='fronts', paths=paths)
        self.assertEqual(self.session.project['submissions'], [])
        self.assertEqual(self.session.project['batches'], [])

    def test_booklet_selection_preserves_class_and_images(self):
        self.session.project['blank'] = [{}] * 4
        self.session.project.pop('batches', None)
        self.session.project.pop('submissions', None)
        paths = self.files('a.pdf', 'b1.png', 'b2.png', 'b4.png')
        with patch.object(wf, 'load_pages', side_effect=[pages('a1', 'a2', 'a4'), pages('b1'), pages('b2'), pages('b4')]):
            result = wf.import_pending_pages(self.session, side='fronts', paths=paths,
                                             name='周测', class_id='a', booklet_pages='1-2,4')
        self.assertEqual(result['count'], 2)
        batch = self.session.project['batches'][0]
        self.assertEqual((batch['id'], batch['name'], batch['classroom']['id']), (result['batch_id'], '周测', 'a'))
        self.assertEqual(self.session.project['submissions'][1]['pages'], pages('b1', 'b2', 'b4'))
        self.assertEqual(self.session.project['submissions'][1]['mapping'], [1, 2, 4])
        self.assertFalse(self.session.project.get('pending_scan'))

    def test_booklet_duplex_scanner_requires_even_pages(self):
        self.session.project['blank'] = [{}] * 5
        with patch.object(wf, 'capture', return_value=pages('1', '2', '3', '4')) as scan:
            with self.assertRaisesRegex(ValueError, '偶数面'):
                wf.import_pending_pages(self.session, side='duplex', paths=[], scan=True)
            scan.assert_not_called()
            result = wf.import_pending_pages(self.session, side='duplex', paths=[], scan=True, booklet_pages='1-4')
            self.assertTrue(scan.call_args.args[-1])
        self.assertEqual(result['count'], 1)
        self.assertEqual(self.session.project['submissions'][0]['mapping'], [1, 2, 3, 4])


if __name__ == '__main__':
    unittest.main()
