"""Private pilot: independent, synthetic Desktop conversations only."""
from contextlib import closing
from importlib.util import find_spec
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest


class Conversations(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name).resolve()
        self.path = self.folder / 'source.db'
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.executescript("""
        CREATE TABLE sessions(id TEXT PRIMARY KEY, source, user_id, profile_name, chat_type,
          parent_session_id, rewind_count, ended_at, model_config, title);
        CREATE TABLE messages(id INTEGER PRIMARY KEY, session_id, role, timestamp, platform_message_id,
          content, active, compacted, _compressed_summary, display_kind, tool_calls, finish_reason);
        CREATE TABLE session_admissions(admission_id PRIMARY KEY, target_session_id, principal_id,
          status, outcome, payload_json);
        """)
        for sid, end in [('here',None),('live',None),('older',780),('else',None)]:
            self.db.execute("INSERT INTO sessions VALUES(?,'local','owner','default','dm',NULL,0,?,NULL,NULL)", (sid,end))
        self.text('older',700,'Necesito ideas para la exposición de Museo Bruma.')
        self.text('older',701,'Ya tienes tres nombres de salas: Agua, Viento y Raíz.',assistant=True)
        self.text('live',910,'Museo Bruma: me cuesta abrir la visita sin abrumar a los niños.')
        self.text('else',930,'Mañana presento en Museo Solar. El mural es rojo.')
        self.text('here',1010,'Mañana presento la exposición del Museo Bruma ante un grupo de niños.')
        self.previous='Museo Bruma · Cartel de bienvenida\n\nRecorre nuestras salas, descubre los sonidos del bosque y comparte lo que escuchaste.'
        self.piece('initiative-known',820,self.previous)
        self.assertIsNotNone(find_spec('ops.desktop_context'),'missing context retrieval before drafting')
        from ops import desktop_context as c
        self.ctx=c

    def text(self,sid,ts,line,*,assistant=False,client='desktop',status='terminal',extra=None):
        role='assistant' if assistant else 'user'
        key=f'{sid}:{ts}'
        payload=dict(text=line,surface_v1={'client':dict(kind=client,name='hermes-desktop')})
        payload.update(extra or {})
        if not assistant:
            self.db.execute('INSERT INTO session_admissions(admission_id,target_session_id,principal_id,status,outcome,payload_json) VALUES(?,?,?,? ,?,?)',
                            (key,sid,'owner',status,'completed',json.dumps(payload)))
        self.db.execute('INSERT INTO messages VALUES(NULL,?,?,?,?,?,1,0,0,NULL,NULL,?)',
                        (sid,role,ts,None if assistant else key,line,'stop' if assistant else None))
        self.db.commit()

    def piece(self,sid,ts,body):
        marker=dict(job_id=sid,job_name='Initiative · Prueba privada',preview=' '.join(body.split())[:280],delivered_at=ts+1)
        self.db.execute("INSERT INTO sessions VALUES(?,'desktop','owner','default','dm',NULL,0,?,?,NULL)",
                        (sid,ts+1,json.dumps({'cron_inbox':marker})))
        self.text(sid,ts,body,assistant=True)


    def native(self, now):
        """Project our frozen fictional inputs into the installed host's disposable store."""
        from persistence_assembly import profile_scope, open_persistence
        from dataclasses import replace
        from hashlib import sha256
        dst=profile_scope('default',home=self.folder)
        self.assertEqual(dst.profile_dir,self.folder)
        with closing(open_persistence(dst)) as store:
            self.assertIsNone(store.sessions.get('here'))
        shift=now-1020
        self.db.row_factory=sqlite3.Row
        with closing(sqlite3.connect(self.folder/'state.db')) as db,db:
            for s in self.db.execute('SELECT * FROM sessions'):
                marker=json.loads(s['model_config'] or '{}')
                if marker:marker['cron_inbox']['delivered_at']+=shift
                db.execute("""INSERT INTO sessions(id,source,user_id,profile_name,chat_type,started_at,ended_at,model_config)
                            VALUES(?,?,?,?,?,?,?,?)""",(s['id'],s['source'],'owner','default','dm',shift+500,
                            s['ended_at']+shift if s['ended_at'] else None,json.dumps(marker)))
            for m in self.db.execute('SELECT * FROM messages'):
                db.execute('INSERT INTO messages(session_id,role,timestamp,platform_message_id,content,finish_reason) VALUES(?,?,?,?,?,?)',
                           (m['session_id'],m['role'],m['timestamp']+shift,m['platform_message_id'],m['content'],m['finish_reason']))
            for a in self.db.execute('SELECT * FROM session_admissions'):
                db.execute("""INSERT INTO session_admissions(admission_id,request_id,principal_id,target_session_id,
                              lineage_json,payload_json,payload_digest,intent,status,outcome)
                              VALUES(?,?,?,?,?,?,?,'queue','terminal','completed')""",
                           (a['admission_id'],a['admission_id'],'owner',a['target_session_id'],'{}',a['payload_json'],
                            sha256(a['payload_json'].encode()).hexdigest()))
        return dst,replace(self.scope,since=500+shift,start=1000+shift,until=1200+shift)


    def test_unknown_memory_bank_or_routing_is_rejected_before_access(self):
        from ops import desktop_pilot as pilot
        self.assertTrue(hasattr(pilot,'memory_config'),'no Hindsight adapter')
        for cfg in ({'bank_id':'other'}, {'bank_id':'fiction','recall_tags':['private']},
                    {'bank_id':'fiction','chats':[{}]}, {'bank_id':'fiction','recall_disabled':True}):
            with self.assertRaises(PermissionError):
                pilot.memory_config(dict(mode='local_external',api_url='http://localhost',**cfg),'fiction')

    def test_provider_never_gets_a_revoked_prompt(self):
        from ops import desktop_pilot as pilot
        self.assertTrue(hasattr(pilot,'generate'),'no contextual model adapter')
        with self.assertRaises(PermissionError):pilot.generate(None,'{}',lambda:False)


