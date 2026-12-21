from unittest import TestCase
from core.dual_review import _merge,read_status,_text
from core.review_journal import record,db
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from pathlib import Path

class ReviewTests(TestCase):
    def test_symbols(self):
        self.assertEqual(_text({'transcription':'②④'},{}),_text({'transcription':'② ④'},{}))
    def test_wrong(self):
        for a,b in [('②④','② ④'),('L','C'),('modern buildings','modern')]:
            r,state=_merge(dict(transcription=a,verdict='incorrect'),dict(transcription=b,verdict='incorrect'),{})
            self.assertEqual((r['verdict'],state),('incorrect','resolved'))
    def test_status(self):
        self.assertEqual(read_status(dict(verdict='incorrect',is_blank=True)),'未作答')
        self.assertEqual(read_status(dict(verdict='incorrect',uncertain=True)),'无法识别')
        self.assertEqual(read_status(dict(verdict='needs_review',uncertain=False)),'待核对')
        self.assertEqual(read_status(dict(verdict='needs_review',uncertain=True)),'无法识别')
        self.assertEqual(read_status(dict(verdict='needs_review',is_blank=True)),'待核对')
    def test_local(self):
        with TemporaryDirectory() as d:
            app=SimpleNamespace(project={},local_preferences=SimpleNamespace(path=Path(d)/'prefs'))
            r=dict(id='1',verdict='needs_review')
            run=dict(submission=1)
            record(app,run,[r])
            r.update(verdict='correct')
            record(app,run,[r],'teacher')
            con=db(app)
            try:self.assertEqual(con.execute('select count(*),count(distinct sample) from events').fetchone(),(2,1))
            finally:con.close()

    def test_providers(self):
        from core.stage_models import apply
        from unittest.mock import patch
        app=SimpleNamespace(grading_mode=SimpleNamespace(get=lambda:'precise'),grade_routes={'stage0':'qwen3.8-flash','stage1':'other','stage2':'qwen4-max'})
        c={'_tie_breaker':{}}
        with patch('core.stage_models.profiles',return_value={'other':dict(provider='Other',model='vision',key='independent',url='https://example.org/v1')}):
            c,r=apply(app,c,{},'local')
        self.assertEqual((c['key'],r['key'],c['_tie_breaker']['key']),('local','independent','local'))
        self.assertEqual(c['_tie_breaker']['model'],'qwen4-max')
