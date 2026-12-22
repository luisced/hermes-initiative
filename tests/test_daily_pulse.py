import tempfile, unittest
from pathlib import Path
from datetime import datetime
from initiative.daily import Store
from ops.daily_intent import ZONE

class Engines(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name); self.db=Store(self.root,'me')
        self.now=datetime(2026,12,21,8,0,tzinfo=ZONE).timestamp()
        self.sent=[]
    def fire(self,engine,offset=0):
        from ops.daily_pulse import run
        def post(sid,body,check):
            self.assertTrue(check());self.sent.append((sid,body));return True
        return run(self.root,'me',engine,self.now+offset,post,lambda:True)
    def add(self,k,t,age=4,due=None,**kw):
        return self.db.ingest(dict(ref=t,kind=k,text=t,created=self.now-age*86400,due=due,**kw))
    def test_empty(self):
        for e in ['pulse','brief']: self.assertEqual(self.fire(e),'idle')
    def test_priority(self):
        self.add('goal','Meta vieja');self.add('goal','Meta reciente',0)
        self.add('card','Elegir material');self.add('commitment','Revisar envío')
        self.add('decision','Revisar presupuesto',due=self.now+3600)
        self.assertEqual(self.fire('brief',-1),'outside')
        self.assertEqual(self.fire('brief'),'filed');self.fire('brief',300)
        self.assertEqual(len(self.sent),1);body=self.sent[0][1]
        for text in ['Elegir material','Revisar envío','Revisar presupuesto','Meta vieja']:self.assertIn(text,body)
        self.assertNotIn('Meta reciente',body)
        self.assertEqual(self.fire('pulse',300),'idle')
    def test_due(self):
        self.add('reminder','Pan',due=self.now);self.add('review','Revisar',due=self.now-1)
        self.fire('pulse');self.fire('pulse',300);self.fire('brief',310)
        self.assertEqual(len(self.sent),2)
    def test_hold(self):
        self.add('goal','Meta');(self.root/'quiet-hours').write_text('22:00-09:00')
        self.assertEqual(self.fire('brief'),'quiet');self.fire('brief',3600)
        (self.root/'stop').touch();self.assertEqual(self.fire('pulse',86400),'paused')
        self.assertEqual(len(self.sent),1)
    def test_closed(self):
        key=self.add('card','Escoger')
        self.db.ingest(dict(target=key,ref='answer',state='closed'))
        self.add('goal','Idea',state='suggested');self.assertEqual(self.fire('brief'),'idle')
    def test_no_auto_decisions(self):
        self.add('card','¿Comprar?');self.fire('pulse',4*3600);self.fire('pulse',5*3600)
        self.assertEqual(len(self.sent),1);self.assertEqual(self.db.items()[0]['state'],'open')
    def test_unknown(self):
        from ops.daily_pulse import run
        self.add('card','¿Enviar?')
        def fail(*args):raise TimeoutError()
        with self.assertRaises(TimeoutError):run(self.root,'me','brief',self.now,fail,lambda:True)
        self.fire('brief',300);self.fire('pulse',4*3600);self.assertFalse(self.sent)
