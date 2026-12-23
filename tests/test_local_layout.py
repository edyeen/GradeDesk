import unittest,json,copy
from unittest.mock import patch
import numpy as np
from core.geometry import encode
from core.local_layout import redetect_groups,crop_bounds,pixel_box_to_page

class LocalLayoutTests(unittest.TestCase):
 def setUp(self):
  self.qs=[{'id':'P1-Q1-1','page':1,'write_box':[.2,.2,.5,.3],'answer':'oil'}, {'id':'P1-Q3-1','page':1,'write_box':[.35,.675,.9,.7],'answer':'Art can be powerful.'}]
  self.page=encode(np.full((1500,1100,3),255,np.uint8))
 def test_crop_to_page_and_unchanged_other_group(self):
  saved=copy.deepcopy(self.qs);crop=crop_bounds([self.qs[1]],1100,1500)
  out={'items':[{'id':'P1-Q3-1','write_box_px':[400,180,1000,230],'number_box_px':[150,190,170,210]}]}
  with patch('core.engine.call_model',return_value=(json.dumps(out),{})) as call:
   result=redetect_groups({},self.qs,[self.page],lambda r:None,lambda p:None,['P1-Q3-1'])
  self.assertEqual(call.call_count,1);self.assertEqual(self.qs,saved);self.assertEqual(result[0],saved[0])
  self.assertAlmostEqual(result[1]['write_box'][1],(crop[1]+180)/1500)
  self.assertEqual(result[1]['answer'],saved[1]['answer'])
 def test_invalid_pixels_rejected(self):
  for box in [[0,0,1200,40],[1,2,3,float('nan')],[10,10,9,20]]:
   with self.assertRaises(ValueError):pixel_box_to_page(box,[0,500,1100,1300],(1100,1500))
 def test_missing_id_does_not_apply_partial(self):
  saved=copy.deepcopy(self.qs)
  with patch('core.engine.call_model',return_value=('{"items":[]}',{})):
   with self.assertRaises(ValueError):redetect_groups({},self.qs,[self.page],lambda r:None,lambda p:None)
  self.assertEqual(self.qs,saved)
 def test_local_crop_contains_real_bottom_section(self):
  qs=[{'write_box':[.35,.675,.9,.7]},{'write_box':[.5,.825,.9,.85]}]
  crop=crop_bounds(qs,1106,1531)
  self.assertLess(crop[1],.675*1531);self.assertGreater(crop[3],.89*1531)

 def test_moving_answer_box_keeps_reading_geometry(self):
  from core.layout import apply_manual_box
  from core.ink import analyze_ink
  blank=np.full((1400,1000,3),255,np.uint8)
  student=blank.copy();student[430:465,700:820]=20
  q={'id':'Q1','page':1,'write_box':[.20,.30,.28,.34],
     'read_region':[.19,.29,.90,.35],'ink_row_y':.32,
     'layout_source':'native_pdf_v084','layout_confirmed':True}
  self.assertEqual(analyze_ink(blank,student,[q])['Q1']['ink_state'],'ink')
  apply_manual_box(q,'write_box',[.21,.305,.29,.345])
  self.assertEqual(q['read_region'],[.20,.295,.91,.355])
  self.assertAlmostEqual(q['ink_row_y'],.325)
  self.assertAlmostEqual(q['anchor'][0],.25);self.assertAlmostEqual(q['anchor'][1],.325)
  self.assertEqual(analyze_ink(blank,student,[q])['Q1']['ink_state'],'ink')

 def test_moving_choice_box_shifts_slot_without_losing_ink(self):
  from core.layout import apply_manual_box
  from core.ink import analyze_ink
  blank=np.full((1400,1000,3),255,np.uint8)
  student=blank.copy();student[428:462,720:755]=20
  q={'id':'Q2','page':1,'write_box':[.70,.30,.77,.34],
     'choice_slot_box':[.71,.305,.76,.335],'slot_box':[.70,.30,.77,.34],
     'read_region':[.66,.29,.80,.35],'ink_row_y':.32,
     'layout_source':'native_pdf_v084','layout_confirmed':True}
  apply_manual_box(q,'write_box',[.71,.305,.78,.345])
  self.assertEqual(q['choice_slot_box'],[.72,.31,.77,.34])
  self.assertEqual(q['slot_box'],[.71,.305,.78,.345])
  self.assertEqual(q['read_region'],[.67,.295,.81,.355])
  self.assertEqual(analyze_ink(blank,student,[q])['Q2']['ink_state'],'ink')

 def test_redrawing_answer_box_still_clears_stale_subregions(self):
  from core.layout import apply_manual_box
  q={'id':'Q1','page':1,'write_box':[.20,.30,.28,.34],
     'read_region':[.19,.29,.90,.35],'ink_row_y':.32,
     'choice_slot_box':[.21,.305,.27,.335],'slot_box':[.20,.30,.28,.34]}
  apply_manual_box(q,'write_box',[.60,.60,.80,.70])
  for key in ('read_region','choice_slot_box','ink_row_y','slot_box'):
   self.assertNotIn(key,q)
