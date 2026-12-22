from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import copy
import io
import unittest
from urllib.request import Request, urlopen

import fitz
from PIL import Image
from core.card_judge import restore_verified_cards
from core.project_store import project_id
from core.layout import enforce_run_review_holds, review_issue
from core.scan_size import check_feed
from server.session import WorkspaceSession
from server.workflow_ops import import_stack


class StackTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.session = WorkspaceSession(tmp.name)
        project_id(self.session.project)

    def stack(self, count, **options):
        path = self.folder / '整叠.pdf'
        with fitz.open() as doc:
            for _ in range(count):
                doc.new_page(width=100, height=140)
            doc.save(path)
        return import_stack(self.session, source='pdf', paths=[str(path)], **options)

    def test_student_kept_and_existing_batch_protected(self):
        result = self.stack(4, duplex=True, answer_source='student')
        self.assertEqual(result['count'], 2)
        self.assertTrue(result['setup']['student_answer_source'])
        before = copy.deepcopy(self.session.project)
        with self.assertRaises(ValueError):
            self.stack(4, duplex=True)
        self.assertEqual(before, self.session.project)

    def test_teacher_and_invalid_batch(self):
        before = copy.deepcopy(self.session.project)
        for count, options in [(5, {}), (4, {'class_id':'invalid'})]:
            with self.assertRaises(ValueError):
                self.stack(count, duplex=True, **options)
            self.assertEqual(before, self.session.project)
        result = self.stack(6, duplex=True)
        self.assertEqual(result['count'], 2)
        self.assertTrue(result['setup']['teacher_answers'])
        self.assertEqual([len(s['pages']) for s in self.session.project['submissions']], [2,2])

    def test_single_and_subject(self):
        key = self.session.get_subject_settings()['packs'][-1]['title']
        self.session.select_subject(key)
        self.assertEqual(self.session._new_with_subject()['subject_pack']['name'], key.split(' v')[0])
        self.assertEqual(self.stack(3, answer_source='blank')['count'], 2)
        self.session.project['questions'] = [dict(id='q')]
        with self.assertRaises(ValueError):
            self.session.select_subject(key)

    def test_webscan_without_naps(self):
        from core.hanvon_webscan import PROFILE
        self.session.save_equipment_settings([], [210,297], {'scanner_profile':PROFILE})
        restarted = WorkspaceSession(str(self.folder))
        self.assertEqual(restarted.local_preferences.devices['scanner_profile'],PROFILE)

    def test_pdf_feed(self):
        rows = [dict(pages=[dict(pdf_mm=[195,270])]) for _ in range(6)]
        rows[1]['pages'].append(dict(pdf_mm=[195,370]))
        self.assertEqual(check_feed(rows), ['002'])

    def test_mobile_lifecycle(self):
        session = self.session
        with patch('core.platform_utils.lan_ipv4', return_value='127.0.0.1'):
            key = session.start_mobile_receiver()['id']
        self.addCleanup(session.stop_mobile_receiver)
        buf = io.BytesIO()
        Image.new('RGB',(30,30),'white').save(buf,format='JPEG')
        with urlopen(Request(session._mobile_receiver.url,data=buf.getvalue()),timeout=5) as result:
            self.assertEqual(result.status,200)
        session.stop_mobile_receiver('stale')
        self.assertEqual(session.mobile_receiver_status(key)['count'],1)
        file, = session.stop_mobile_receiver(key,collect=True)
        self.assertTrue(Path(file).exists())
        session.stop_mobile_receiver(key)
        self.assertFalse(Path(file).exists())


class HistoricalReviewTests(unittest.TestCase):
    def setUp(self):
        self.q = dict(id='q', page=1, confirmed=True, type='单词拼写', answer='mix',
                      rubric='拼写', write_box=[.3,.3,.35,.35])
        self.row = dict(id='q',page=1,transcription='mix',is_blank=False,answer_bbox=[.3,.3,.34,.32],
                        verdict='needs_review',reviewed=False,incomplete_review_hold=True,
                        score_ratio=1,auto_review='resolved',mark_box=[.3,.3,.34,.32],
                        card_judge=dict(model='judge',accepted=True,confidence='high',
                                        verdict='correct',answer='mix',reason='清晰'))
        self.pair = dict(state='conflict',first=dict(read_model='reader',transcription='mix',verdict='correct'),
                         second=dict(read_model='checker',transcription='nix',verdict='incorrect'))
        self.run = dict(results=[self.row],dual_review=dict(items={'q':self.pair}),grading_mode='precise')

    def restore(self):
        restore_verified_cards(self.run,[self.q],[195,270])
        enforce_run_review_holds(self.run)

    def test_reopen(self):
        self.restore()
        self.assertFalse(review_issue(self.row))
        self.assertEqual(self.run['precision_review']['items']['q']['third']['read_model'],'judge')
        self.restore()
        self.assertEqual(self.row['verdict'],'correct')

    def test_keep_disputes(self):
        for change in [dict(geometry_review=True),dict(manual_mark=True),dict(region_stale=True),
                       dict(teacher_transcription='mix'),dict(revision_state='replaced')]:
            with self.subTest(change=change):
                self.row.update(change)
                self.restore()
                self.assertTrue(review_issue(self.row))
                for key in change:
                    self.row.pop(key)
        self.pair['second']['fallback_model']='relay/judge'
        self.restore()
        self.assertTrue(review_issue(self.row))
        self.pair['second'].pop('fallback_model')
        self.row.update(transcription='mox',score_ratio=0)
        self.row['card_judge'].update(answer='mox',verdict='incorrect')
        self.restore()
        self.assertTrue(review_issue(self.row))
