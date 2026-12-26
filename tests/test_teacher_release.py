import tempfile
import unittest
from pathlib import Path
from openpyxl import Workbook
from core.marks import output_rows,review_symbol
from core.engine import validate_items,allows_partial
from core.regrade import reshape_mark_for_verdict
from core.review_fast import _reading_text
from server.session import WorkspaceSession


class TeacherRelease(unittest.TestCase):
    def test_changed_roster_is_not_imported(self):
        with tempfile.TemporaryDirectory() as d:
            s=WorkspaceSession(d)
            file=Path(d)/'anonymous.xlsx'
            def write(n):
                book=Workbook()
                sheet=book.active
                sheet.title='一班'
                sheet.append(['学号','姓名'])
                for i in range(n):sheet.append([i+1,'示例'+str(i)])
                book.save(file)
                book.close()
            write(3)
            snap=s.preview_batch_class_import(str(file))
            s.batch_import_classes(str(file),preview_id=snap['preview_id'])
            snap=s.preview_batch_class_import(str(file))
            write(1)
            with self.assertRaisesRegex(ValueError,'变化'):
                s.batch_import_classes(str(file),preview_id=snap['preview_id'],allow_conflicts=True)
            self.assertEqual(len(s.list_classes()[0]['students']),3)

    def test_display_and_print_share_partial_symbol(self):
        q=dict(id='1',write_box=[.1,.6,.8,.8],bbox=[.08,.5,.9,.9],rubric='语法错误给半对')
        paper=[195,270]
        r=dict(id='1',verdict='partial',mark_box=q['bbox'])
        reshape_mark_for_verdict(r,'incorrect',q,paper)
        self.assertEqual(r['mark_box'][2:],[.8,.8])
        self.assertTrue(allows_partial(q))
        self.assertFalse(allows_partial({'rubric':'只判对错'}))
        self.assertEqual(validate_items({'items':[dict(r,reason='语法')]},['1'],True)[0]['verdict'],'partial')
        for loc in ['write_br','write_center','question_center','question_br']:
            for size in ['write','question','fixed']:
                opts=dict(placement=loc,sizing=size,check_pct=250)
                sym=review_symbol(r,q,opts,paper)
                self.assertEqual(len(sym['paths']),2)
                self.assertEqual(sym['box'],output_rows([r],{'questions':[q]},opts,paper)[0]['_display_box'])
        dual={'first':dict(r,reason='依据甲'),'second':dict(r,reason='依据乙')}
        summary=_reading_text({'dual_review':{'items':{'1':dual}}},r,None)
        self.assertIn('依据甲',summary)
        self.assertIn('依据乙',summary)
