"""Learning records should not turn every half mark into a spelling error."""
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

from core.learning import (PARTIAL_CHOICE, PARTIAL_FORMAT, PARTIAL_GENERIC, PARTIAL_GRAMMAR,
                           FORMAT, initial_error_tag, learning_row, trends, write_learning_csv)
from server.review_print_ops import get_class_learning


def row(**kw):
    return dict(dict(verdict='partial', error_tag=PARTIAL_GENERIC, student_name='示例',
                     reviewed=True, question_type='材料题', prompt='简要说明理由', is_blank=False,
                     expected='要点甲、要点乙', transcription='要点乙', ordinal=2,
                     date='2025-04-03', assignment_name='模拟练习', assignment_id='a'), **kw)


class LearningPartialsTest(unittest.TestCase):
    def test_no_spelling_inference_from_partial_alone(self):
        for name in ['作文', '数学应用题', '历史材料题', '道德与法治', '选择题']:
            q=dict(type=name, answer='1234', confirmed=True)
            self.assertEqual(initial_error_tag(q,row(transcription='12 34')), PARTIAL_GENERIC)
        q=dict(type='单词拼写', answer='tree', confirmed=True)
        self.assertEqual(initial_error_tag(q,row(transcription='tr ee')), PARTIAL_FORMAT)
        self.assertEqual(initial_error_tag(q,row(transcription='tr e')), PARTIAL_GENERIC)
        self.assertEqual(initial_error_tag(q,row(transcription='tr ee',uncertain=True)), PARTIAL_GENERIC)

    def test_choice_requires_evidence_of_strict_subset(self):
        q=dict(type='多选题',answer='A、B、C',confirmed=True)
        for value in ['A','c b','Ｂ，Ａ']:
            self.assertEqual(initial_error_tag(q,row(transcription=value)),PARTIAL_CHOICE)
        for value in ['ACD','ABCD','ABC','','可能选A','D']:
            self.assertEqual(initial_error_tag(q,row(transcription=value)),PARTIAL_GENERIC)

    def test_grammar_needs_original_quote(self):
        q=dict(type='英语作文', rubric='语法错误给半对', confirmed=True)
        r=row(transcription='She like it.', grammar_error='like', meaning_correct=True)
        self.assertEqual(initial_error_tag(q,r),PARTIAL_GRAMMAR)
        self.assertEqual(initial_error_tag(q,dict(r,grammar_error='likes')),PARTIAL_GENERIC)

    def test_legacy_archive_is_relabelled_only_in_view(self):
        source=row(error_tag=PARTIAL_FORMAT)
        self.assertEqual(learning_row(source)['error_tag'], PARTIAL_GENERIC)
        self.assertEqual(source['error_tag'], PARTIAL_FORMAT)
        self.assertEqual(learning_row(dict(source, manual_tag=1))['error_tag'],PARTIAL_FORMAT)
        old_word=dict(source,question_type='单词拼写', expected='tree',transcription='tr ee')
        self.assertEqual(learning_row(old_word)['error_tag'],PARTIAL_FORMAT)
        self.assertEqual(learning_row(dict(source,verdict='incorrect'))['error_tag'], PARTIAL_FORMAT)

    def test_weighted_trends_and_csv(self):
        records=[row(),row(error_tag=PARTIAL_CHOICE),row(reviewed=False),
                 row(verdict='incorrect',error_tag=FORMAT),
                 row(assignment_id='b',date='2025-04-06',verdict='correct',error_tag='')]
        values={(day,tag):(count,total,ratio) for day,_,tag,count,total,ratio,_ in trends(records)}
        self.assertEqual(values['2025-04-03',PARTIAL_GENERIC],(.5,3,1/6))
        self.assertEqual(values['2025-04-03',PARTIAL_CHOICE],(.5,3,1/6))
        self.assertEqual(values['2025-04-03',FORMAT],(1,3,1/3))
        self.assertEqual(values['2025-04-06',PARTIAL_GENERIC],(0,1,0))
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'summary.csv'
            write_learning_csv(path,records)
            data=path.read_text(encoding='utf-8-sig')
            self.assertNotIn(PARTIAL_FORMAT,data)
            self.assertIn('半对题数,折合失分题次',data)
            self.assertIn('2,1.0',data)

    def test_summary_keeps_newest_and_separates_blank_from_missing_transcription(self):
        records=[row() for _ in range(120)]
        records.extend([row(assignment_id='b',ordinal=7,verdict='incorrect',date='2025-04-05',is_blank=1,
                            error_tag=FORMAT,transcription=''),row(date='2025-04-06',reviewed=False)])
        session=SimpleNamespace(_lock=nullcontext(),class_register=SimpleNamespace(learning_records=lambda *_: records))
        summary=get_class_learning(session,'c')
        self.assertEqual(len(summary['wrong_items']),120)
        self.assertEqual(summary['wrong_items'][0]['ordinal'],7)
        self.assertTrue(summary['wrong_items'][0]['is_blank'])
        self.assertEqual(summary['tag_counts'],{FORMAT:1})
        self.assertEqual(summary['partial_count'],120)
        self.assertEqual(summary['wrong_count'],1)
