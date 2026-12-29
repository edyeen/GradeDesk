"""汉王本机模拟。只造像素和 WebScan 事件，不启动服务或扫描设备。"""
import io
import json
import os
from pathlib import Path
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import cv2
import numpy as np
from PIL import Image

from core.blank_card_layout import detect_blank
from core.card_layout import check_key, detect_card_questions, require_card_numbers
from core.geometry import decode, encode
from core.hanvon_paper import fit_hanvon_page
from core.hanvon_webscan import TWAIN_DEVICE, _page, _read_scan, webscanner_executable
from core.omr import read
from core.scan_quality import enhance, enhanced_scan


def card(seed, noise, filled=False):
    gray = np.full((1200,900),228,np.uint8)
    for y in (510,650,790,930):
        for i,x in enumerate((240,290,340,390)):
            cv2.rectangle(gray,(x,y),(x+32,y+20),37,1)
            if filled and i==2:
                gray[y+3:y+18,x+3:x+30] = 112
    gray = np.clip(gray+np.random.default_rng(seed).normal(0,noise,gray.shape),0,255).astype('uint8')
    rgb = np.repeat(gray[:,:,None],3,axis=2)
    rgb[252:261,70:300] = [210,36,20]
    rgb[300:305,70:300] = 182
    return encode(rgb)


def feeder(paper,dpi,*,slope=.003,tail=False,width_error=0,one_edge=False):
    w,h = (round(mm*dpi/25.4) for mm in (210,297))
    tw,th = (round(mm*dpi/25.4) for mm in paper)
    tw += width_error
    gray = np.full((h,w),255,np.uint8)
    pad = round(dpi*2/25.4)
    for y in range(pad,th-pad):
        x = (w-tw)//2 + round((y-th//2)*slope)
        gray[y,pad:x] = 62
        if not one_edge:
            gray[y,x+tw:-pad] = 62
        gray[y,x:x+tw] = 223
        gray[y,x+120:x+126] = 24
        gray[y,pad+15] = 244
    if tail:
        gray[-100:-98,200:235] = 50
    stream = io.BytesIO()
    Image.fromarray(gray).convert('RGB').save(stream,format='PNG',dpi=(dpi,dpi))
    return _page(stream.getvalue(),paper,1)


