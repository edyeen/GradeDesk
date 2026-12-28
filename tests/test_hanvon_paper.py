"""Offline 300 DPI feeder fixtures. No device, network or student images."""
from threading import Event, RLock
from types import SimpleNamespace
import unittest

import numpy as np

from core.geometry import decode, encode
from core.hanvon_paper import fit_hanvon_page
from core.scan_quality import enhanced_scan
from core.scan_size import measurement


PAPER = [195, 270]


def sheet(*, settings=PAPER, slope=0., left=95, width=2303, height=3189, tail=False, rails=True):
    rgb = np.full((3507, 2480, 3), 255, np.uint8)
    for y in range(24, height - 24):
        x = left + round((y - 1594) * slope)
        if rails:
            rgb[y, 24:x] = rgb[y, x+width:-24] = 0
        rgb[y, x:x+width] = 235
        rgb[y, x+100:x+120] = [200, 10, 60]
    if tail:
        rgb[3470:3484, 800:900] = 0
    return dict(encode(rgb, '合成卡'), **measurement([2480, 3507], settings, (300, 300)))


class HanvonPaperTests(unittest.TestCase):
    def test_tapered_backing_and_recovered_image(self):
        from core.hanvon_paper import recover_blank_page
        from core.reference_pair import mark_blank_reference
        p = sheet(left=65, slope=-.023)
        fitted = fit_hanvon_page(p,PAPER)
        self.assertEqual(fitted['scan_px'],[2303,3189])
        self.assertGreater(fitted['hanvon_rotation'],1.2)
        mark_blank_reference(fitted,PAPER)
        raw = dict(image=p['image'],name='GradeDesk000000.png',pdf_mm=None)
        recovered = recover_blank_page(raw,PAPER)
        self.assertEqual(recovered['raw_scan']['image'],raw['image'])
        self.assertEqual(recovered['pdf_mm'],PAPER)
        self.assertEqual(recovered['hanvon_crop_px'],fitted['hanvon_crop_px'])
        self.assertEqual(recovered['paper_reference'],fitted['paper_reference'])
        for other in (dict(raw,name='ordinary.png'),dict(raw,pdf_mm=[210,297]),p):
            self.assertIs(recover_blank_page(other,PAPER),other)

    def test_taper_does_not_override_wrong_width_or_tail(self):
        from core.hanvon_paper import recover_blank_page
        from core.reference_pair import mark_blank_reference
        for args in ({'width':2230},{'tail':True},{'rails':False}):
            p = sheet(left=65,slope=-.023,**args)
            self.assertNotIn('hanvon_crop_px',fit_hanvon_page(p,PAPER))
            with self.assertRaisesRegex(ValueError,'未能确认'):
                recover_blank_page(dict(image=p['image'],name='Page000001.png'),PAPER)
        with self.assertRaisesRegex(ValueError,'实物扫描 PDF'):
            mark_blank_reference({'pdf_mm':[210,297]},PAPER)

    def test_shifted_card_is_translated_without_resizing(self):
        page = sheet(left=72)
        work = fit_hanvon_page(page, PAPER)
        self.assertEqual(work['hanvon_crop_px'], [72, 0, 2375, 3189])
        self.assertEqual(work['hanvon_canvas_px'], [2480, 3507])
        self.assertEqual(work['scan_px'], [2303, 3189])
        self.assertEqual(work['pdf_mm'], PAPER)
        self.assertEqual(work['scan_policy'], 'normal')
        self.assertFalse(work.get('hanvon_paper_check'))
        np.testing.assert_array_equal(decode(work), decode(page)[:3189, 72:2375])
        self.assertIs(fit_hanvon_page(work, PAPER), work)
        self.assertEqual(page['scan_policy'], 'verify')

    def test_skew_keeps_vertical_guide_on_same_column(self):
        page = sheet(slope=.009)
        work = fit_hanvon_page(page, PAPER)
        self.assertAlmostEqual(work['hanvon_rotation'], -.516, places=2)
        a = decode(work)
        for y in (100, 1500, 3100):
            self.assertLess(a[y, 110, 1], 25)
            self.assertGreater(a[y, 85, 1], 200)

    def test_missing_backing_wrong_width_or_ink_beyond_sheet_is_not_cropped(self):
        for options in (dict(rails=False), dict(width=2220), dict(tail=True)):
            with self.subTest(options=options):
                page = sheet(**options)
                work = fit_hanvon_page(page, PAPER)
                self.assertTrue(work['hanvon_paper_check'])
                self.assertEqual(work['image'], page['image'])
                self.assertEqual(work['scan_px'], [2480, 3507])
                self.assertEqual(work['scan_policy'], 'verify')
                self.assertNotIn('hanvon_crop_px', work)

    def test_valid_a4_or_suspect_feed_stays_untouched(self):
        page = sheet(settings=[210, 297], rails=False)
        self.assertIs(fit_hanvon_page(page, [210, 297]), page)
        for override in (dict(suspect_feed=True), dict(scan_dpi=200), dict(scan_px=[2500, 3507])):
            original = dict(page, **override)
            self.assertIs(fit_hanvon_page(original, PAPER), original)

    def test_detect_16k_on_a4_but_require_verification(self):
        settings = [210, 297]
        work = fit_hanvon_page(sheet(settings=settings), settings)
        self.assertEqual(work['scan_policy'], 'verify')
        self.assertTrue(work['hanvon_paper_check'])
        self.assertEqual(work['scan_px'], [2303, 3189])
        self.assertEqual(work['pdf_mm'], work['scan_mm'])
        self.assertEqual(settings, [210, 297])

    def test_mixed_in_a5_still_requires_rescan(self):
        page = sheet(left=366, width=1748, height=2480)
        work = fit_hanvon_page(page, PAPER)
        self.assertEqual(work['scan_px'], [1748, 2480])
        self.assertTrue(work['hanvon_paper_check'])
        self.assertEqual(work['scan_policy'], 'rescan')

    def test_scan_and_batch_keep_order_raw_and_warn_only_on_uncertain_sheet(self):
        from server.workflow_ops import get_batches_state
        originals = [sheet(), sheet(tail=True)]
        def capture(directory, paper, duplex, progress, enqueue, driver_ui, cancel):
            self.assertFalse(driver_ui)
            enqueue(originals[:1])
            enqueue(originals)
            return originals
        pages = enhanced_scan(capture, None, PAPER, False, lambda _: None, None, Event())
        self.assertEqual([p['raw_scan'] for p in pages], originals)
        self.assertEqual([p['scan_px'] for p in pages], [[2303, 3189], [2480, 3507]])
        for page in pages:
            self.assertTrue(page['scan_enhanced'])
            self.assertNotIn('hanvon_crop_px', page['raw_scan'])
        project = dict(batches=[dict(id='test')], runs=[],
                       submissions=[dict(batch_id='test', pages=[p]) for p in pages])
        session = SimpleNamespace(project=project, _lock=RLock(),
                                  local_preferences=SimpleNamespace(working_class_id=lambda: None))
        rows = get_batches_state(session)['batches'][0]['submissions']
        self.assertEqual([s['sheet_no'] for s in rows if s['paper_check']], [2])
