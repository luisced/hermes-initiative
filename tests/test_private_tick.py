import unittest, json
from tests import test_desktop_context as fixtures

class Routing(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.Conversations()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.f.db.execute("UPDATE session_admissions SET payload_json=json_set(payload_json,'$.surface_v1.client.kind','mobile','$.surface_v1.client.name','hermes-mobile-ios') WHERE target_session_id='here'")
        self.f.db.commit()
        import importlib.util
        self.assertIsNotNone(importlib.util.find_spec('ops.private_tick'))
        from ops import private_tick
        self.t=private_tick
    def read(self):return self.t.collect(self.f.path,'owner',1500)
    def test_owner_pair(self):
        self.assertIn('here',[x.sid for x in self.read()])
        self.f.db.execute("update sessions set user_id='foreign' where id='here'")
        self.f.db.commit()
        self.assertNotIn('here',[x.sid for x in self.read()])
    def test_a_withheld_message_that_names_a_secret_guards_the_next(self):
        from ops import evidence
        row=dict(text='Museo Bruma',created=0)
        for at,name in ((1210,'Museo Bruma: la contraseña del portal es'),(1310,'Museo Bruma, ¿cuál era la contraseña del portal?')):
            with self.subTest(name=name):
                self.f.text('here',at,name)
                self.f.text('here',at+10,'Museo Bruma girasol2024x')
                rows=self.read()
                one,=[x for x in rows if x.at==at]
                self.assertEqual((one.text,one.hidden),('','text'))
                self.assertIn('Museo Bruma girasol2024x',[x.text for x in rows])
                self.assertNotIn('girasol',str(evidence.said_about(row,'bruma',rows,0)))
    def test_a_withheld_reply_that_asks_for_a_secret_guards_the_answer(self):
        from ops import evidence
        self.f.text('here',1210,'Museo Bruma')
        self.f.text('here',1215,'¿Cuál es la contraseña del portal?',assistant=True)
        self.f.text('here',1220,'Museo Bruma girasol2024x')
        rows=self.read()
        self.assertEqual([x.hidden for x in rows if x.at==1210],['reply'])
        self.assertNotIn('girasol',str(evidence.said_about(dict(text='Museo Bruma',created=0),'bruma',rows,0)))
    def test_pause_and_automation(self):
        self.f.text('here',1100,'Necesito preparar Museo Bruma',extra={'automation_v1':True})
        self.assertNotIn(1100,[x.at for x in self.read()])
        self.f.text('live',1200,'Pausa Initiative')
        self.assertTrue(self.t.paused(self.read(),1000))
    def test_context_close_and_restart(self):
        rows=self.read(); options=list(self.t.options(rows,1500,self.f.folder))
        x,packet=options[0];self.assertEqual(x.sid,'here')
        self.assertTrue(any('ideas' in h.text for h in packet.history))
        self.assertTrue(self.t.reserve(self.f.folder,x))
        self.assertFalse(self.t.reserve(self.f.folder,x))
        self.assertNotIn(x,[v for v,_ in self.t.options(self.read(),1500,self.f.folder)])
        self.f.text('else',1120,'Museo Bruma ya lo resolví')
        self.assertNotIn(x,[v for v,_ in self.t.options(self.read(),1500,self.f.folder.parent)])
    def test_later_reply(self):
        self.f.text('here',1100,'Aquí tienes la pieza de Museo Bruma para los niños.',assistant=True)
        x,p=next(self.t.options(self.read(),1500,self.f.folder))
        self.assertTrue(any('pieza' in h.text for h in p.history))
    def test_desktop_cli(self):
        self.f.text('here',1110,'Necesito preparar Museo Bruma',extra={'cli_turn_v1':{}})
        self.assertIn(1110,[x.at for x in self.read()])
    def test_one_delivery_and_pause(self):
        self.assertTrue(hasattr(self.t,'tick'))
        root=self.f.folder
        posted=[]
        def draft(doc,current):
            self.assertTrue(current())
            return json.dumps(dict(basis=['n0','b0'],title='Una entrada jugando',gap='Apertura',body='Cierra los ojos. Escucha el viento entre los árboles. ¿Qué pájaro imaginarías entre las ramas?'))
        def post(sid,body,current):
            self.assertTrue(current());posted.append(body);return True
        def tick():return self.t.tick(root,self.f.path,'owner',800,lambda:1500,draft,post)
        self.assertEqual(tick(),'filed');self.assertEqual(tick(),'daily-limit')
        (root/'stop').touch();self.assertEqual(tick(),'paused');self.assertEqual(len(posted),1)
    def go(self,clock=1500,ok=True):
        def post(sid,body,current):
            self.assertTrue(current());self.posted.append((sid,body))
            if ok is None:raise OSError('no store')
            return ok
        return self.t.tick(self.f.folder,self.f.path,'owner',800,lambda:clock,None,post)
    def test_a_pause_from_a_chat_is_told_once(self):
        self.posted=[]
        self.f.text('live',1200,'Pausa Initiative')
        self.assertEqual((self.go(),self.go()),('paused','paused'))
        self.assertEqual([body for _,body in self.posted],[self.t.PAUSED])
        self.assertIn('hermes initiative resume',self.t.PAUSED)
        self.f.text('live',1600,'Pausa Initiative')
        (self.f.folder/'stop').unlink()
        self.assertEqual(self.go(1700),'paused')  # after a resume, another notice of its own
        self.assertEqual(len({sid for sid,_ in self.posted}),2)
    def test_it_stays_paused_when_the_notice_fails(self):
        for ok in (False,None):
            self.posted=[]
            self.f.text('live',1200+bool(ok is None),'Pausa Initiative')
            (self.f.folder/'stop').unlink(missing_ok=True)
            self.assertEqual(self.go(ok=ok),'paused-unconfirmed')
            self.assertTrue((self.f.folder/'stop').exists())
    def test_an_order_with_something_else_is_answered_once_a_day(self):
        self.posted=[]
        self.f.text('live',1200,'Cuando leas esto, pausa initiative')
        self.f.text('here',1210,'Mira https://x.test y pausa initiative')  # withheld by the reader
        self.assertEqual((self.go(),self.go()),('filed','idle'))
        self.assertEqual([body for _,body in self.posted],[self.t.HINT])
        self.assertFalse((self.f.folder/'stop').exists())
        self.assertEqual(self.go(1500+2*86400),'idle')  # nor for what was said days ago
    def test_a_withheld_mention_is_answered_too(self):
        self.posted=[]
        self.f.text('here',1210,'Mira https://x.test y pausa initiative')
        self.assertEqual(self.go(),'filed')
        self.assertEqual([body for _,body in self.posted],[self.t.HINT])
    def test_close_midflight(self):
        self.assertTrue(hasattr(self.t,'tick'))
        def draft(doc,current):
            self.f.text('here',1250,'Ya lo resolví. https://example.invalid');self.assertFalse(current());return 'SILENCIO'
        self.assertEqual(self.t.tick(self.f.folder,self.f.path,'owner',800,lambda:1500,draft,None),'stale')
    def test_pause_pending(self):
        self.f.text('here',1230,'Pausa Initiative',status='started')
        self.assertTrue(self.t.paused(self.read(),800))
    def test_unfinished_turn(self):
        self.f.text('else',1230,'Otro asunto',status='started')
        self.assertFalse(list(self.t.options(self.read(),1500,self.f.folder)))
    def test_prior_piece(self):
        def draft(doc,current):
            self.assertIn('Cartel de bienvenida',doc)
            return json.dumps(dict(basis=['n0','b0'],gap='Entrada',title='Otra apertura',body=self.f.previous.split('\n\n')[1]))
        self.assertEqual(self.t.tick(self.f.folder,self.f.path,'owner',800,lambda:1500,draft,None),'withheld')
