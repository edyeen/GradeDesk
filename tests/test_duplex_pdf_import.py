import base64, io, unittest
import numpy as np
from PIL import Image
from core.batching import append_duplex_pdf,pair_pages
from core.engine import pdf_pages,fitz
from core.image_store import encode_jpeg

class DuplexPDFTest(unittest.TestCase):
    def test_pdf(self):
        with fitz.open() as doc:
            for _ in range(4):
                doc.new_page(width=120,height=180)
            pages=pdf_pages(doc.tobytes(),'test.pdf')
        pending=dict(fronts=[],backs=[],reverse=True)
        append_duplex_pdf(pending,pages)
        self.assertEqual([x['pages'] for x in pair_pages(**pending)],[pages[:2],pages[2:]])
        self.assertFalse(pending['reverse'])

    def test_text_pdf_keeps_png_and_pixel_identical_scan_pdf_uses_jpeg(self):
        with fitz.open() as doc:
            page=doc.new_page(width=595,height=842)
            page.insert_text((40,60),'1. 2 + 3 = 5')
            text=doc.tobytes()
        [text_page]=pdf_pages(text,'文字卷.pdf')
        self.assertTrue(base64.b64decode(text_page['image']).startswith(b'\x89PNG'))

        rng=np.random.default_rng(20261224)
        grain=np.repeat(rng.integers(205,255,(900,600,1),dtype=np.uint8),3,axis=2)
        buf=io.BytesIO(); Image.fromarray(grain).save(buf,format='JPEG',quality=92)
        with fitz.open() as doc:
            page=doc.new_page(width=600*72/300,height=900*72/300)
            page.insert_image(page.rect,stream=buf.getvalue())
            scan=doc.tobytes()
        [scan_page]=pdf_pages(scan,'扫描卷.pdf')
        self.assertTrue(base64.b64decode(scan_page['image']).startswith(b'\xff\xd8'))
        self.assertEqual(scan_page['pdf_mm'],[600*72/300*25.4/72,900*72/300*25.4/72])

        # Sparse PNG-embedded scans stay lossless PNG; ordinary scans with an
        # invisible OCR layer still use high-quality JPEG.
        png=io.BytesIO(); Image.new('RGB',(600,900),'white').save(png,format='PNG')
        with fitz.open() as doc:
            page=doc.new_page(width=600*72/300,height=900*72/300)
            page.insert_image(page.rect,stream=png.getvalue())
            [fallback]=pdf_pages(doc.tobytes(),'无损扫描卷.pdf')
        self.assertTrue(base64.b64decode(fallback['image']).startswith(b'\x89PNG'))
        with fitz.open() as doc:
            page=doc.new_page(width=600*72/300,height=900*72/300)
            page.insert_image(page.rect,stream=buf.getvalue())
            page.insert_text((10,20),'1. word',render_mode=3)
            [mixed]=pdf_pages(doc.tobytes(),'隐形文字层扫描卷.pdf')
        self.assertTrue(base64.b64decode(mixed['image']).startswith(b'\xff\xd8'))

    def test_high_entropy_large_page_encodes_as_jpeg(self):
        rng = np.random.default_rng(20261224)
        for height, width in ((1300, 1300), (3508, 2480)):
            with self.subTest(size=(width, height)):
                noisy = rng.integers(0, 256, (height, width, 3), dtype=np.uint8)
                data = encode_jpeg(noisy)
                self.assertTrue(data.startswith(b'\xff\xd8\xff'))
                with Image.open(io.BytesIO(data)) as im:
                    self.assertEqual(im.size, (width, height))
                    self.assertEqual(im.mode, 'RGB')

    def test_append(self):
        p=dict(fronts=[1,3],backs=[4,2],reverse=True)
        append_duplex_pdf(p,[5,6])
        self.assertEqual([x['pages'] for x in pair_pages(**p)],[[1,2],[3,4],[5,6]])

    def test_reject(self):
        for f,pages in [([],[]),([],[1,2,3]),([1],[2,3])]:
            p=dict(fronts=f,backs=[],reverse=True)
            with self.assertRaises(ValueError):append_duplex_pdf(p,pages)
            self.assertEqual(p,dict(fronts=f,backs=[],reverse=True))

    def test_class(self):
        p=dict(fronts=[],backs=[],reverse=True)
        append_duplex_pdf(p,list(range(1,89)))
        self.assertEqual([x['pages'] for x in pair_pages(**p)],[[i,i+1] for i in range(1,89,2)])

    def test_scanner_requests_both_sides(self):
        from unittest.mock import Mock
        from core.workflow import Workflow
        app=Mock()
        app.locked.return_value=False
        app.scan_worker.side_effect=lambda job,callback:callback(job())
        app.scan_pages.return_value=[1,2]
        done=Mock()
        Workflow.acquire(app,done,True,batch_scan=True,duplex_scan=True)
        self.assertEqual(app.scan_pages.call_args.kwargs,{'duplex':True})
        done.assert_called_once_with([1,2])
        Workflow.acquire(app,done,True,batch_scan=True)
        self.assertFalse(app.scan_pages.call_args.kwargs.get('duplex'))
