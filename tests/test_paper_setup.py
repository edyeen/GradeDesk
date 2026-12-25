import unittest,tempfile
from unittest.mock import patch
from pathlib import Path
import fitz,numpy as np,cv2
from core.paper_setup import make_sheet,measure,measure_with_info,select_sheets,combine,profile
from core.print_calibration import command_point

class TestPaper(unittest.TestCase):
 def test_roundtrip(self):
  with tempfile.TemporaryDirectory() as folder,patch('core.paper_setup.default_print_dir',return_value=Path(folder)):
   size=[195,270]
   with fitz.open(make_sheet(size)) as doc:
    pix=doc[0].get_pixmap(dpi=254)
    arr=np.frombuffer(pix.samples,np.uint8).reshape(pix.height,pix.width,3)
    moved=cv2.warpAffine(arr,np.float32([[1,0,0],[0,1.005,8.25]]),(pix.width,pix.height),borderValue=(255,255,255))
    vals=measure(moved,size)
    self.assertTrue(np.allclose(vals,[0,1,0,2],atol=.18),vals)
    for y in (35,135,235):
     sent=command_point(80,y,size,vals)[1]
     self.assertAlmostEqual(sent*1.005+.825,y,delta=.18)
    with self.assertRaises(ValueError):measure(moved[::-1,::-1],size)
    profile({},1,size,vals)
    self.assertEqual(profile({},1,size),vals)
    self.assertIsNone(profile({},2,size))
    self.assertIsNone(profile({'printer_name':'other'},1,size))
 def test_custom_sizes(self):
  with tempfile.TemporaryDirectory() as folder,patch('core.paper_setup.default_print_dir',return_value=Path(folder)):
   for size in ([70,70],[270,195],[210,297],[92.35,78.25],[600,600]):
    with self.subTest(size=size),fitz.open(make_sheet(size)) as doc:
     pix=doc[0].get_pixmap(dpi=127)
     arr=np.frombuffer(pix.samples,np.uint8).reshape(pix.height,pix.width,3)
     vals=measure(arr,size)
     self.assertTrue(np.allclose(vals,0,atol=.3),vals)
     self.assertTrue(np.allclose(command_point(20,30,size,vals),[20,30],atol=.4))
 def test_ranges(self):
  p=[dict(sheet_no=n) for n in [5,4,3,1]]
  self.assertEqual(select_sheets(p,'1,3-4'),p[1:])
  self.assertEqual(select_sheets(p,'001'),p[-1:])
  for bad in ('1-3','0','7','5-4','1,'):
   with self.assertRaises(ValueError):select_sheets(p,bad)
 def test_duplex(self):
  with tempfile.TemporaryDirectory() as folder,patch('core.paper_setup.print_artifact') as render:
   folder=Path(folder)
   def create(rows,side,*args):
    path=folder/f'{side}.pdf'
    with fitz.open() as doc:
     for r in rows:doc.new_page(width=195*72/25.4,height=270*72/25.4).insert_text((20,20),str(r['submission'])+str(side))
     doc.save(path)
    return (path,rows,''),False
   render.side_effect=create
   p=[dict(submission=n,sheet_no=n) for n in [3,1]]
   (path,_,_),_=combine(p,p[::-1],[195,270],[None]*2,[None]*2,folder,'duplexlong')
   with fitz.open(path) as doc:self.assertEqual([pg.get_text().strip() for pg in doc],['31','32','11','12'])

 def test_width_gradient(self):
  with tempfile.TemporaryDirectory() as folder,patch('core.paper_setup.default_print_dir',return_value=Path(folder)):
   size=[195,270]
   with fitz.open(make_sheet(size)) as doc:
    pix=doc[0].get_pixmap(dpi=254)
    arr=np.frombuffer(pix.samples,np.uint8).reshape(pix.height,pix.width,3)
    moved=cv2.warpAffine(arr,np.float32([[1.0086,0,2],[0,1.006,10]]),(pix.width,pix.height),borderValue=(255,255,255))
    vals=measure(moved,size)
    self.assertEqual(len(vals),6)
    profile({},1,size,vals)
    for x in (22,97,173):
     for y in (35,235):
      a,b=command_point(x,y,size,profile({},1,size))
      self.assertAlmostEqual(a*1.0086+.2,x,delta=.18)
      self.assertAlmostEqual(b*1.006+1,y,delta=.18)

 def test_stale_scanner(self):
  from core.hanvon_webscan import _device
  from unittest.mock import Mock
  ws=Mock()
  ws.recv.return_value='@|@请等待汉王扫描仪完成上次扫描!'
  with self.assertRaisesRegex(ValueError,'上次扫描'):_device(ws)
  self.assertEqual(ws.send.call_count,1)