class DocumentTests(unittest.TestCase):
    def test_spatial_color_noise_preserves_thin_box_corners(self):
        images = []
        for i in (1,2,3):
            raw = decode(card(1,0,filled=i==2))
            rng = np.random.default_rng(i)
            field = rng.normal(0,1,raw.shape[:2]).astype('float32')
            field = cv2.GaussianBlur(field,(3,3),.8)
            noise = rng.normal(0,17,raw.shape)+(35*field/field.std())[:,:,None]
            page = encode(np.clip(raw+noise,0,255).astype('uint8'))
            image = decode(enhance(page))
            self.assertLess((cv2.cvtColor(image[:180],cv2.COLOR_RGB2GRAY)<240).mean(),.005)
            self.assertGreater(float(image[256,100,0])-float(image[256,100,1]),100)
            images.append(image)
        blank,teacher,control = images
        groups = [q['omr_boxes'] for q in detect_card_questions([blank],use_ocr=False)
                  if q.get('omr_boxes')]
        self.assertEqual([len(g) for g in groups],[4]*4)
        for cells in groups:
            self.assertEqual(read(teacher,cells,baseline=blank)[0],'C')
            self.assertEqual(read(control,cells,baseline=blank)[0],'')

    def test_missing_repeated_printed_number_cannot_switch_to_global_sequence(self):
        page = encode(np.full((800,600,3),255,np.uint8))
        rows,words = [],[]
        for i,group in enumerate(('一、填空','二、选择')):
            y = .25+.35*i
            words.append(dict(text=group,score=.99,box=[.1,y,.3,y+.02]))
            for j in range(3):
                x = .18+.25*j
                box = [x,y+.08,x+.15,y+.11]
                word = [x-.025,y+.085,x-.01,y+.1]
                q = dict(page=1,type='涂卡单选' if i else '填空题',write_box=box,label=str(len(rows)+1))
                if i:
                    q.update(omr_boxes=[box],option_letters=['A','B'])
                if i and j==2:
                    q['number_bbox'] = rows[-1]['number_bbox']
                else:
                    words.append(dict(text=str(j+1),score=.99,box=word))
                    q['number_bbox'] = word
                rows.append(q)
        page['local_ocr'] = dict(rows=words)
        with patch('core.card_layout.detect_card_questions',return_value=rows), \
                patch('core.auto_layout.recognize_number_crops',return_value=[]):
            parsed = detect_blank([page])
        self.assertEqual([(q['group'],q['label']) for q in parsed[:-1]],
                         [('一','1'),('一','2'),('一','3'),('二','1'),('二','2')])
        self.assertTrue(parsed[-1]['card_number_pending'])
        self.assertNotIn('number_bbox',parsed[-1])
        with self.assertRaisesRegex(ValueError,'核对题号'):
            require_card_numbers(parsed)

    def test_cached_digit_reader_uses_existing_files_only(self):
        from core import auto_layout
        with patch.object(auto_layout,'_OCR',None), patch('core.ocr_setup.create_rapidocr') as create, \
                patch('core.ocr_setup.find_local_models',return_value={}) as files:
            self.assertFalse(auto_layout.prepare_cached_number_reader())
            create.assert_not_called()
            files.return_value = {kind+'.model_path':'mock' for kind in ('Det','Cls','Rec')}
            self.assertTrue(auto_layout.prepare_cached_number_reader())
            self.assertFalse(auto_layout.prepare_cached_number_reader())
            create.assert_called_once()

    def test_teacher_missing_edge_needs_printed_match_and_unique_full_row(self):
        cells = [[x/1000,.4,(x+40)/1000,.43] for x in (200,250,300)]
        for index in (0,2):
            gray = np.full((1000,1000),255,np.uint8)
            x = 200+50*index
            gray[400:430,x:x+40] = 20
            partial = cells[1:] if not index else cells[:-1]
            for hits,ids,expected in ((1,{'q'},'ABC'[index]),(2,{'q'},''),(0,{'q'},''),(1,set(),'')):
                q = dict(id='q',label='1',card_number_source='printed',omr_boxes=cells,answer='')
                with patch('core.card_layout.rails',return_value=([partial],[])), \
                        patch('core.student_card_layout._layout',return_value=[dict(omr_boxes=cells)]*hits):
                    check_key(gray,[q],external=True,matched_ids=ids)
                self.assertEqual(q['answer'],expected)

    def test_thin_cells_and_blank_teacher_difference(self):
        for noise in (14,26):
            blank, teacher, student = (decode(enhance(card(n,noise,n==2))) for n in (1,2,3))
            self.assertLess(blank[50:190].std(),4)
            self.assertGreater(float(blank[256,100,0])-float(blank[256,100,1]),120)
            self.assertLess(float(blank[302,100:250].mean()),225)
            groups = [q['omr_boxes'] for q in detect_card_questions([blank],use_ocr=False)
                      if q.get('omr_boxes')]
            self.assertEqual([len(g) for g in groups],[4]*4)
            for g in groups:
                self.assertEqual(read(teacher,g,baseline=blank)[0],'C')
                self.assertEqual(read(student,g,baseline=blank)[0],'')

    def test_reported_resolution_gray_rails_and_small_angle(self):
        for paper,dpi in (([195,270],300),([176,250],200),([188,266],300)):
            raw = feeder(paper,dpi)
            self.assertEqual(raw['scan_dpi'],dpi)
            self.assertNotEqual(raw['scan_policy'],'normal')
            result, = enhanced_scan(lambda *a,**kw:[raw],None,paper,False,lambda _:None,None,None)
            self.assertEqual(result['raw_scan'],raw)
            self.assertEqual(result['scan_px'],[round(mm*dpi/25.4) for mm in paper])
            self.assertEqual(result['scan_policy'],'normal')
            self.assertAlmostEqual(result['hanvon_rotation'],-.172,delta=.012)
            for line in decode(result)[[95,-95]]:
                self.assertLess(line[122,0],80)
                self.assertGreater(line[115,0],200)

    def test_gray_rails_do_not_override_bad_geometry(self):
        paper = [195,270]
        for kwargs in (dict(one_edge=True),dict(width_error=-45),dict(tail=True),dict(slope=.03)):
            raw = feeder(paper,300,**kwargs)
            result = fit_hanvon_page(raw,paper)
            self.assertNotIn('hanvon_crop_px',result)
            self.assertEqual(result['scan_policy'],'verify')
            self.assertTrue(result['image']==raw['image'])

    def test_dpi_of_one_axis_or_screen_is_not_evidence(self):
        for dpi,size in (((200,200),(1654,2250)),((200,300),(1654,2339)),((96,96),(794,1123))):
            stream = io.BytesIO()
            Image.new('RGB',size,'white').save(stream,format='PNG',dpi=dpi)
            raw = _page(stream.getvalue(),[195,270],1)
            self.assertEqual(raw['scan_dpi'],300)
            self.assertEqual(raw['scan_policy'],'rescan')

    @unittest.skipUnless(os.name=='nt','Windows 安装目录')
    def test_local_install_only_without_starting_service(self):
        with TemporaryDirectory() as directory, patch('winreg.OpenKey'), patch('winreg.QueryValueEx') as entry:
            folder = Path(directory)/'WebScanner'
            folder.mkdir()
            exe = folder/'WebScanner.exe'
            exe.touch()
            entry.return_value = (str(folder),1)
            self.assertEqual(webscanner_executable(),exe)
            for other in ('WebScanner',r'\\untrusted\share\WebScanner'):
                entry.return_value = (other,1)
                with patch.dict(os.environ,ProgramFiles=directory):
                    self.assertEqual(webscanner_executable(),Path(directory)/'Hanvon'/'WebScanner'/'WebScanner.exe')

    def test_device_list_selects_only_unique_matching_driver(self):
        with TemporaryDirectory() as folder:
            for devices in ('Other',TWAIN_DEVICE+'&&'+TWAIN_DEVICE):
                ws = Mock()
                ws.recv.return_value = '@HWDevice@'+devices
                with self.assertRaisesRegex(ValueError,'驱动'):
                    _read_scan(ws,folder,[210,297],False,Mock())
                self.assertEqual(ws.send.call_count,1)
            ws = Mock()
            stream = io.BytesIO()
            Image.new('RGB',(100,150)).save(stream,format='PNG')
            ws.recv.side_effect = ['@HWDevice@Other&&'+TWAIN_DEVICE.lower(),stream.getvalue(),'@HWStateInfo@-1']
            _read_scan(ws,folder,[210,297],False,Mock(),driver_ui=True)
            params = json.loads(ws.send.call_args.args[0])
            self.assertEqual(params['device'],TWAIN_DEVICE.lower())
            self.assertEqual([params[k] for k in ('showui','scannerdefaultsettings','duplex','pixeltype','rotation')],
                             [0,0,0,2,0])
