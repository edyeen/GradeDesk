"""卷面分只基于虚构题目，核对复核界面、打印与统计使用同一规则。"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import fitz
import numpy as np

from core import paper_scores as scores
from core.batching import print_plan
from core.digital import export
from core.geometry import encode
from core.layout_approval import approve, approved
from core.print_output import build_print_signature, write_face_pdf
from core.project_stats import project_statistics
from core.project_store import load_project
from core.scorecard import collect
from server.paper_scoring import move, save, state
from server.review_print_ops import get_review_state, get_review_run, get_print_state, run_face_pdf, confirm_print_job
from server.session import WorkspaceSession


def levels(*rows):
    return [dict(label=k, threshold=v) for k, v in rows]


class PaperScores(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory()))
        self.session = WorkspaceSession(self.path/'work')
        self.p = self.session.project
        self.img = encode(np.full((270, 195, 3), 255, np.uint8))
        self.p.update(questions=[dict(id='x', page=1, label='1', group='一', confirmed=True, answer='A',
                                     write_box=[.3,.25,.53,.34]),
                                 dict(id='y', page=1, label='2', group='一', confirmed=True, answer='B',
                                      write_box=[.3,.53,.54,.61])],
                      blank=[self.img], batches=[dict(id=b, name=b, classroom=dict(id=room))
                                                for b, room in [('a','R'),('b','R'),('c','S')]],
                      print_jobs=[dict(batch_id='a',side=i,revision=0) for i in (1,2)])
        self.p.setdefault('settings', {})['paper'] = [195,270]
        for i,(bid, v, w) in enumerate([('a','correct','partial'),('a','correct','incorrect'),
                                        ('b','correct','incorrect'),('c','incorrect','correct')]):
            self.p['submissions'].append(dict(id=f'u{i}',batch_id=bid,mapping=[1],name=f'卷{i}',pages=[self.img]))
            self.p['runs'].append(dict(revision=0,submission=i,coordinate_space='template',
                                       review_pages={'1': self.img},results=[
                dict(id=k,page=1,verdict=verdict,reviewed=True,teacher_verdict=True,
                     mark_box=[.3,y,.35,y+.03],manual_mark=True)
                for k,verdict,y in [('x',v,.27),('y',w,.54)]]))
        approve(self.p)

    def update(self, **fields):
        data = state(self.session)
        data['config'].update(fields)
        data['items'][0]['points'] = 2
        data['items'][1]['points'] = 3.25
        return save(self.session, data)

    def test_defaults_weights_persist_without_regrade(self):
        old = [deepcopy(run['results']) for run in self.p['runs']]
        self.assertEqual([row['points'] for row in state(self.session)['items']], [1,1])
        self.assertEqual(scores.calculate(self.p)[0]['score'], 1.5)
        saved = self.update(enabled=True,position=[.5,.14])
        self.assertEqual(saved['config']['position'], [.5,.14])
        self.assertEqual([run['results'] for run in self.p['runs']],old)
        self.assertTrue(approved(self.p))
        self.assertTrue(self.p['print_jobs'][0]['stale'])
        self.assertNotIn('stale',self.p['print_jobs'][1])
        reopened = load_project(self.session.path)
        self.assertEqual(scores.stamps(reopened)[0]['text'],'3.625')
        self.assertEqual(scores.calculate(reopened)[0]['max_score'],5.25)
        self.assertEqual(get_review_state(self.session)['runs'][0]['score'],3.625)
        self.assertEqual(get_review_run(self.session,0)['items'][1]['score'],1.625)
        self.assertEqual(scores.stamps(reopened)[1]['text'],'2')
        reopened.pop('paper_score')
        self.assertEqual(scores.stamps(reopened),{})

    def test_class_rank_ties_and_pending(self):
        self.update(mode='grade',metric='rank',levels=levels(('A+',20),('A',50),('B',100)), enabled=True)
        self.assertEqual([r['text'] for r in scores.calculate(self.p).values()], ['A+','A','A','A+'])
        self.p['runs'].append(dict(self.p['runs'][1],comparison_only=True,results=[]))
        self.p['runs'].append(dict(self.p['runs'][1],revision=-1,results=[]))
        self.assertEqual(scores.stamps(self.p)[1]['text'],'A')
        self.p['submissions'].append(dict(batch_id='b', name='待批'))
        self.assertEqual(list(scores.stamps(self.p)),[3])
        self.assertTrue(scores.calculate(self.p)[1]['rank_pending'])
        self.p['submissions'][-1]['excluded']=True
        self.assertEqual(len(scores.stamps(self.p)),4)
        self.p['runs'][0]['results'][0].update(answer_stale=True)
        self.assertFalse(scores.calculate(self.p)[0]['complete'])
        self.assertEqual(list(scores.stamps(self.p)),[3])

    def test_thresholds_and_summary(self):
        self.update(enabled=True,mode='grade',metric='score',levels=levels(('优',3.5),('良',3.25),('合格',0)))
        self.assertEqual([r['text'] for r in scores.calculate(self.p).values()], ['优','合格','合格','良'])
        self.update(mode='grade',metric='accuracy',levels=levels(('A+',75),('A',50),('B',0)))
        self.assertEqual([r['text'] for r in scores.calculate(self.p).values()], ['A+','A','A','A'])
        stats = project_statistics(self.p,['a'])
        self.assertEqual((stats['max_score'],stats['average'],stats['mean_rate']),(5.25,2.8125,.625))
        rows,_,rates = collect(self.p,self.p['batches'][0],dict(id='R',students=[]))
        self.assertEqual([r[0] for r in rows],[3.625,2])
        self.assertEqual(rates,[1,.25])
        self.update(enabled=False)
        self.assertFalse(scores.stamps(self.p))
        self.assertEqual(scores.calculate(self.p)[0]['score'],3.625)

    def test_bad_inputs_and_conflict_rollback(self):
        self.p.pop('project_id',None)
        original = deepcopy(self.p)
        stale = state(self.session)
        self.assertNotIn('project_id', self.p)
        for value in (-1,True,float('nan'),.0001,1001,'1'):
            data = state(self.session)
            data['items'][0]['points'] = value
            with self.assertRaises(ValueError):
                save(self.session,data)
        for bad in [dict(position=[-1,20]), dict(position=[False,1]), dict(levels=[]),
                    dict(levels=levels(('A',60),('A',0))), dict(levels=levels(('A',20),('B',30))),
                    dict(metric='rank',levels=levels(('A',60),('B',80)))]:
            with self.assertRaises(ValueError):
                self.update(**bad)
        with patch.object(self.session,'checkpoint',side_effect=OSError('空间不足')):
            with self.assertRaises(OSError):
                self.update(enabled=True)
        self.assertEqual(self.p,original)
        saved = self.update(enabled=True,position=[1,0])
        self.assertEqual(saved['config']['position'],[.875,.051])
        with self.assertRaises(ValueError):
            save(self.session,stale)
        self.session.project_generation += 1
        with self.assertRaises(ValueError):
            save(self.session,saved)

    def test_print_and_digital_same_origin_never_on_original(self):
        self.update(enabled=True,position=[.5,.14])
        paper = [195,270]
        plan = print_plan(self.p,'a',1,require_calibration=False)
        self.assertEqual([r['paper_stamp']['text'] for r in plan],['3.625','2'])
        sig = build_print_signature(plan,1,paper,[0,0],None)
        target,_,_ = write_face_pdf(plan,1,paper,[0,0],self.path)
        marked = self.path/'marked.pdf'
        export(self.p,'a',paper,marked)
        for file in (target,marked):
            with fitz.open(file) as doc:
                self.assertEqual([page.get_text().strip() for page in doc],['3.625','2'])
                word = doc[0].get_text('words')[0]
                self.assertAlmostEqual((word[0]+word[2])/2/doc[0].rect.width,.5,delta=.01)
                self.assertAlmostEqual((word[1]+word[3])/2/doc[0].rect.height,.14,delta=.01)
        export(self.p,'a',paper,self.path/'raw.pdf',annotated=False)
        with fitz.open(self.path/'raw.pdf') as doc:
            self.assertFalse(doc[0].get_text())
        self.update(enabled=True,position=[.4,.8])
        moved = print_plan(self.p,'a',1,require_calibration=False)
        self.assertNotEqual(sig,build_print_signature(moved,1,paper,[0,0],None))
        self.update(enabled=True,mode='grade',metric='score',levels=levels(('优秀',3),('合格',0)))
        with fitz.open() as doc:
            scores.draw(doc.new_page(),scores.stamps(self.p)[0],paper,[0,0],None)
            self.assertEqual(doc[0].get_text().strip(),'优秀')

    def test_move_applies_to_all_papers_without_stale_drag(self):
        self.update(enabled=True,position=[.8,.15])
        version = get_review_state(self.session)['paper_score_version']
        move(self.session,dict(version=version,position=[.4,.2]))
        self.assertEqual([s['position'] for s in scores.stamps(self.p).values()],[[.4,.2]]*4)
        with self.assertRaises(ValueError):
            move(self.session,dict(version=version,position=[.6,.3]))
        self.assertEqual(scores.stamps(load_project(self.session.path))[3]['position'],[.4,.2])

    def test_new_batch_rank_change_expires_only_affected_front(self):
        self.update(mode='grade', metric='rank', levels=levels(('A',20),('B',100)), enabled=True)
        old = run_face_pdf(self.session, batch_id='a', side=1, action='export', folder=str(self.path))['job']
        self.assertEqual(old['paper_score_rows'][0][1]['text'],'A')
        self.p['batches'].append(dict(id='new',classroom={'id':'S'},name='补扫'))
        self.p['submissions'].append(dict(self.p['submissions'][0], id='extra', batch_id='new'))
        run = deepcopy(self.p['runs'][0])
        run.update(submission=4)
        run['results'][1]['verdict']='correct'
        self.p['runs'].append(run)
        self.assertFalse(scores.outdated_jobs(self.p,[old]))
        self.p['batches'][-1]['classroom']['id']='R'
        self.assertEqual(scores.stamps(self.p)[0]['text'],'B')
        self.assertTrue(get_print_state(self.session,'a')['jobs'][0]['stale'])
        with self.assertRaisesRegex(ValueError,'排名'):
            confirm_print_job(self.session,old['id'])
        self.assertTrue(old['stale'])
        fresh = run_face_pdf(self.session, batch_id='a', side=1, action='export', folder=str(self.path))['job']
        confirm_print_job(self.session,fresh['id'])
        self.assertEqual(fresh['status'],'教师确认完成')