class SharedCalibration(unittest.TestCase):
 def test_shared_and_override(self):
  from core.print_calibration import saved_calibration
  with tempfile.TemporaryDirectory() as folder,patch('core.paper_setup.default_print_dir',return_value=Path(folder)):
   s=dict(printer_name='p',scanner_profile='s')
   paper=[195,270]
   a=[1,1,1,2,.008,.0002]
   profile(s,1,paper,a)
   self.assertEqual(saved_calibration(s,2,paper),a)
   for other in (dict(s,printer_name='p2'),dict(s,scanner_profile='other')):
    self.assertIsNone(saved_calibration(other,2,paper))
   self.assertIsNone(saved_calibration(s,2,[210,297]))
   b=[0,0,0,0]
   profile(s,2,paper,b)
   self.assertEqual(saved_calibration(s,2,paper),b)
   profile(s,2,paper,None)
   self.assertEqual(saved_calibration(s,2,paper),a)
   profile(s,1,paper,None)
   profile(s,2,paper,b)
   self.assertEqual(saved_calibration(s,1,paper),b)
   s['print_geometry']={'1':dict(paper=paper,printer='p',shifts=a[:4])}
   self.assertEqual(saved_calibration(s,1,paper),a[:4])
   self.assertEqual(saved_calibration(s,2,paper),b)

