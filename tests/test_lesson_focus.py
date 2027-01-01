"""按批讲评只用已确认的逐题计数，不暴露单份卷的转写或学号。"""
from copy import deepcopy
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from core.project_stats import project_statistics
from server import review_print_ops
from server.session import WorkspaceSession


class LessonFocusTests(unittest.TestCase):
    def setUp(self):
        self.session = WorkspaceSession(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(review_print_ops, '_face_plan_for_batch', return_value=[]))
        self.enterContext(patch.object(review_print_ops, 'calibration_source', return_value=(None, None)))
        self.project = self.session.project
        self.q = dict(id='a', label='1', group='二', page=1, type='单选题', confirmed=True, answer='A',
                      option_letters=['A','B','C','D'], prompt='私有题干', write_box=[.3,.4,.55,.46])
        self.project.update(revision=1, settings={'paper': [195, 270]}, questions=[self.q],
                            batches=[dict(id=k, name=k, duplex=False) for k in ('甲','乙')])

    def add(self, verdict, text, batch='甲', excluded=False, **extra):
        i = len(self.project['submissions'])
        self.project['submissions'].append(dict(id=str(i), batch_id=batch, name='私有姓名',
                                                 mapping=[1], pages=[{}], excluded=excluded))
        row = dict(id='a', page=1, reviewed=True, verdict=verdict, transcription=text,
                   reason='私有话语', **extra)
        self.project['runs'].append(dict(revision=1, submission=i, results=[row]))
        return row

    def stats(self, batch='甲'):
        return review_print_ops.get_print_state(self.session, batch)['stats']['items'][0]

    def test_latest_reviewed_only_and_no_student_details(self):
        self.add('correct','A')
        self.add('correct','A')
        edited = self.add('incorrect','B')
        self.add('incorrect','C')
        self.add('incorrect','', is_blank=True)
        self.add('incorrect','未辨别转录')
        self.add('needs_review','A')
        self.add('incorrect','D', region_stale=True)
        self.add('incorrect','B', incomplete_review_hold=True)
        self.add('incorrect','D', excluded=True)
        self.add('incorrect','D', batch='乙')
        self.project['runs'].append(dict(deepcopy(self.project['runs'][3]),comparison_only=True))
        self.project['runs'][-1]['results'][0]['transcription']='D'
        self.project['runs'].insert(0, dict(revision=1, submission=0,
            results=[dict(id='a',page=1,verdict='incorrect',transcription='D',reviewed=True)]))
        before = deepcopy(self.project)
        a = self.stats()
        self.assertEqual((a['group'],a['page'],a['correct'],a['wrong'],a['pending']),('二',1,2,4,3))
        self.assertEqual(a['choice_counts'],{'A':2,'B':1,'C':1,'D':0,'未答':1,'不明':1})
        self.assertEqual(a['wrong_choices'], {'B':1, 'C':1})
        self.assertEqual(a['reference_choices'], ['A'])
        self.assertEqual(a['blank'],1)
        self.assertEqual(a['rate'], 2/6)
        self.assertNotIn('私有',str(a))
        self.assertNotIn('未辨别转录',str(a))
        self.assertEqual(self.project['runs'],before['runs'])
        self.assertEqual(self.stats('乙')['wrong_choices'], {'D':1})
        edited.update(teacher_verdict=True, verdict='correct', transcription='A')
        self.assertEqual(self.stats()['wrong_choices'], {'C':1})

    def test_partial_multiselect_and_repeated_option(self):
        self.q.update(type='多选题', answer='AB')
        self.add('correct','AB')
        self.add('partial','A')
        self.add('incorrect','ACC')
        a=self.stats()
        self.assertEqual(a['wrong_choices'],{'A':1,'C':1})
        self.assertEqual(a['reference_choices'],['A','B'])
        self.assertEqual(a['choice_counts']['A'],3)
        self.assertEqual((a['wrong'],a['partial'],a['rate']),(1,1,.5))

    def test_reference_choices_show_only_unambiguous_confirmed_option_symbols(self):
        self.add('incorrect','C')
        for updates in (dict(answer='A 或 B'),dict(answer='A、C'),dict(confirmed=False),
                        dict(type='简答题'),dict(accepted_answers=['B']),dict(needs_context=True),
                        dict(answer='私有答案'),dict(card_number_pending=True),dict(answer='Z')):
            with self.subTest(data=updates),patch.dict(self.q,updates):
                data=self.stats()
                self.assertEqual(data['reference_choices'],[])
                self.assertNotIn('私有',str(data))
        self.q.update(answer='②',option_letters='①②③')
        self.assertEqual(self.stats()['reference_choices'],['②'])
        self.q.update(type='涂卡单选',answer='B',omr_boxes=[[.1,.1,.2,.2],[.3,.1,.4,.2]])
        self.assertEqual(self.stats()['reference_choices'],['B'])

    def test_corrected_blank_keeps_other_errors_and_their_counts(self):
        self.add('incorrect','B')
        row=self.add('incorrect','',is_blank=True)
        self.assertEqual(self.stats()['blank'],1)
        row.update(verdict='correct',is_blank=False,transcription='A',teacher_verdict=True)
        result=self.stats()
        self.assertEqual((result['correct'],result['wrong'],result['blank']),(1,1,0))
        self.assertEqual(result['wrong_choices'],{'B':1})

    def test_written_unanswered_and_ungraded(self):
        self.q.pop('option_letters')
        self.q.update(type='简答题',answer='包含两点')
        self.add('incorrect','', is_blank=True)
        self.add('needs_review','')
        self.add('partial','一点')
        a=self.stats()
        self.assertIsNone(a['choice_counts'])
        self.assertEqual((a['wrong'],a['blank'],a['pending'],a['rate']), (1,1,1,.25))
        self.assertEqual(a['wrong_choices'],{})
        empty=project_statistics(self.project,['乙'])['items'][0]
        self.assertEqual((empty['rate'], empty['reviewed'], empty['wrong']), (None,0,0))
