import unittest, tempfile
from pathlib import Path
from importlib.util import find_spec
class Daily3(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(find_spec('ops.daily_worker'),'ops.daily_worker not implemented')
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
    def test_recovery(self):
        from ops.daily_worker import cycle
        from ops.private_tick import Entry
        from initiative.daily import Store
        now=1797804180
        rows=[Entry(str(i),now,'Recuérdame en 1 minuto comprar pan '+str(i),str(i),'',now) for i in range(3)]
        rows.append(Entry('1',now+1,'Hoy sale el sol','s','',now+1))
        posted=[]
        def send(sid,body,valid):
            posted.append(sid)
            return len(posted)!=3
        def step(at,active=True):return cycle(self.root,'me',rows,at,send,lambda:active)
        step(now+10); step(now+80,False)
        self.assertFalse(posted)
        for i in range(5): step(now+100+i)
        self.assertEqual(len(set(posted)),3)
        self.assertEqual(len(posted),3)
        store=Store(self.root,'me')
        self.assertEqual(sum(x['state']=='waiting' for x in store.items()),2)
        self.assertEqual(sum(x['state']=='uncertain' for x in store.items()),1)
        key=store.items()[0]['id']
        rows.append(Entry('other',now+200,'Cierra '+key,'z','',now+200))
        step(now+210)
        self.assertEqual(next(x['state'] for x in store.items() if x['id']==key),'closed')
    def test_cancel(self):
        from ops.daily_worker import cycle
        from ops.private_tick import Entry
        from initiative.daily import Store
        rows=[Entry('a',100,'Recuérdame en 1 minuto comprar pan','a','',100),Entry('a',120,'Cancela comprar pan','b','',120)]
        cycle(self.root,'me',rows,200,self.fail,lambda:True)
        self.assertFalse(Store(self.root,'me').list_open())
    def test_model_shadow(self):
        from ops import daily_worker as w
        from ops.private_tick import Entry
        from initiative.daily import Store
        self.assertTrue(hasattr(w,'shadow'))
        rows=[Entry('a',100,'Este viernes entrego el mapa del jardín','a','',100)]
        store=Store(self.root,'me')
        w.shadow(store,rows,10,lambda data:'[{"index":0,"kind":"commitment"}]',lambda:True)
        self.assertEqual(store.items()[0]['state'],'suggested')
        self.assertIsNone(store.items()[0]['due'])
        w.shadow(store,rows,10,self.fail,lambda:True)
        self.assertEqual(len(store.items()),1)
    def test_ambiguous_veto(self):
        from ops.daily_worker import cycle
        from ops.private_tick import Entry
        rows=[Entry('a',100,'Recuérdame en 1 minuto comprar pan','a','',100),Entry('a',120,'No me recuerdes eso','b','',120)]
        cycle(self.root,'me',rows,200,self.fail,lambda:True)
    def test_interrupted(self):
        from ops.daily_worker import cycle
        from ops.private_tick import Entry
        from initiative.daily import Store
        rows=[Entry('a',100,'Recuérdame en 1 minuto comprar pan','a','',100)]
        def interrupt(*args): raise TimeoutError()
        with self.assertRaises(TimeoutError):cycle(self.root,'me',rows,200,interrupt,lambda:True)
        cycle(self.root,'me',rows,300,self.fail,lambda:True)
        self.assertEqual(Store(self.root,'me').items()[0]['state'],'uncertain')
    def test_no_optional_duplicate(self):
        from ops.private_tick import options,Entry
        (self.root/'daily-start').write_text('1')
        rows=[Entry('x',100,'Recuérdame mañana a las nueve preparar la presentación','a','Ya quedó registrado',110)]
        self.assertFalse(list(options(rows,500,self.root)))
    def test_quiet_window(self):
        from ops.daily_worker import cycle
        from ops.private_tick import Entry
        (self.root/'quiet-hours').write_text('22:00-07:00')
        rows=[Entry('a',100,'Recuérdame en 1 minuto comprar pan','a','',100)]
        seen=[]
        def send(*args): seen.append(1);return True
        cycle(self.root,'me',rows,18000,send,lambda:True)
        self.assertFalse(seen)
        cycle(self.root,'me',rows,50000,send,lambda:True)
        self.assertEqual(len(seen),1)
    def test_parallel_chats_and_late_capture(self):
        from ops.daily_worker import cycle
        from ops.private_tick import Entry
        rows=[Entry('a',100,'Recuérdame en 1 minuto comprar pan','a','',100),Entry('other',125,'Ya lo hice','b','',125),Entry('c',130,'','c','',130,'pending')]
        seen=[]
        def send(*args): seen.append(1);return True
        cycle(self.root,'me',rows,400000,send,lambda:True)
        self.assertEqual(len(seen),1)
    def test_cancel_does_not_cross_projects(self):
        from ops.daily_worker import cycle
        from ops.private_tick import Entry
        from initiative.daily import Store
        rows=[Entry('a',100,'Recuérdame en 1 minuto comprar pan','a','',100),Entry('other',120,'Ya terminé comprar pan','b','',120)]
        cycle(self.root,'me',rows,140,self.fail,lambda:True)
        self.assertEqual(Store(self.root,'me').items()[0]['state'],'open')
    def test_held_is_not_closure(self):
        from ops.daily_worker import cycle
        from ops.private_tick import Entry
        from initiative.daily import Store
        rows=[Entry('a',100,'Recuérdame en 1 minuto comprar pan','a','',100),Entry('a',120,'Cancela eso','b','',120)]
        cycle(self.root,'me',rows,140,self.fail,lambda:True)
        self.assertEqual(Store(self.root,'me').items()[0]['state'],'held')
    def test_pause_during_post(self):
        from ops.daily_worker import cycle
        from ops.private_tick import Entry
        rows=[Entry('a',100,'Recuérdame en 1 minuto comprar pan','a','',100)]
        def send(sid,body,valid):
            (self.root/'stop').touch()
            self.assertFalse(valid())
            return False
        self.assertEqual(cycle(self.root,'me',rows,200,send,lambda:True),'unconfirmed')
