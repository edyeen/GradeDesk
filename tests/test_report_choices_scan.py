import unittest
from copy import deepcopy
from unittest.mock import patch

from core.choice_stats import locate_options, shared_picture_bank


def item(index,y,**kwargs):
    q=dict(id=str(index),type='单选题',answer='A',page=2,write_box=[.1,y,.14,y+.021])
    q.update(kwargs)
    return dict(question=q,choice_counts=dict(A=1,B=2,C=3,D=0))


def row(text,x,y):
    return dict(text=text,box=[x,y,x+.025,y+.017],score=.98)


def line(texts,y):
    return [row(text,x,y) for text,x in zip(texts,[.12,.34,.55,.76])]


class ScanChoices(unittest.TestCase):
    def test_close_horizontal_and_vertical_choices(self):
        items=[item(n,y) for n,y in enumerate([.194,.238,.284,.374],1)]
        items[1]['choice_counts']['D']=1
        original=deepcopy(items)
        rows=line(['A. left','B. middle','C. right'],.228)+line(['A.3','B.5','C.7'],.271)
        rows.extend(row(label+'. text',.15,top+.022*n)
                    for top in (.32,.408) for n,label in enumerate('ABC'))
        with patch('core.auto_layout.ocr_rows',return_value=rows):
            positions=locate_options({},items[::-1])
        self.assertEqual(set(positions),{'1','2','3','4'})
        for index,top in enumerate([.228,.271,.32,.408],1):
            self.assertEqual(list(positions[str(index)]),list('ABC'))
            self.assertEqual(positions[str(index)]['A'][1],top)
        self.assertEqual(items,original)

    def test_missing_first_row_cannot_borrow_from_next_question(self):
        with patch('core.auto_layout.ocr_rows',return_value=line(['A.1','B.2','C.3'],.192)):
            positions=locate_options({},[item(1,.16),item(2,.2)])
        self.assertEqual(list(positions),['2'])

    def test_keep_fourth_option_when_present(self):
        with patch('core.auto_layout.ocr_rows',return_value=line(['A.3','B.5','C.7','D.9'],.13)):
            self.assertEqual(list(locate_options({},[item(1,.1)])['1']),list('ABCD'))

    def test_never_guess_from_insufficient_or_conflicting_evidence(self):
        rows=line(['A.3','B.5','C.7'],.13)
        for sample,changes in [
            (rows[:2],{}),(rows+rows[:1],{}),
            (rows[:2]+[dict(rows[2],score=.4)],{}),
            (line(['A.3','C.7','B.5'],.13),{}),
            (rows,dict(answer='D')),(rows,dict(type='多选题')),
            (rows,dict(report_letters=list('ABCD'))),(rows,dict(option_letters=list('ABCD'))),
        ]:
            with self.subTest(changes=changes),patch('core.auto_layout.ocr_rows',return_value=sample):
                self.assertFalse(locate_options({},[item(1,.1,**changes)]))


class PictureBank(unittest.TestCase):
    def setUp(self):
        self.previous=[item(n,.6+n*.05,page=1,group='配对',type='配图选择题',
                            prompt='请按背面配图填写字母。',answer=letter)
                       for n,letter in enumerate('ABD',1)]
        self.current=[item(4,.19)]
        self.rows=line(['A.','B.','C.','D.'],.1)

    def locate(self,rows):
        with patch('core.auto_layout.ocr_rows',return_value=rows):
            return shared_picture_bank({},self.previous,self.current)

    def test_one_row_above_answer_area(self):
        group,boxes=self.locate(self.rows[::-1]+line('ABCD',.23))
        self.assertEqual(group,self.previous)
        self.assertEqual(list(boxes),list('ABCD'))
        self.assertEqual(boxes['B'],self.rows[1]['box'])

    def test_conflicts_or_incomplete_labels(self):
        for sample in [self.rows[:3],self.rows+line('ABCD',.13),
                       self.rows+[row('E.',.92,.10)],self.rows[:3]+[row('D.',.8,.13)],
                       self.rows[:3]+[dict(self.rows[3],score=.5)],
                       line('ACBD',.1),line('ABCD',.2),line(['A.','B.','C.','D. bird'],.1)]:
            with self.subTest(sample=sample):
                self.assertEqual(self.locate(sample),([],{}))

    def test_unrelated_or_already_located_questions(self):
        for changes in [dict(group='另一大题'),dict(type='单选题'),dict(page=3),
                        dict(option_boxes={'A':[.2,.4,.22,.42]})]:
            with self.subTest(changes=changes),patch.dict(self.previous[1]['question'],changes):
                self.assertEqual(self.locate(self.rows),([],{}))
        for member in self.previous:member['question'].pop('prompt')
        self.assertEqual(self.locate(self.rows),([],{}))
