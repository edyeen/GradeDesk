import unittest
from core.batching import review_entries, corner_marks, latest_runs

class TestPaperOrder(unittest.TestCase):
    def test_regrade(self):
        p=dict(revision=9,submissions=[dict(batch_id='A') for _ in range(38)],
               runs=[dict(submission=i,revision=9) for i in [4,6,1,3,7,5,2,0,8]+list(reversed(range(38)))])
        rows=review_entries(p)
        self.assertEqual(len(rows),38)
        self.assertEqual([i for i,_ in rows],list(range(46,8,-1)))
        for n,(i,label) in enumerate(rows):
            self.assertIs(p['runs'][i],latest_runs(p,'A')[n])
            self.assertIn(f'{n+1:03}',label)
        p['runs'].extend([dict(submission=0,revision=8),dict(submission=0,revision=9,comparison_only=True)])
        p['submissions'][1]['excluded']=True
        self.assertEqual(review_entries(p),rows[:1]+rows[2:])

    def test_corner(self):
        p=dict(revision=2,questions=[dict(id='q',page=1,write_box=[.2,.3,.4,.35])])
        rows=[dict(id='q',page=1,verdict=v,is_blank=b,mark_box=[.1,.2,.3,.4]) for v,b in
              [('correct',False),('partial',False),('incorrect',False),('incorrect',True)]]
        r=dict(results=rows,revision=2,coordinate_space='template')
        corner_marks(p,r)
        for row in rows:self.assertEqual(row['mark_box'][2:],[.4,.35])
        self.assertTrue(rows[-1]['is_blank'])
        self.assertEqual(rows[0]['mark_box'],rows[1]['mark_box'])
        self.assertGreater(rows[0]['mark_box'][0],.2)
        for item in rows[2:]:self.assertEqual(item['mark_box'],[.2,.3,.4,.35])

    def test_print_plan_preserves_displayed_mark_box_wysiwyg(self):
        import numpy as np
        from core.batching import print_plan
        from core.geometry import encode
        page=dict(encode(np.full((297,210,3),255,np.uint8)),pdf_mm=[210,297])
        q=dict(id='q1',page=1,write_box=[0.24,0.71,0.40,0.76])
        tight_box=[0.236,0.722,0.283,0.747]
        run=dict(submission=0,revision=1,coordinate_space='template',registrations={'1':{'alignment_checked':True}},
                 results=[dict(id='q1',page=1,verdict='incorrect',reviewed=True,mark_box=tight_box[:])])
        project=dict(revision=1,settings={'paper':[210,297]},blank=[page],questions=[q],
                     submissions=[dict(id='s1',name='001',batch_id='b',mapping=[1],pages=[page])],runs=[run])
        plan=print_plan(project,'b',1,require_calibration=False)
        self.assertEqual(plan[0]['rows'][0]['mark_box'],tight_box)

    def test_symbol_size(self):
        from core.marks import symbol_box,mark_options
        opts=mark_options(dict(tick='长尾勾',check_pct=50,wrong_pct=150))
        self.assertEqual(opts['tick'],'长尾勾')
        self.assertEqual(symbol_box([2,2,6,6],'incorrect',opts),[1,1,7,7])
        self.assertEqual(symbol_box([2,2,6,6],'correct',opts),[4,4,6,6])

    def test_driver_compensation(self):
        from core.print_output import spool_plan,driver_order,remember_driver_order
        from core.paper_setup import select_sheets
        from unittest.mock import patch
        from pathlib import Path
        import tempfile
        with tempfile.TemporaryDirectory() as d,patch('core.print_output.driver_order_path',return_value=Path(d)/'order.json'):
            remember_driver_order('Pantum',True)
            self.assertTrue(driver_order('pantum'))
            self.assertFalse(driver_order('other'))
            remember_driver_order('Pantum',False)
            self.assertFalse(driver_order('Pantum'))
        for selection in ['1-10','2,5-7','3']:
            for reverse in (True,False):
                chosen=select_sheets([dict(sheet_no=n) for n in range(1,39)],selection)
                if reverse:chosen.reverse()
                original=chosen[:]
                self.assertEqual(spool_plan(chosen,'simplex',True)[::-1],original)
                self.assertEqual(spool_plan(chosen,'simplex',False),original)
                self.assertEqual(spool_plan(chosen,'duplexlong',True),original)
                self.assertEqual(chosen,original)

    def test_template_adjustment(self):
        from core.template_ui import geometry_only
        q=dict(id="Q1",answer="E",page=1,write_box=[.12,.3,.4,.32])
        self.assertTrue(geometry_only([q],[dict(q,write_box=[.1,.3,.2,.32],layout_source="manual",layout_confirmed=False)]))
        for change in [dict(id="Q2"),dict(answer="F"),dict(page=2),dict(write_box=None)]:
            self.assertFalse(geometry_only([q],[dict(q,**change)]))
        self.assertFalse(geometry_only([q],[]))
