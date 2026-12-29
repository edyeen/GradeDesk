"""匿名合成印刷卡。教师和学生使用不同偏移，所有网络调用一律拦截。"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from core.demo_answers import demo_route, read_demo
from core.geometry import encode
from core.layout_approval import approve
from core.marks import review_symbol
from core.omr import rect
from core.omr_pair import compare
from core.project_stats import project_statistics
from core.project_store import load_project, write_project
from server import workflow_ops as wf
from server.session import WorkspaceSession
from test_card_corner_registration import card, W, H
from test_desktop_demo_card import InlineTasks


def page(image, dx=0, dy=0, **attrs):
    scan = cv2.warpAffine(image, np.float32([[1,0,dx],[0,1,dy]]), (W,H), borderValue=(255,255,255))
    return dict(encode(scan), pdf_mm=[195,270], **attrs)


def row(i=0, side=1):
    y = 350 + 60*i
    cells = [[x/W,(y-18)/H,(x+32)/W,(y+5)/H] for x in (155,207,259,311)]
    return dict(id=f'P{side}Q{i+1}', label=str(i+1), page=side, type='涂卡单选', answer='',
                confirmed=False, layout_source='card_print', layout_confirmed=True, option_letters='ABCD',
                omr_boxes=cells, bbox=rect(cells), write_box=rect(cells), number_bbox=[109/W,(y-18)/H,139/W,(y+4)/H])


class PairTests(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(TemporaryDirectory())
        self.s = WorkspaceSession(self.tmp)
        self.p = self.s.project
        self.tasks = InlineTasks()
        self.p.update(card_mode=True, settings={'paper':[195,270]}, layout_engine_version=86,
                      questions=[row(i) for i in range(4)], blank=[page(card())],
                      context=[page(card(filled=True), 8, -6, answer_key=True, teacher_demo=True)])
        for name in ('core.engine._call_model_network', 'core.engine.call_model'):
            guard = self.enterContext(patch(name, side_effect=AssertionError('仅允许离线模拟')))
            self.addCleanup(guard.assert_not_called)

    def test_无密钥教师学生独立配准重开统计与批注(self):
        with patch.object(wf, '_answer_config', side_effect=AssertionError):
            self.assertEqual(wf.get_setup_state(self.s)['demo_omr'], 'local')
            self.assertEqual(wf.start_analyze_task(self.s, self.tasks)['matched_count'], 4)
        qs = self.p['questions']
        self.assertEqual([q['answer'] for q in qs], list('ABCD'))
        self.assertFalse(any(q['confirmed'] for q in qs))
        for q in qs:
            q.update(confirmed=True)
        approve(self.p)
        student = card(filled=True)
        student[385:423] = card()[385:423]
        student[445:483] = card()[445:483]
        student[453:474,156:186] = 5
        self.p.update(batches=[dict(id='b',name='合成批次',duplex=False)],
                      submissions=[dict(id='s',name='001',batch_id='b',mapping=[1],pages=[page(student,-7,5)])])
        with patch.object(wf, '_build_grade_connections', side_effect=AssertionError):
            self.assertTrue(wf.get_batches_state(self.s)['local_omr'])
            wf.start_grade_task(self.s, self.tasks, 'b', mode='precise')
        path = Path(self.tmp)/'card.gradedesk.json'
        write_project(path, self.p)
        restored = load_project(path)
        self.assertFalse(restored['records'])
        run = restored['runs'][-1]
        rows = run['results']
        self.assertEqual([r['transcription'] for r in rows], ['A','','A','D'])
        self.assertTrue(all(r['omr_source']=='blank_diff' and not r['position_pending'] for r in rows))
        self.assertTrue(rows[1]['omr_blank_verified'])
        symbol = review_symbol(rows[1], qs[1], run, [195,270])
        self.assertTrue(symbol['circle'])
        self.assertLess(symbol['box'][2], qs[1]['write_box'][0])
        stats = project_statistics(restored)
        self.assertEqual((stats['complete'],stats['pending'],stats['average']), (1,0,2))
        self.assertEqual(stats['items'][1]['choice_counts']['未答'], 1)

    def test_手工分组重号使用不同题框读取教师卡且不依赖模型(self):
        for i,q in enumerate(self.p['questions']):
            q.update(group='一' if i < 2 else '二',label=str(i%2+1))
        self.assertEqual(wf.start_analyze_task(self.s,self.tasks)['matched_count'],4)
        self.assertEqual([(q['group'],q['label'],q['answer']) for q in self.p['questions']],
                         [('一','1','A'),('一','2','B'),('二','1','C'),('二','2','D')])

    def test_无密钥边扫边批首张提前判完且空选题不要求选位置(self):
        from core.hanvon_webscan import PROFILE
        from server import scan_grade as live
        from test_scan_grade import Tasks

        self.assertEqual(wf.start_analyze_task(self.s,self.tasks)['matched_count'], 4)
        for q in self.p['questions']:
            q['confirmed'] = True
        approve(self.p)
        first = Event()
        staged = []
        commit = live.ScanBatch.save_run

        def save(batch, run):
            out = commit(batch, run)
            staged.append(run)
            first.set()
            return out

        def feeder(settings, paper, progress, duplex, cancel, **kwargs):
            self.assertFalse(duplex)
            pages = [page(card(filled=marked), -4, 3, scan_policy='normal', scan_mm=[195,270])
                     for marked in (False, True)]
            settings['_notify_pages'](pages[:1])
            self.assertTrue(first.wait(10), '等待第二张期间没有批完首张')
            self.assertFalse(self.p['runs'])
            self.assertTrue(all(r['omr_blank_verified'] and not r['position_pending']
                                for r in staged[0]['results']))
            settings['_notify_pages'](pages)
            return pages

        self.enterContext(patch.object(live.sys,'platform','win32'))
        self.enterContext(patch.dict(self.s.local_preferences.devices,scanner_profile=PROFILE))
        self.enterContext(patch.object(live.ScanBatch,'save_run', save))
        self.enterContext(patch('core.scan_capture.capture_scan',side_effect=feeder))
        self.enterContext(patch.object(wf,'_build_grade_connections',side_effect=AssertionError('无需模型')))
        result = live.start(self.s,Tasks(),name='模拟单面涂卡',mode='fast',confirmed=True)
        self.assertEqual((result['completed'],result['remaining']), (2,0))
        self.assertEqual([r['transcription'] for r in self.p['runs'][1]['results']],list('ABCD'))
        self.assertFalse(self.p['records'])

    def test_混合卷只补空题且仅手写题交给模型(self):
        qs = self.p['questions']
        qs[0].update(answer='C',confirmed=True)
        qs[1].update(answer='D',rubric='教师手调')
        keep = deepcopy(qs[:2])
        qs.append(dict(id='hand', label='5', page=1, type='填空题', write_box=[.2,.8,.6,.85]))
        with patch.object(wf,'_answer_config',return_value={'model':'模拟'}), patch.object(wf,'validate_connection'), \
                patch('core.engine.call_model', return_value=('{"answers":{"P1Q3":"A","hand":"模拟"}}',{})) as model:
            self.assertEqual(wf.get_setup_state(self.s)['demo_omr'], 'mixed')
            wf.start_analyze_task(self.s,self.tasks)
        self.assertEqual(model.call_count,1)
        self.assertNotIn('P1Q',model.call_args.args[1])
        self.assertEqual(self.p['questions'][:2], keep)
        self.assertEqual([q['answer'] for q in self.p['questions'][2:]], ['C','D','模拟'])

    def test_首次读混合示范卡同时遮住模板和卡面卷头但保留本机墨迹(self):
        from core.geometry import decode
        demo = self.p['context'][0]
        image = decode(demo)
        image[int(.16*H):int(.19*H),int(.15*W):int(.85*W)] = 0
        demo.update(encode(image), header_box=[.15,.16,.38,.19])
        self.p['blank'][0]['header_box'] = [.58,.16,.85,.19]
        before = deepcopy(demo)
        self.p['questions'].append(dict(id='hand',label='5',page=1,type='填空题',answer=''))
        with patch.object(wf,'_answer_config',return_value={'model':'模拟'}), patch.object(wf,'validate_connection'), \
                patch('core.engine.call_model',return_value=('{"answers":{"hand":"样例"}}',{})) as model:
            wf.start_analyze_task(self.s,self.tasks)
        self.assertEqual(model.call_count,1)
        sent = decode(model.call_args.args[2][0])
        self.assertEqual([int(sent[int(.17*H),int(x*W),0]) for x in (.22,.5,.67)],[255,0,255])
        self.assertEqual(demo['header_box'], before['header_box'])
        np.testing.assert_array_equal(decode(demo),decode(before))
        self.assertEqual([q['answer'] for q in self.p['questions']], ['A','B','C','D','样例'])

    def test_混合卷缺密钥仍能本机读涂卡(self):
        self.p['questions'].append(dict(id='hand',label='5',page=1,type='填空题',answer=''))
        with patch.object(wf, '_answer_config', side_effect=ValueError('缺密钥')):
            wf.start_analyze_task(self.s,self.tasks)
        self.assertEqual([q['answer'] for q in self.p['questions']], ['A','B','C','D',''])

    def test_双面独立缺页错版不可回填(self):
        rows = [row(),row(1,2)]
        demos = self.p['context']
        blank = [dict(self.p['blank'][0], blank_card_template=True)]
        def read(pages):
            return read_demo({}, rows, pages, None, lambda *_:None, Event(), templates=blank*2)
        with self.assertRaisesRegex(ValueError,'页码'):
            read(demos)
        with self.assertRaises(ValueError):
            read(demos+[page(card(other=True))])
        obj = read(demos+[page(card(filled=True),-3,7)])
        self.assertEqual([q['answer'] for q in obj['questions']], ['A','B'])
        self.assertFalse(any(q['answer'] for q in rows))

    def test_学生模板教师卷不能当作空白卡(self):
        for attr in ('teacher_demo','student_card_template','student_consensus','answer_mode','teacher_layout'):
            project = dict(self.p, blank=[dict(self.p['blank'][0], **{attr:True})])
            self.assertFalse(demo_route(project))

    def test_同位错号多涂空白阴影及擦除(self):
        base = card()[:,:,0].copy()
        marked = card(filled=True)[:,:,0].copy()
        wrong = marked.copy()
        wrong[330:360,100:145] = base[390:420,100:145]
        faded = base.copy()
        faded[335:351,160:180] = np.minimum(faded[335:351,160:180], 219)
        pencil = base.copy()
        cv2.line(pencil,(160,335),(160,348),231,1)
        multi = marked.copy()
        multi[333:354,208:238] = 0
        shade = base.copy()
        shade[300:400] //= 3
        shadow = base.copy()
        shadow[333:354,156:186] = np.minimum(shadow[333:354,156:186], 128)
        residual = marked.copy()
        cv2.line(residual,(218,335),(218,348),205,2)
        for scan in (wrong,faded,pencil,multi,shade,shadow,residual,np.full_like(base,255)):
            reading = compare(row(),scan,base)
            self.assertFalse(reading.empty or reading.text, reading)
        self.assertFalse(compare(row(),shade,base,multi=True).text)
        self.assertEqual(compare(row(),multi,base,multi=True).text,'AB')
        self.assertTrue(compare(row(),base,base).empty)

    def test_旧记录缺少本机标记也不自动交给模型复判(self):
        from core.auto_review import review_plan
        from core.dual_review import pending_ties
        q = dict(row(),confirmed=True,answer='A')
        r = dict(id=q['id'],uncertain=True,verdict='needs_review')
        run = dict(results=[r], dual_review={'items':{q['id']:{'state':'uncertain'}}})
        self.assertFalse(review_plan([r],[q],scope='all',independent=True))
        self.assertFalse(pending_ties(run,[q],dict(model='模型')))

    def test_小号粗体字母与印刷线保留(self):
        base = card()[:,:,0].copy()
        base = cv2.erode(base,None)
        small = cv2.resize(base,(W//2,H//2),interpolation=cv2.INTER_AREA)
        self.assertTrue(compare(row(),small,small).empty)

    def test_纹理浅铅笔须大面积覆盖单格且不能兼有第二涂(self):
        base = card()[:,:,0].copy()
        rng = np.random.default_rng(31)
        def tone(scan, x, values):
            region = scan[334:353,x:x+29]
            np.minimum(region, values, out=region)
        pencil = np.clip(rng.normal(160,24,(19,29)),65,239).astype('uint8')
        marked = base.copy()
        tone(marked,260,pencil)
        self.assertEqual(compare(row(),marked,base).text,'C')
        for values in (np.clip(rng.normal(220,6,(19,29)),160,254).astype('uint8'),
                       np.tile(np.linspace(117,186,29,dtype='uint8'),(19,1)),
                       np.where(np.arange(29)<10,pencil,255).astype('uint8')):
            weak = base.copy()
            tone(weak,260,values)
            reading = compare(row(),weak,base)
            self.assertFalse(reading.empty or reading.text,reading)
        tone(marked,156,0)
        self.assertFalse(compare(row(),marked,base).text)

    def test_强选项和浅灰残迹须有明确反差残迹单独出现不判空(self):
        base = card()[:,:,0].copy()
        rng = np.random.default_rng(803)
        def stain(scan, x):
            region = scan[333:354,x:x+30]
            marks = np.clip(rng.normal(208,20,region.shape),158,255).astype('uint8')
            np.minimum(region,marks,out=region)
        trace = base.copy()
        stain(trace,260)
        uncertain = compare(row(),trace,base)
        self.assertFalse(uncertain.text or uncertain.empty)
        trace[333:354,156:186] = 8
        marked = compare(row(),trace,base)
        self.assertEqual(marked.text,'A')
        self.assertIn('残迹',marked.reason)
        self.assertFalse(compare(row(),trace,base,multi=True).text)
        stain(trace,208)
        self.assertFalse(compare(row(),trace,base).text)

    def test_边缘小点不改变明确单选第二处深涂或明显划线不能放行(self):
        base = card()[:,:,0].copy()
        marked = card(filled=True)[:,:,0].copy()
        marked[337:342,211:217] = 36
        self.assertEqual(compare(row(),marked,base).text,'A')
        for variant in ('涂满','横划','弱涂','竖划','粗线'):
            scan = marked.copy()
            if variant=='涂满':
                scan[333:354,208:238] = 12
            elif variant=='横划':
                cv2.line(scan,(211,345),(234,345),38,2)
            elif variant=='弱涂':
                area = scan[333:354,208:238]
                np.minimum(area,193,out=area)
            elif variant=='竖划':
                cv2.line(scan,(228,335),(228,352),105,2)
            else:
                cv2.line(scan,(210,351),(234,337),12,4)
            with self.subTest(variant=variant):
                self.assertFalse(compare(row(),scan,base).text)


if __name__ == '__main__':
    unittest.main()