class PhonePhotoCalibration(unittest.TestCase):
 @staticmethod
 def _render_shifted(paper,shift_top,shift_bot,dpi=200):
  with tempfile.TemporaryDirectory() as folder,patch('core.paper_setup.default_print_dir',return_value=Path(folder)):
   with fitz.open(make_sheet(paper)) as doc:
    pix=doc[0].get_pixmap(dpi=dpi)
    arr=np.frombuffer(pix.samples,np.uint8).reshape(pix.height,pix.width,3).copy()
  w,h=paper
  px_mm=arr.shape[1]/w
  y0,y1=35.0,h-35.0
  sy=1.0+(shift_bot[1]-shift_top[1])/(y1-y0)
  ty=shift_top[1]-(sy-1.0)*y0
  kx=(shift_bot[0]-shift_top[0])/(y1-y0)
  tx=shift_top[0]-kx*y0
  M=np.float32([[1.0,kx,tx*px_mm],[0.0,sy,ty*px_mm]])
  return cv2.warpAffine(arr,M,(arr.shape[1],arr.shape[0]),borderValue=(255,255,255))

 @staticmethod
 def _phone_photo(sheet,canvas_wh=(1200,1600),desk_rgb=(160,128,94),
                  quad_norm=((0.14,0.10),(0.86,0.13),(0.89,0.89),(0.11,0.87)),
                  shadow=True,rot_k=0,finger=False):
  W,H=canvas_wh
  bg=np.full((H,W,3),desk_rgb,dtype=np.uint8)
  sh,sw=sheet.shape[:2]
  src=np.float32([[0,0],[sw-1,0],[sw-1,sh-1],[0,sh-1]])
  dst=np.float32([[x*W,y*H] for x,y in quad_norm])
  M=cv2.getPerspectiveTransform(src,dst)
  warped=cv2.warpPerspective(sheet,M,(W,H),flags=cv2.INTER_LINEAR,borderValue=(0,0,0))
  mask=cv2.warpPerspective(np.full((sh,sw),255,np.uint8),M,(W,H),flags=cv2.INTER_NEAREST,borderValue=0)
  warped=np.clip(warped.astype(np.float32)*0.80+46.0,0,255).astype(np.uint8)
  out=bg.copy()
  out[mask>0]=warped[mask>0]
  if finger:
   cv2.ellipse(out,(int(W*0.13),int(H*0.50)),(int(W*0.09),int(H*0.14)),0,0,360,(195,150,125),-1)
  if shadow:
   yy,xx=np.mgrid[0:H,0:W]
   sh_map=0.60+0.40/(1.0+np.exp(-(xx/W*1.3+yy/H*0.9-0.95)*5.5))
   out=np.clip(out.astype(np.float32)*sh_map[:,:,None],0,255).astype(np.uint8)
  if rot_k:
   out=np.rot90(out,rot_k).copy()
  return out

 def test_phone_photos_tilted_shadowed_rotated_and_occluded(self):
  paper=[210,297]
  sheet=self._render_shifted(paper,(1.5,-2.0),(1.0,-1.0))
  expected=[1.5,-2.0,1.0,-1.0]
  scenarios=[
   dict(desk_rgb=(165,132,98),shadow=True),
   dict(desk_rgb=(42,44,48),quad_norm=((0.22,0.20),(0.76,0.22),(0.78,0.78),(0.20,0.76)),rot_k=1),
   dict(desk_rgb=(150,120,90),quad_norm=((0.22,0.14),(0.78,0.14),(0.92,0.90),(0.08,0.90))),
   dict(desk_rgb=(140,110,85),finger=True),
   dict(desk_rgb=(120,95,70),rot_k=2),
  ]
  for idx,kw in enumerate(scenarios):
   with self.subTest(case=idx):
    vals,info=measure_with_info(self._phone_photo(sheet,**kw),paper)
    self.assertEqual(info['source'],'photo')
    self.assertTrue(np.allclose(vals[:4],expected,atol=0.55),vals)

 def test_phone_photo_large_shift_and_landscape_scan(self):
  paper=[210,297]
  sheet=self._render_shifted(paper,(12.0,-10.0),(11.5,-9.0))
  vals,info=measure_with_info(self._phone_photo(sheet,shadow=False),paper)
  self.assertEqual(info['source'],'photo')
  self.assertTrue(np.allclose(vals[:4],[12.0,-10.0,11.5,-9.0],atol=0.6),vals)
  vals_rot,info_rot=measure_with_info(cv2.rotate(sheet,cv2.ROTATE_90_CLOCKWISE),paper)
  self.assertEqual(info_rot['source'],'scan')
  self.assertIn(info_rot['rotated'],(90,270))
  self.assertTrue(np.allclose(vals_rot[:4],[12.0,-10.0,11.5,-9.0],atol=0.45),vals_rot)

 def test_phone_photo_missing_edge_explains_which_side(self):
  paper=[210,297]
  sheet=self._render_shifted(paper,(0.0,0.0),(0.0,0.0))
  cropped=self._phone_photo(sheet,quad_norm=((0.10,0.08),(0.90,0.08),(0.92,1.06),(0.08,1.06)),shadow=False)
  with self.assertRaisesRegex(ValueError,'下边'):
   measure_with_info(cropped,paper)

 def test_page_ratio_does_not_turn_desk_margins_into_printer_offsets(self):
  paper=[210,297]
  sheet=self._render_shifted(paper,(1.5,-2.0),(1.0,-1.0),dpi=127)
  for x,y,rot in ((.012,.012,0),(.012,.012,1),(0,.025,0)):
   with self.subTest(margins=(x,y),rotation=rot):
    photo=self._phone_photo(sheet,canvas_wh=(1050,1485),shadow=False,rot_k=rot,
                            quad_norm=((x,y),(1-x,y),(1-x,1-y),(x,1-y)))
    vals,info=measure_with_info(photo,paper)
    self.assertEqual(info['source'],'photo')
    self.assertTrue(np.allclose(vals[:4],[1.5,-2,1,-1],atol=.55),vals)
  vals,info=measure_with_info(sheet,paper)
  self.assertEqual(info['source'],'scan')
  self.assertTrue(np.allclose(vals[:4],[1.5,-2,1,-1],atol=.3),vals)

 def test_cropped_edge_must_not_be_used_as_a_paper_corner(self):
  paper=[210,297]
  sheet=self._render_shifted(paper,(1.5,-2.0),(1.0,-1.0),dpi=127)
  for bottom in (1.01,1.02,1.03):
   with self.subTest(bottom=bottom):
    photo=self._phone_photo(sheet,canvas_wh=(1050,1485),shadow=False,
                            quad_norm=((.075,.075),(.925,.075),(.925,bottom),(.075,bottom)))
    with self.assertRaisesRegex(ValueError,'下边'):
     measure_with_info(photo,paper)

 def test_phone_photo_tight_and_flush_edges_at_074_ratio(self):
  paper=[210,297]
  sheet=self._render_shifted(paper,(1.5,-2.0),(1.0,-1.0))
  W,H=1480,2000  # ratio 0.74
  p_w,p_h=round(210*6.58),round(297*6.58)
  sh,sw=sheet.shape[:2]
  src=np.float32([[0,0],[sw-1,0],[sw-1,sh-1],[0,sh-1]])
  for off in (10,0):
   bg=np.full((H,W,3),(150,120,90),dtype=np.uint8)
   dst=np.float32([[off,off],[off+p_w,off+2],[off+p_w+2,off+p_h],[off,off+p_h]])
   M=cv2.getPerspectiveTransform(src,dst)
   warped=cv2.warpPerspective(sheet,M,(W,H))
   mask=cv2.warpPerspective(np.full((sh,sw),255,np.uint8),M,(W,H),flags=cv2.INTER_NEAREST)
   bg[mask>0]=warped[mask>0]
   vals,info=measure_with_info(bg,paper)
   self.assertEqual(info['source'],'photo')
   self.assertTrue(np.allclose(vals[:4],[1.5,-2.0,1.0,-1.0],atol=0.5),vals)
  flush_crop=cv2.resize(sheet,(W,H),interpolation=cv2.INTER_AREA)
  vals_f,info_f=measure_with_info(flush_crop,paper)
  self.assertEqual(info_f['source'],'photo')
  self.assertTrue(np.allclose(vals_f[:4],[1.5,-2.0,1.0,-1.0],atol=0.6),vals_f)


class ReframePreviewBindingTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory()
  self.addCleanup(self.tmp.cleanup)
  from server.session import WorkspaceSession
  self.s=WorkspaceSession(data_dir=Path(self.tmp.name))
  frame={'marker':'calibrated','paper_mm':[195,270]}
  self.frame=frame
  for mock in (patch('server.review_print_ops._checkpoint'),
               patch('core.print_reframe.fit_print_sheet',return_value=frame),
               patch('core.print_reframe.sample_overlay',return_value={'image':'AAAA'})):
   mock.start();self.addCleanup(mock.stop)
  self._install_project()

 def _install_project(self):
  with self.s._lock:
   self.s.project['settings']['paper']=[195.0,270.0]
   self.s.project['blank']=[{'name':'模板','image':'TEMPLATE','pdf_mm':[195,270]}]
   self.s.project['batches']=[{'id':'b1','name':'一班'}]
   self.s.project['submissions']=[{'id':'id1','batch_id':'b1','mapping':[1],
                                   'pages':[{'name':'p','image':'PAGE'}]}]

 def call(self,action):
  from server.review_print_ops import paper_setup
  return paper_setup(self.s,action,1,None,'b1',numbers='1',sample_no='1')

 def test_preview_rejects_stale_paper_template_and_project(self):
  self.assertEqual(self.call('reframe_preview')['numbers'],[1])
  with self.s._lock:self.s.project['settings']['paper']=[210.0,297.0]
  with self.assertRaisesRegex(ValueError,'过期'):self.call('reframe_apply')
  with self.s._lock:self.s.project['settings']['paper']=[195.0,270.0]

  self.assertEqual(self.call('reframe_preview')['numbers'],[1])
  with self.s._lock:self.s.project['blank'][0]['image']='CHANGED'
  with self.assertRaisesRegex(ValueError,'过期'):self.call('reframe_apply')
  with self.s._lock:self.s.project['blank'][0]['image']='TEMPLATE'

  self.assertEqual(self.call('reframe_preview')['numbers'],[1])
  with self.s._lock:stale=self.s._reframe_frame
  self.s.new_assignment(discard_unsaved=True)
  self.assertIsNone(self.s._reframe_frame)
  self._install_project()
  with self.s._lock:self.s._reframe_frame=stale
  with self.assertRaisesRegex(ValueError,'过期'):self.call('reframe_apply')
  with self.s._lock:
   self.assertNotIn('id1',self.s.project.get('batch_print_frames',{}).get('b1',{}).get('1',{}))


class TaskMutexTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory()
  self.addCleanup(self.tmp.cleanup)
  from server.session import WorkspaceSession
  self.s=WorkspaceSession(data_dir=Path(self.tmp.name))

 def test_active_task_blocks_rescan_late_import_setup_scan_reframe_and_new_task(self):
  from server.session import ProjectConflictError
  from server.workflow_ops import (rescan_submission, late_preview, late_commit,
                                   import_pending_pages, import_setup_files, _submit_project_task)
  from server.review_print_ops import paper_setup
  class Tasks:
   def submit(self, kind, work, *, on_start=None, on_finish=None):
    if on_start:on_start('task-1')
    return {'kind':kind}
  self.s.register_project_task('grading')
  try:
   calls=[
    ('补扫',lambda:rescan_submission(self.s,'b1',0)),
    ('补交预览',lambda:late_preview(self.s,'b1')),
    ('补交确认',lambda:late_commit(self.s,'b1','preview')),
    ('待配对导入',lambda:import_pending_pages(self.s,side='fronts',paths=['x.pdf'])),
    ('试题扫描导入',lambda:import_setup_files(self.s,kind='blank',paths=[],scan=True)),
    ('套印校准',lambda:paper_setup(self.s,'reframe_info',1,None,'b1')),
    ('启动后台任务',lambda:_submit_project_task(self.s,Tasks(),'grade',lambda *_:None)),
   ]
   for label,fn in calls:
    with self.subTest(label=label),self.assertRaises(ProjectConflictError) as raised:
     fn()
    self.assertEqual(raised.exception.code,'task_busy')
  finally:
   self.s.unregister_project_task('grading')
  self.assertEqual(_submit_project_task(self.s,Tasks(),'grade',lambda *_:None),{'kind':'grade'})
  self.s.unregister_project_task('task-1')
  with self.assertRaisesRegex(ValueError,'请选择作业批次和纸面'):
   paper_setup(self.s,'reframe_info',1,None,'b1')

 def test_reframe_sample_holds_mutex_until_writeback(self):
  import threading
  from unittest.mock import patch
  from server.session import ProjectConflictError
  from server import review_print_ops as rpo
  import core.print_reframe as prf
  p=self.s.project
  p.update(revision=1,blank=[dict(name='b1',image='')],batches=[dict(id='b1',name='甲')],
           submissions=[dict(id='s1',batch_id='b1',mapping=[1])],
           questions=[dict(id='Q1',page=1,write_box=[.1,.1,.3,.3])])
  started,release=threading.Event(),threading.Event()
  def sample(*a,**kw):
   started.set();release.wait(3)
   return {'matrix':[[1,0,0],[0,1,0],[0,0,1]]},{'image':'x'},['s1'],[195.,270.]
  written=[]
  def run():
   with patch.object(rpo,'_reframe_sample',side_effect=sample), \
        patch.object(prf,'update_print_frames',side_effect=lambda *a,**kw:written.append('frames')), \
        patch.object(rpo,'_checkpoint'):
    try:rpo.paper_setup(self.s,'reframe_apply',1,'','b1',sample_no='001')
    except Exception as exc:written.append(repr(exc))
  t=threading.Thread(target=run);t.start()
  self.assertTrue(started.wait(2))
  with self.assertRaises(ProjectConflictError) as raised:
   self.s.register_project_task('grading',exclusive=True)
  self.assertEqual(raised.exception.code,'task_busy')
  release.set();t.join(3)
  self.assertIn('frames',written)

 def test_legacy_rescan_holds_mutex_until_writeback(self):
  import threading
  from unittest.mock import patch
  from server.session import ProjectConflictError
  from server import workflow_ops as wf
  import core.scan_size as ss
  import core.scan_alignment as sa
  p=self.s.project
  p.update(revision=1,blank=[dict(name='b1',image='')],batches=[dict(id='b1',name='甲')],
           submissions=[dict(id='s1',batch_id='b1',mapping=[1],pages=[dict(name='old',image='')])])
  started,release=threading.Event(),threading.Event()
  def capture(*a,**kw):
   started.set();release.wait(3)
   return [dict(name='new',image='')]
  written=[]
  def run():
   with patch.object(wf,'capture',side_effect=capture), \
        patch.object(sa,'prepare_submission'), \
        patch.object(ss,'replace_scan',side_effect=lambda *a,**kw:written.append('replace_scan')), \
        patch.object(wf,'_checkpoint'):
    try:wf.rescan_submission(self.s,'b1',0)
    except Exception as exc:written.append(repr(exc))
  t=threading.Thread(target=run);t.start()
  self.assertTrue(started.wait(2))
  with self.assertRaises(ProjectConflictError) as raised:
   self.s.register_project_task('grading',exclusive=True)
  self.assertEqual(raised.exception.code,'task_busy')
  release.set();t.join(3)
  self.assertIn('replace_scan',written)
