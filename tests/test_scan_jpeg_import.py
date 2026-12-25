"""Synthetic scan imports. Based on wqh227's #34 format checks, with a lossless gate."""
import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import cv2
import fitz
import numpy as np
from PIL import Image

from core.engine import load_pages, page_raster, pdf_pages
from core.geometry import decode
from core.hanvon_stack import read_stack_pdf
from core.image_store import image_bytes, image_mime
from core.ink import analyze_ink
from core.project_store import load_project, new_project, write_project


def encoded(pixels, fmt='JPEG', **options):
    out = io.BytesIO()
    Image.fromarray(pixels).save(out, fmt, **options)
    return out.getvalue()


def add_page(doc, raw, w=600, h=800):
    pg = doc.new_page(width=w*72/300, height=h*72/300)
    x = pg.insert_image(pg.rect, stream=raw)
    doc.xref_set_key(x, 'ColorSpace', '/DeviceRGB')
    return pg


class ScanStorage(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        rng = np.random.default_rng(20261224)
        self.pixels = np.repeat(rng.integers(205, 255, (800, 600, 1), dtype=np.uint8), 3, axis=2)
        self.jpeg = encoded(self.pixels, quality=92)

    def test_original_jpeg_path_pdf_and_reopen(self):
        path = self.root/'scan.jpg'
        path.write_bytes(self.jpeg)
        photo, = load_pages(path)
        with fitz.open() as doc:
            page = add_page(doc, self.jpeg)
            baseline = page_raster(page)
            scan, = pdf_pages(doc.tobytes(), 'scan')
        self.assertLess(len(self.jpeg), len(baseline.tobytes('png')))
        for item in (photo, scan):
            self.assertEqual(image_bytes(item), self.jpeg)
            self.assertEqual(image_mime(item), 'image/jpeg')
            self.assertEqual(decode(item).tobytes(), baseline.samples)
        project = new_project()
        project['blank'] = [photo, scan]
        target = self.root/'test.gradedesk.json'
        write_project(target, project)
        for item in load_project(target)['blank']:
            self.assertEqual(image_bytes(item), self.jpeg)
            self.assertEqual(image_mime(item), 'image/jpeg')

    def test_text_page_keeps_png_and_scan_pages_use_jpeg(self):
        path = self.root/'multi.pdf'
        with fitz.open() as doc:
            doc.new_page(width=144,height=192).insert_text((15,20),'1. printed')
            for mode in (0,3):
                add_page(doc, self.jpeg).insert_text((15,20),'2. answer',render_mode=mode)
            add_page(doc, self.jpeg).draw_line((20,30),(40,60),color=(1,0,0),width=3)
            add_page(doc, self.jpeg).add_rect_annot((30,30,65,70))
            add_page(doc, self.jpeg).set_rotation(90)
            add_page(doc, encoded(self.pixels,'PNG'))
            add_page(doc, self.jpeg).insert_image((5,5,50,65),stream=self.jpeg)
            doc.save(path)
        for stack in (False,True):
            rows = read_stack_pdf(path, True, lambda msg: None) if stack else load_pages(path)
            with fitz.open(path) as doc:
                self.assertEqual(len(rows), len(doc))
                for i, row in enumerate(rows):
                    with self.subTest(stack=stack, page=i):
                        expected = page_raster(doc[i],scan=stack)
                        if i == 0:
                            self.assertEqual(image_mime(row), 'image/png')
                            self.assertEqual(decode(row).tobytes(),expected.samples)
                        else:
                            self.assertEqual(image_mime(row), 'image/jpeg')
                            self.assertEqual(decode(row).shape[:2], (expected.height, expected.width))
        self.assertIn('native_fields', rows[0])
        self.assertNotIn('native_fields', rows[2])

    def test_sparse_page_never_grows_and_stack_still_reuses_original(self):
        data = encoded(np.full_like(self.pixels,255), quality=95, subsampling=0)
        photo = self.root/'sparse.jpg'
        photo.write_bytes(data)
        path = self.root/'sparse.pdf'
        with fitz.open() as doc:
            add_page(doc,data)
            doc.save(path)
        for source in (photo,path):
            row, = load_pages(source)
            self.assertEqual(image_mime(row),'image/png')
            self.assertLess(len(image_bytes(row)), len(data))
            self.assertTrue(np.all(decode(row)==255))
        row, = read_stack_pdf(path,False,lambda msg:None)
        self.assertEqual(image_bytes(row),data)

    def test_clipped_scan_keeps_hidden_pixels_out_of_both_imports(self):
        # Clipping can leave a single full-size image in the display list.
        with fitz.open() as doc:
            page = add_page(doc, self.jpeg)
            stream = page.get_contents()[0]
            doc.update_stream(stream, b'0 0 80 192 re W n\n'+doc.xref_stream(stream))
            path = self.root/'clip.pdf'
            doc.save(path)
            for item, in (load_pages(path), read_stack_pdf(path,False,lambda msg: None)):
                self.assertEqual(image_mime(item), 'image/jpeg')
                decoded = decode(item)
                expected = page_raster(page)
                self.assertEqual(decoded.shape[:2], (expected.height, expected.width))
                # Clipped-away right side stays blank; hidden pixels never leak.
                self.assertTrue(np.all(decoded[:, expected.width*85//144:] >= 240))

    def test_ordinary_pdf_reuses_exact_jpeg_and_reencodes_on_mismatch(self):
        from core.hanvon_stack import pdf_page_bytes
        with fitz.open() as doc:
            page = add_page(doc, self.jpeg)
            pix = page_raster(page)
            self.assertEqual(pdf_page_bytes(page,raster=pix), self.jpeg)
            # Simulate a decoder differing on a single channel of the last pixel.
            r,g,b = pix.pixel(599,799)
            pix.set_pixel(599,799,(r^1,g,b))
            data = pdf_page_bytes(page,raster=pix)
            self.assertTrue(data.startswith(b'\xff\xd8'))
            self.assertNotEqual(data, self.jpeg)

    def test_no_passthrough_of_orientation_comment_trailer_or_resized_image(self):
        exif = Image.Exif()
        exif[274] = 6
        path = self.root/'input.jpg'
        for data, size in ((encoded(self.pixels,exif=exif), (600,800)),
                           (self.jpeg+b'trailer', (800,600)),
                           (encoded(self.pixels,comment=b'comment'), (800,600)),
                           (encoded(np.zeros((500,4000,3),np.uint8)), (450,3600))):
            with self.subTest(size=size):
                path.write_bytes(data)
                item, = load_pages(path)
                self.assertEqual(image_mime(item),'image/png')
                self.assertEqual(decode(item).shape[:2],size)

    def test_critical_pencil_strokes_and_blank_control(self):
        # Same 14 x 8 synthetic cases as the offline #34 comparison.
        h, w = 1540, 2303
        blank = np.full((h,w,3),255,np.uint8)
        student = blank.copy()
        qs = []
        for i in range(14):
            for j in range(8):
                x,y = 60+j*270,104+i*103
                for arr in (blank,student):
                    cv2.line(arr,(x-4,y+2),(x+175,y+2),(10,)*3,2)
                cv2.putText(student,'A',(x+42+j,y-13),cv2.FONT_HERSHEY_SIMPLEX,
                            1.3,(206+i,)*3,1+j%2,cv2.LINE_AA)
                qs.append(dict(id=f'{i}-{j}',page=1,write_box=[x/w,(y-68)/h,(x+178)/w,y/h]))

        def states(t, u):
            evidence = analyze_ink(t,u,qs)
            return [evidence[q['id']]['ink_state'] for q in qs]

        loaded = []
        for i, pixels in enumerate((blank,student)):
            path = self.root/f'{i}.png'
            path.write_bytes(encoded(pixels,'PNG'))
            row, = load_pages(path)
            self.assertEqual(image_mime(row),'image/png')
            np.testing.assert_array_equal(decode(row), pixels)
            loaded.append(decode(row))
        original = states(blank,student)
        self.assertIn('ink', original)
        self.assertIn('no_ink', original)
        self.assertEqual(states(*loaded),original)
        self.assertEqual(states(blank,loaded[1]),original)
        self.assertEqual(states(loaded[0],loaded[0]),['no_ink']*112)
