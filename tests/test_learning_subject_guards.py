"""分科归档和经典个人英语档案使用虚构数据。"""
import unittest

from core.learning import assignment_snapshot, trends
from core.learning_atoms import atom_mastery
from core.learning_source import original_rows
from core.targeted_practice import write_profile_html
from server import review_print_ops as reports
import test_learning_source as fixtures


class SubjectGuardTests(unittest.TestCase):
    def setUp(self):
        f = self.f = fixtures.SourceTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.q = f.p['questions'][0]
        self.q.update(type='涂卡单项选择题')
        self.result = f.p['runs'][0]['results'][0]

    def test_only_selected_letter_cannot_prove_cause_and_rearchive_keeps_manual_tag(self):
        f = self.f
        f.archive(f.confirm()['token'])
        row, = f.db.learning_records(f.cid)
        self.assertEqual(row['error_tag'], '错因待核')
        self.assertEqual(reports.get_class_learning(f.session, f.cid)['tag_counts'], {'错因待核': 1})
        self.assertIn(('错因待核', 1), [(r[2], r[3]) for r in trends([row])])
        f.db.set_error_tag(row, '审题遗漏与书写规范')
        f.archive()
        saved, = f.db.learning_records(f.cid)
        self.assertEqual((saved['error_tag'], saved['manual_tag']), ('审题遗漏与书写规范', 1))
        self.result.update(is_blank=True, transcription='')
        f.archive()
        info = reports.get_class_learning(f.session, f.cid, 'student')
        self.assertEqual(info['tag_counts'], {'未作答': 1})
        target, = info['profile']['targets']
        self.assertEqual((target['blank'], target['tried'], target['wrong']), (1, 0, 0))
        self.assertIsNone(target['rate'])

    def test_classic_english_profile_does_not_report_math_as_english(self):
        f = self.f
        f.archive(f.confirm()['token'])
        math = f.db.atom_records(f.cid)
        self.assertEqual(math[0]['sub_skill'], '分数大小比较')
        self.assertEqual(reports.get_class_learning(f.session, f.cid, 'student')
                         ['profile']['targets'][0]['subject'], '数学')
        path = f.path/'english.html'
        write_profile_html(path, '示例', math, atom_mastery(math))
        self.assertNotIn('分数大小比较', path.read_text('utf8'))

    def test_non_english_subject_does_not_inherit_english_labels_from_question_type(self):
        f = self.f
        f.p.update(card_mode=False)
        self.q.update(prompt='下列关于分数大小比较的说法，哪一项正确？', type='选择题',
                      curriculum_tags={'skill_domain': '语法结构', 'sub_skill': '一般现在时'})
        for subject in ('数学', '历史', '道德与法治', '语文', '通用'):
            f.p['subject_pack'] = {'name': subject}
            draft, = original_rows(f.p)
            self.assertEqual((draft['domain'], draft['skill']), ('', ''))
            _, rows, _ = assignment_snapshot(f.p, f.batch, f.room, '练习', '2027-01-01')
            self.assertEqual(rows[0]['error_tag'], '错因待核')
            self.assertFalse(rows[0]['atom_evidence'])
        f.p['subject_pack'] = {'name': '英语'}
        self.assertEqual(original_rows(f.p)[0]['skill'], '一般现在时')
        self.q['prompt'] = 'She ___ every day. A. walks B. walk'
        f.archive()
        english, = f.db.atom_records(f.cid)
        self.assertEqual(english['sub_skill'], '一般现在时')
        self.assertEqual(english['is_blank'], 0)
        self.result.update(is_blank=True, transcription='')
        f.archive()
        from core.learning_profile import english_profile_rows
        self.assertFalse(english_profile_rows(f.db.atom_records(f.cid)))
        self.assertEqual(english_profile_rows([english]), [english])
        self.assertEqual(english_profile_rows(iter([english])), [english])
