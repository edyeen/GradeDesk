import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import fitz

from core.local_preferences import LocalPreferences
from core.print_calibration import saved_calibration
from core.paper_setup import profile
from server.review_print_ops import device_sheet


class DeviceSheet(unittest.TestCase):
    def test_print_measure_reload(self):
        with tempfile.TemporaryDirectory() as folder, patch('core.paper_setup.default_print_dir',return_value=Path(folder)):
            prefs=LocalPreferences(Path(folder)/'prefs.json')
            session=SimpleNamespace(_lock=threading.RLock(),local_preferences=prefs)
            args=('195x270','Printer')
            path=str(Path(folder)/'test.pdf')
            result=device_sheet(session,'export',*args,path)
            self.assertEqual(result['length'],100)
            with fitz.open(path) as pdf:
                self.assertEqual(pdf[0].get_text().count('100 mm'),2)
                photo=str(Path(folder)/'scan.png')
                pdf[0].get_pixmap(dpi=150).save(photo)
            with self.assertRaises(ValueError):
                device_sheet(session,'import',*args,path,True)
            with self.assertRaises(ValueError):
                device_sheet(session,'import',*args,photo,False)
            values=device_sheet(session,'import',*args,photo,True)['shifts']
            dev={'printer_name':'Printer'}
            for side in (1,2):
                self.assertEqual(saved_calibration(dev,side,[195,270]),values)
            self.assertFalse(device_sheet(session,'status','210x297','Printer')['calibrated'])
            self.assertFalse(device_sheet(session,'status','195x270','Other')['calibrated'])
            self.assertTrue(device_sheet(session,'status','195.0x270.00','Printer')['calibrated'])
            with patch('server.workflow_ops.capture',return_value=[]) as scan:
                with self.assertRaises(ValueError):
                    device_sheet(session,'scan',*args,measured=True)
                import sys
                if sys.platform == 'darwin':
                    scan.assert_called_once_with(session,[195,270],False,scan_mode='flatbed')
                else:
                    scan.assert_called_once_with(session,[195,270],False)
            self.assertEqual(profile(dev,0,[195,270]),values)
            with patch('server.review_print_ops.print_pdf') as send:
                device_sheet(session,'print',*args)
                self.assertEqual(send.call_args.kwargs['mode'],'simplex')

    def test_exif_phone_photo_manual_and_clear(self):
        import cv2
        import numpy as np
        from PIL import Image
        with tempfile.TemporaryDirectory() as folder, patch('core.paper_setup.default_print_dir',return_value=Path(folder)):
            prefs=LocalPreferences(Path(folder)/'prefs.json')
            session=SimpleNamespace(_lock=threading.RLock(),local_preferences=prefs)
            args=('210x297','EPSON_L3250_Series')
            pdf_path=str(Path(folder)/'sheet.pdf')
            device_sheet(session,'export',*args,pdf_path)
            with fitz.open(pdf_path) as pdf:
                pix=pdf[0].get_pixmap(dpi=150)
                sheet=np.frombuffer(pix.samples,np.uint8).reshape(pix.height,pix.width,3).copy()
            # Build a portrait 3:4 desk photo, then store rotated raw pixels with EXIF Orientation=6.
            W,H=1200,1600
            bg=np.full((H,W,3),(150,120,90),dtype=np.uint8)
            sh,sw=sheet.shape[:2]
            src=np.float32([[0,0],[sw-1,0],[sw-1,sh-1],[0,sh-1]])
            dst=np.float32([[0.15*W,0.10*H],[0.85*W,0.12*H],[0.88*W,0.89*H],[0.12*W,0.87*H]])
            M=cv2.getPerspectiveTransform(src,dst)
            warped=cv2.warpPerspective(sheet,M,(W,H))
            mask=cv2.warpPerspective(np.full((sh,sw),255,np.uint8),M,(W,H),flags=cv2.INTER_NEAREST)
            bg[mask>0]=warped[mask>0]
            raw_landscape=np.rot90(bg,1)  # Needs 90° CW (EXIF Orientation=6) to display upright.
            exif_jpg=str(Path(folder)/'iphone_photo.jpg')
            im=Image.fromarray(raw_landscape)
            exif=im.getexif()
            exif[274]=6
            im.save(exif_jpg,format='JPEG',quality=85,exif=exif)

            res=device_sheet(session,'import',*args,exif_jpg,True)
            self.assertTrue(res['calibrated'])
            self.assertEqual(res['source'],'photo')
            self.assertTrue(np.allclose(res['shifts'][:4],0,atol=0.6),res['shifts'])

            st=device_sheet(session,'status',*args)
            self.assertTrue(st['calibrated'])
            self.assertEqual(st['shifts'],res['shifts'])

            manual_res=device_sheet(session,'manual',*args,shifts=[1.5,-1.0,1.0,-0.5])
            self.assertTrue(manual_res['calibrated'])
            self.assertEqual(manual_res['source'],'manual')
            self.assertEqual(manual_res['shifts'],[1.5,-1.0,1.0,-0.5])
            with self.assertRaises(ValueError):
                device_sheet(session,'manual',*args,shifts=[30,0,0,0])

            cleared=device_sheet(session,'clear',*args)
            self.assertFalse(cleared['calibrated'])
            self.assertIsNone(cleared['shifts'])
            self.assertFalse(device_sheet(session,'status',*args)['calibrated'])
