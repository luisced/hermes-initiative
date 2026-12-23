"""Offline acceptance: genuine Hermes codec, synthetic actors, disposable SQLite."""
import json
from types import SimpleNamespace
import unittest

from ops import private_tick as tick
from tests import test_desktop_context as lab
from tests import needs_hermes


class Channels(unittest.TestCase):
    def setUp(self):
        self.f = lab.Conversations()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.db = self.f.db
        self.db.executescript("""
            ALTER TABLE sessions ADD chat_id TEXT;
            ALTER TABLE sessions ADD thread_id TEXT;
            ALTER TABLE sessions ADD session_key TEXT;
            ALTER TABLE session_admissions ADD request_id TEXT;
        """)

    def native(self, platform, text, at, **flags):
        from gateway.config import Platform
        from gateway.session import SessionSource, build_session_key
        from gateway.platforms.event import MessageEvent
        from gateway.session_envelope import _snapshot_native
        sender = '1234' if platform == 'telegram' else 'friend-demo'
        chat = '1234' if platform == 'telegram' else 'demo-dm'
        mid = str(at)
        src = SessionSource(platform=Platform(platform), user_id=sender, chat_id=chat,
                            chat_type='dm', message_id=mid)
        if platform == 'telegram':
            flags.update(reply_expected=True, user_id=sender)
        event = MessageEvent(source=src, text=text, message_id=mid, **flags)
        store = SimpleNamespace(_generate_session_key=build_session_key)
        # No live authorizer: exercise the persisted format after the adapter boundary.
        payload = _snapshot_native(SimpleNamespace(session_store=store), event, None,
                                   encoded_source=dict(src.to_dict(), is_bot=False))
        route = payload['native_text_v1']['route']
        # Direct gateway callback, no relay; a fictional non-credential connector identity.
        payload['native_text_v1']['provenance'] = dict(transport_home=str(self.f.folder),
            runtime_home=str(self.f.folder), platform=platform, connector='test-'+platform)
        principal = 'messaging:' + json.dumps([None, platform, chat, None, sender], separators=(',', ':'))
        sid = 'in-' + platform
        self.db.execute("""INSERT OR IGNORE INTO sessions(id,source,user_id,profile_name,chat_type,
                          rewind_count,chat_id,session_key) VALUES(?,?,?,'default','dm',0,?,?)""",
                        (sid, platform, sender, chat, route))
        self.db.execute("INSERT INTO session_admissions VALUES(?,?,?,'terminal','completed',?,?)",
                        ('admission-' + sid + mid, sid, principal, json.dumps(payload), mid))
        self.db.execute("INSERT INTO messages VALUES(NULL,?,'user',?,?,?,1,0,0,NULL,NULL,NULL)",
                        (sid, at, mid, text))
        self.db.commit()
        return ('owner', platform, sender, chat, route, 'test-'+platform, None)

    def read(self, *bindings):
        return tick.collect(self.f.path, 'owner', 1500, bindings=bindings)

    @needs_hermes
    def test_multiplex_and_separately_attested_persisted_owner(self):
        from ops.owner_routes import read_bindings
        b=self.native('whatsapp','Necesito abrir la exposición Bruma',1110,metadata={'whatsapp_native_type':'conversation'})
        auth=self.f.folder/'owners.json'
        self.assertEqual(read_bindings(auth,'owner'),())
        self.db.execute("UPDATE sessions SET user_id=chat_id WHERE source='whatsapp'")
        self.db.execute("UPDATE session_admissions SET payload_json=json_set(payload_json,'$.native_text_v1.provenance.transport_profile',null) WHERE request_id='1110'")
        self.db.commit()
        self.assertNotIn(1110,{r.at for r in self.read(b)})
        grant=dict(zip(('owner','platform','sender','chat','route','connector','profile'),b),stored_user=b[3])
        auth.write_text(json.dumps([grant]));auth.chmod(0o600)
        grants=read_bindings(auth,'owner');self.assertIn(1110,{r.at for r in self.read(*grants)})
        with self.assertRaises(ValueError):read_bindings(auth,'foreign')
        auth.chmod(0o644)
        with self.assertRaises(PermissionError):read_bindings(auth,'owner')
        auth.unlink();self.assertEqual(read_bindings(auth,'owner'),())
        self.assertNotIn(1110,{r.at for r in self.read()})

    @needs_hermes
    def test_owner_bound_native_uses_request_not_admission_id(self):
        grant = self.native('telegram', 'Necesito preparar la visita de Bruma.', 1080)
        self.assertNotIn(1080, [row.at for row in tick.collect(self.f.path, 'owner', 1500)])
        self.assertEqual([(row.at, row.text) for row in self.read(grant) if row.sid == 'in-telegram'],
                         [(1080, 'Necesito preparar la visita de Bruma.')])

    @needs_hermes
    def test_no_bots_injected_actors_quoted_messages_or_automation(self):
        grant = self.native('whatsapp', 'Necesito abrir la exposición Bruma', 1110)
        row = self.db.execute("SELECT payload_json FROM session_admissions WHERE request_id='1110'").fetchone()[0]
        self.assertIn(1110, {r.at for r in self.read(grant)})
        for path, value in [
            ('source.is_bot', True), ('source.is_bot', 0), ('source.user_id', 'other'),
            ('source.chat_id', 'other'), ('source.chat_type', 'group'), ('source.profile', 'other'),
            ('source.shared_session', True), ('source.thread_id', '1'), ('source.parent_chat_id', 'team'),
            ('source.message_id', 'other'), ('event.message_id', 'other'), ('route', 'other'),
            ('source.platform', 'telegram'), ('event.user_id', 'other'), ('event.inherit_channel_pin', True),
            ('event.reply_to_text', 'third party'), ('event.reply_to_message_id', '88'),
            ('event.channel_context', 'external'), ('event.metadata', {'whatsapp_from_owner': True}),
            ('event.edit_revision', '2'), ('event.metadata', {'whatsapp_native': {'contact': 'no'}}),
            ('provenance', {'relay': True}), ('provenance.connector', 'other'),
            ('provenance.runtime_home', '/other'), ('provenance.transport_home', '/other'),
            ('provenance.platform', 'signal'), ('provenance.transport_profile', 'another'),
            ('event.reply_expected', False), ('media', [{}]), ('message_type', 'voice'),
            ('automation_v1', True), ('event._goal_round', 2), ('event.allow_gateway_control', False),
        ]:
            with self.subTest(path=path, value=value):
                data = json.loads(row)
                node = data['native_text_v1']
                *prefix, key = path.split('.')
                for k in prefix:
                    node = node[k]
                node[key] = value
                self.db.execute("UPDATE session_admissions SET payload_json=? WHERE request_id='1110'",
                                (json.dumps(data),))
                self.db.commit()
                self.assertNotIn(1110, {r.at for r in self.read(grant)})

    @needs_hermes
    def test_invalid_host_scope_and_tampered_text_do_not_enter_context(self):
        grant = self.native('signal', 'Necesito abrir la exposición Bruma', 1130)
        for table, column, new in [('sessions','chat_type','group'), ('sessions','profile_name','x'),
                                  ('sessions','parent_session_id','other'), ('sessions','rewind_count',1),
                                  ('sessions','user_id','other'), ('sessions','chat_id','wrong'),
                                  ('sessions','session_key','wrong'), ('sessions','thread_id','123'),
                                  ('session_admissions','principal_id','other'),
                                  ('session_admissions','request_id','1140'),
                                  ('messages','content','Pausa Initiative'), ('messages','active',0)]:
            with self.subTest(column=column):
                self.assertIn(1130, {r.at for r in self.read(grant)})
                field = {'sessions':'id', 'session_admissions':'target_session_id', 'messages':'session_id'}[table]
                target = f"{table} WHERE {field}='in-signal'"
                original = self.db.execute(f'SELECT {column} FROM {target}').fetchone()[0]
                update = f"UPDATE {table} SET {column}=? WHERE {field}='in-signal'"
                self.db.execute(update, (new,))
                self.db.commit()
                self.assertNotIn(1130, {r.at for r in self.read(grant)})
                self.db.execute(update, (original,))
                self.db.commit()

    @needs_hermes
    def test_short_closure_in_other_channel_blocks_open_work(self):
        before = self.read()
        self.assertTrue(list(tick.options(before, 1500, self.f.folder)))
        grant = self.native('telegram', 'Ya lo resolví, gracias.', 1210)
        self.assertFalse(list(tick.options(self.read(grant), 1500, self.f.folder)))

    @needs_hermes
    def test_shared_term_is_not_a_cross_project_closure(self):
        grant = self.native('whatsapp', 'Ya lo resolví en el Museo Solar.', 1210)
        options = list(tick.options(self.read(grant), 1500, self.f.folder))
        self.assertIn('here', [x.sid for x, _ in options])

    def test_verified_webapp_is_opt_in_and_pairs_are_exact(self):
        for ts, kind, name in [(1150, 'webapp', 'hermes-webapp'), (1160, 'desktop', 'hermes-webapp')]:
            self.f.text('here', ts, 'Pausa Initiative', extra={'surface_v1':{'client':dict(kind=kind, name=name)}})
        self.assertFalse(tick.paused(self.read(), 1100))
        rows = tick.collect(self.f.path, 'owner', 1500, clients=(('webapp','hermes-webapp'),))
        self.assertEqual([r.at for r in rows if r.at >= 1100], [1150])

    @needs_hermes
    def test_whatsapp_pause_while_pending_blocks_the_real_worker(self):
        grant = self.native('whatsapp', 'Pausa Initiative', 1200)
        self.db.execute("UPDATE session_admissions SET status='started',outcome=NULL WHERE request_id='1200'")
        self.db.commit()
        self.assertTrue(tick.paused(self.read(grant), 1000))
        told = []
        result = tick.tick(self.f.folder, self.f.path, 'owner', 1000, lambda:1500,
                           self.fail, lambda sid, body, current: current() and not told.append(body), bindings=(grant,))
        self.assertEqual((result, told), ('paused', [tick.PAUSED]))
        self.assertTrue((self.f.folder/'stop').is_file())

    @needs_hermes
    def test_midflight_private_reply_prevents_filing(self):
        grant = self.native('telegram', 'Museo Bruma: la visita será corta.', 950)
        def draft(prompt, current):
            self.assertIn('será corta', prompt)
            self.assertTrue(current())
            self.native('telegram', 'Museo Bruma ya quedó.', 1300)
            self.assertFalse(current())
            return 'SILENCIO'
        result = tick.tick(self.f.folder, self.f.path, 'owner', 900, lambda:1500,
                           draft, self.fail, bindings=(grant,))
        self.assertEqual(result, 'stale')

    @needs_hermes
    def test_native_to_disposable_hermes_inbox_with_readback(self):
        self._roundtrip()


    def _roundtrip(self, prior='Para Faro Azul prefiero una entrada silenciosa.'):
        from contextlib import closing
        from gateway.session_inbox import _list
        from persistence_assembly import profile_scope, open_persistence
        from persistence.conversation.sessions import NewSession
        from persistence.conversation.messages import NewMessage
        from ops import desktop_pilot

        grants = (self.native('telegram', prior, 810),
                  self.native('whatsapp', 'Necesito preparar la apertura de Faro Azul mañana.', 1140,
                              metadata={'whatsapp_native_type':'conversation'}))
        home = self.f.folder
        profile = profile_scope('default', home=home)
        self.assertEqual(profile.profile_dir, home)
        with closing(open_persistence(profile)) as store:
            epoch = store.runtime.begin_epoch(instance_id='test-host')
            for _, platform, sender, chat, route, _, _ in grants:
                sid = 'in-' + platform
                request, principal, raw = self.db.execute(
                    'SELECT request_id,principal_id,payload_json FROM session_admissions WHERE target_session_id=?',
                    (sid,)).fetchone()
                data = json.loads(raw)
                store.sessions.create(NewSession(session_id=sid, source=platform, chat_type='dm', chat_id=chat,
                                      session_key=route, user_id=sender, profile_name='default'))
                admitted, created = store.admissions.admit(epoch=epoch, principal_id=principal, session_id=sid,
                                                           request_id=request, payload=data)
                self.assertTrue(created)
                claim = store.admissions.claim(epoch=epoch, session_id=sid)
                store.messages.append(sid, NewMessage('user', data['text'], platform_message_id=request,
                                                      timestamp=float(request)))
                store.admissions.settle(epoch=epoch, admission_id=admitted.admission_id,
                                        generation=claim.generation, outcome='completed')

        def draft(prompt, current):
            self.assertTrue(current())
            self.assertIn('entrada silenciosa', prompt)
            self.assertNotIn('Faro Rojo', prompt)
            self.assertNotIn('test-bank', prompt)
            self.assertIn('apertura de Faro Azul', prompt)
            self.assertNotIn('friend-demo', prompt)
            # Controlled output, not a model or an external delivery.
            return json.dumps(dict(basis=['n0','b0'], gap='apertura', title='La primera luz',
                              body='Apaga las luces un momento. Luego enciende una linterna y pide al público que siga el haz sobre la pared.'))

        def file(sid, body, current):
            return desktop_pilot.post(profile, sid, 'owner', body, current)

        def cycle():
            return tick.tick(self.f.folder, home/'state.db', 'owner', 750, lambda:1500, draft, file, bindings=grants)

        self.assertEqual(cycle(), 'filed')
        self.assertEqual(cycle(), 'daily-limit')
        with closing(open_persistence(profile)) as store:
            item, = _list(store, 10)['items']
            self.assertTrue(item['unread'])
            sid = item['session_id']
            self.assertEqual(store.sessions.get(sid).source, 'initiative')
            self.assertEqual(store.sessions.get(sid).user_id, 'owner')
            from hashlib import sha256
            self.assertEqual(store.sessions.get_title(sid),
                             'Initiative · La primera luz · '+sha256(sid.encode()).hexdigest()[:20])
            msg, = store.messages.read_transcript(sid)
            self.assertTrue(msg.content.endswith('sobre la pared.'))
            for platform in ('whatsapp','telegram'):
                row, = store.messages.read_transcript('in-' + platform)
                self.assertEqual(row.role, 'user')

    @needs_hermes
    def test_same_owner_two_clients_yield_one_canonical_candidate(self):
        question = 'Necesito preparar la presentación de Nenúfar mañana.'
        self.f.text('here', 1090, question)
        self.f.text('here', 1092, 'Público de diez personas.', assistant=True)
        grant = self.native('telegram', question, 1120)
        choices = [(x, p) for x,p in tick.options(self.read(grant), 1500, self.f.folder) if x.text == question]
        self.assertEqual(len(choices), 1)
        x, packet = choices[0]
        self.assertEqual(x.sid, 'in-telegram')
        self.assertEqual(packet.prompt().count(question), 1)
        self.assertIn('Público de diez', packet.prompt())
        self.assertTrue(tick.reserve(self.f.folder, x))
        self.assertFalse(any(y.text == question for y,_ in tick.options(self.read(grant), 1500, self.f.folder)))

    def test_minimize_background_without_leaking_unrelated_prior_same_chat(self):
        self.f.text('here', 870, 'Anota que el ensayo de teatro queda para el viernes.')
        self.f.text('here', 871, 'Queda en el teatro de la esquina.', assistant=True)
        self.f.text('live', 945, 'Museo Bruma: el grupo necesita acceso por rampa.')
        self.f.text('older', 875, 'Museo Bruma: el grupo necesita acceso por rampa.')
        rows = self.read()
        packet = next(p for x,p in tick.options(rows, 1500, self.f.folder) if x.sid == 'here')
        self.assertNotIn('teatro', packet.prompt())
        self.assertEqual(packet.prompt().count('acceso por rampa'), 1)
        self.assertIn('Cartel de bienvenida', packet.prompt())

    def test_context_pressure_keeps_latest_correction_and_complete_request(self):
        for i in range(8):
            self.f.text('older', 815+i*2, f'Bruma: pauta {i} ' + 'La visita por el corredor central. '*38)
            self.f.text('older', 816+i*2, 'La guía estará junto a la puerta. '*62, assistant=True)
        self.f.text('live', 997, 'Corrección en Bruma: entramos por la puerta sur.')
        rows = self.read()
        choices = [(x,p) for x,p in tick.options(rows, 1500, self.f.folder) if x.sid == 'here']
        self.assertTrue(choices)
        x,p = choices[0]
        self.assertEqual(json.loads(p.prompt())['new'][0]['text'], x.text)
        self.assertIn('puerta sur', p.prompt())
        self.assertLessEqual(len(p.prompt()), 9000)

    @needs_hermes
    def test_transport_matrix_admits_only_exact_operator_bound_routes(self):
        from ops.owner_routes import NATIVE
        expected = {'telegram','whatsapp','whatsapp_cloud','signal','discord','slack',
                    'matrix','mattermost','bluebubbles','sms'}
        self.assertEqual(set(NATIVE), expected)
        grants = [self.native(name, 'Necesito preparar el encuentro del puerto.', 1100+i)
                  for i,name in enumerate(sorted(expected))]
        rows = self.read(*grants)
        self.assertEqual({r.sid for r in rows if r.at >= 1100}, {'in-'+name for name in expected})
        self.assertFalse([r for r in self.read() if r.at >= 1100])
        # Removing one grant really removes that platform, even with colliding sender IDs.
        self.assertNotIn('in-'+grants[0][1], {r.sid for r in self.read(*grants[1:])})
        for field, value in [(0,'elsewhere'),(1,'webhook'),(2,'*'),(3,''),(5,'*'),(6,'other')]:
            bad = list(grants[0])
            bad[field] = value
            with self.assertRaises(ValueError):
                self.read(tuple(bad))

    @needs_hermes
    def test_host_identity_revoked_before_model_finishes(self):
        grant = self.native('whatsapp', 'Bruma: quiero evitar cualquier tecnicismo.', 980)
        def revoke(prompt,current):
            self.assertIn('tecnicismo', prompt)
            self.db.execute("UPDATE sessions SET user_id='different' WHERE id='in-whatsapp'")
            self.db.commit()
            self.assertFalse(current())
            return 'SILENCIO'
        self.assertEqual(tick.tick(self.f.folder, self.f.path, 'owner', 800, lambda:1500,
                                   revoke, self.fail, bindings=(grant,)), 'stale')

    @needs_hermes
    def test_private_proposal_is_not_same_as_confirmed_delivery(self):
        grant = self.native('telegram', 'Bruma: entrada libre para niños.', 940)
        def draft(prompt,current):
            self.assertTrue(current())
            return json.dumps(dict(basis=['n0','b0'],gap='Una pregunta',title='La luz de entrada',
                                   body='Coloca un prisma junto a la ventana. Pide al grupo que busque el color más tenue en la pared.'))
        results = []
        def failed(sid,body,current):
            results.append((sid, current()))
            return False
        def cycle():
            return tick.tick(self.f.folder, self.f.path, 'owner', 800, lambda:1500, draft, failed, bindings=(grant,))
        self.assertEqual(cycle(), 'unconfirmed')
        self.assertEqual(cycle(), 'daily-limit')
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0][1])

    @needs_hermes
    def test_an_older_shared_project_correction_is_not_a_new_request(self):
        grant = self.native('telegram', 'Cambio de planes en Bruma: mañana necesito que no prepares la apertura.', 1160)
        choices = list(tick.options(self.read(grant), 1500, self.f.folder))
        self.assertFalse(any(x.sid in ('in-telegram','here') for x,_ in choices))

    @needs_hermes
    def test_unknown_event_with_same_literal_id_cannot_produce_context(self):
        grant = self.native('telegram', 'Necesito preparar una charla de Bruma.', 1150)
        self.assertIn(1150, {r.at for r in self.read(grant)})
        self.db.execute("UPDATE session_admissions SET payload_json=substr(payload_json,1,length(payload_json)-1)||? WHERE request_id='1150'",
                        (',"text":"second value"}',))
        self.db.commit()
        self.assertNotIn(1150, {r.at for r in self.read(grant)})