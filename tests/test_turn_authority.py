"""Only the gateway's own admission record may prove a turn typed by the owner."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
from types import SimpleNamespace
import unittest

from initiative.turn_authority import correction, human_turn

OWNER = 'uid:1000'
SESSION = 'local-a'
UUID = '0b5f7c1e-6f0e-4d55-9a53-2b8f2a7f3c11'
DESKTOP = dict(client=dict(kind='desktop', name='hermes-desktop'))
MOBILE = dict(client=dict(kind='mobile', name='hermes-mobile-ios'))


class HumanTurn(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)/'state.db'
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("""
            CREATE TABLE sessions(id TEXT PRIMARY KEY, source TEXT, user_id TEXT, chat_type TEXT,
                parent_session_id TEXT, profile_name TEXT);
            CREATE TABLE session_admissions(seq INTEGER PRIMARY KEY, admission_id TEXT UNIQUE,
                request_id TEXT, principal_id TEXT, target_session_id TEXT, payload_json TEXT, status TEXT);
            CREATE TABLE messages(id INTEGER PRIMARY KEY, session_id TEXT, platform_message_id TEXT,
                role TEXT, content TEXT, display_kind TEXT);
            """)

    def session(self, **change):
        row = dict(id=SESSION, source='local', user_id=OWNER, chat_type='dm',
                   parent_session_id=None, profile_name='default') | change
        self.insert('sessions', row)

    def admit(self, payload=None, *, raw=None, **change):
        payload = dict(text='Recuérdame sacar a Toby', surface_v1=DESKTOP) if payload is None else payload
        row = dict(admission_id='adm-1', request_id=UUID, principal_id=OWNER, target_session_id=SESSION,
                   payload_json=json.dumps(payload) if raw is None else raw, status='started') | change
        self.insert('session_admissions', row)

    def insert(self, table, row):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(f"INSERT INTO {table}({','.join(row)}) VALUES({','.join('?'*len(row))})", tuple(row.values()))

    def denied(self, session=SESSION, owner=OWNER, admission='adm-1'):
        with self.assertRaises(PermissionError):
            human_turn(self.path, session, admission, owner)

    def test_only_the_turn_that_makes_the_call(self):
        self.session()
        self.admit(admission_id='adm-1', status='terminal')
        self.admit(admission_id='adm-2')
        self.assertEqual(human_turn(self.path, SESSION, 'adm-2', OWNER).admission, 'adm-2')
        for admission in ('adm-1', 'adm-3', '', None):
            with self.subTest(admission):
                self.denied(admission=admission)

    def test_desktop_turn_of_the_owner(self):
        self.session()
        self.admit()
        turn = human_turn(self.path, SESSION, 'adm-1', OWNER)
        self.assertEqual((turn.session, turn.admission, turn.text), (SESSION, 'adm-1', 'Recuérdame sacar a Toby'))

    def test_mobile_turn_of_the_owner(self):
        self.session()
        self.admit(dict(text='hola', surface_v1=MOBILE))
        self.assertEqual(human_turn(self.path, SESSION, 'adm-1', OWNER).text, 'hola')

    def test_text_is_not_exposed_by_repr(self):
        self.session()
        self.admit()
        self.assertNotIn('Toby', repr(human_turn(self.path, SESSION, 'adm-1', OWNER)))

    def test_automation_is_never_human(self):
        self.session()
        for number, payload in enumerate((
                dict(text='x', local_automation_v1={}),
                dict(text='x', local_automation_v1={}, surface_v1=DESKTOP),
                dict(text='x', local_operator_v1={}, surface_v1=MOBILE),
                dict(text='x', finite=True, surface_v1=DESKTOP),
                dict(text='x', display_v1={}, surface_v1=DESKTOP),
                dict(text='x', hermes_launched=True, surface_v1=DESKTOP),
                dict(text='x'), dict(text='x', surface_v1=None), dict(text='x', surface_v1={}))):
            with self.subTest(number):
                with closing(sqlite3.connect(self.path)) as db, db:
                    db.execute('DELETE FROM session_admissions')
                self.admit(payload)
                self.denied()

    def test_request_must_come_from_a_client(self):
        self.session()
        for request in ('cron:1:2', 'bot:00ff', '["async_delegation","deleg_1"]', '["goal-continuation","a"]', ''):
            with self.subTest(request):
                with closing(sqlite3.connect(self.path)) as db, db:
                    db.execute('DELETE FROM session_admissions')
                self.admit(request_id=request)
                self.denied()

    def test_another_principal(self):
        self.session()
        self.admit(principal_id='uid:0')
        self.denied()

    def test_session_of_another_owner(self):
        self.session(user_id='uid:0')
        self.admit(principal_id='uid:0')
        self.denied()

    def test_only_private_top_level_sessions(self):
        for change in (dict(source='cron'), dict(source='tui'), dict(source='whatsapp'), dict(chat_type='group'),
                       dict(parent_session_id='local-b'), dict(profile_name='other')):
            with self.subTest(change):
                with closing(sqlite3.connect(self.path)) as db, db:
                    db.executescript('DELETE FROM sessions; DELETE FROM session_admissions;')
                self.session(**change)
                self.admit()
                self.denied()

    def test_turn_must_be_running(self):
        self.session()
        for status in ('queued', 'unknown', 'terminal'):
            with self.subTest(status):
                with closing(sqlite3.connect(self.path)) as db, db:
                    db.execute('DELETE FROM session_admissions')
                self.admit(status=status)
                self.denied()

    def test_two_running_turns_are_ambiguous(self):
        self.session()
        self.admit()
        self.admit(admission_id='adm-2', request_id=UUID.replace('0b', '1b'))
        self.denied()

    def test_automation_joined_to_a_human_turn(self):
        self.session()
        self.admit()
        self.admit(dict(text='x', local_automation_v1={}), admission_id='adm-2', request_id='bot:1')
        self.denied()

    def test_malformed_payload(self):
        self.session()
        for raw in ('{', '[]', 'null', '{"text":1,"surface_v1":{"client":{"kind":"desktop"}}}',
                    '{"text":"a","text":"b","surface_v1":{"client":{"kind":"desktop"}}}'):
            with self.subTest(raw):
                with closing(sqlite3.connect(self.path)) as db, db:
                    db.execute('DELETE FROM session_admissions')
                self.admit(raw=raw)
                self.denied()

    def test_unknown_session_or_database(self):
        self.session()
        self.admit()
        self.denied(session='local-z')
        self.denied(session='')
        self.path.unlink()
        self.denied()
        self.assertFalse(self.path.exists())


class Correction(unittest.TestCase):
    """The gateway's own bookkeeping, in the order it changes it."""
    def setUp(self):
        self.agent = SimpleNamespace(_pending_steer=None, _pending_redirect=None, _turn_user_intervened=False)
        self.gateway = SimpleNamespace(
            sessions={SESSION: SimpleNamespace(event_stream=SimpleNamespace(lock=threading.RLock()))},
            adopted={SESSION: (7, self.agent)}, executing={SESSION: 7}, steer_transfers={})

    def state(self):
        return correction(self.gateway, SESSION)

    def test_nothing_was_added(self):
        self.assertEqual(self.state(), '')

    def test_a_queued_message_counts_before_it_reaches_the_agent(self):
        self.gateway.steer_transfers[SESSION] = (7, {'adm-2': False})
        self.assertEqual(self.state(), 'unread')
        self.gateway.steer_transfers[SESSION][1]['adm-2'] = True
        self.agent._pending_steer, self.agent._turn_user_intervened = 'No', True
        self.assertEqual(self.state(), 'unread')
        self.agent._pending_steer = None
        self.assertEqual(self.state(), 'read')

    def test_a_second_correction_is_unread_again(self):
        self.agent._turn_user_intervened = True
        self.assertEqual(self.state(), 'read')
        for slot in ('_pending_steer', '_pending_redirect'):
            setattr(self.agent, slot, 'Mejor no')
            self.assertEqual(self.state(), 'unread')
            setattr(self.agent, slot, None)

    def test_a_transfer_of_an_earlier_turn_is_ignored(self):
        self.gateway.steer_transfers[SESSION] = (6, {'adm-1': False})
        self.assertEqual(self.state(), '')

    def test_not_knowing_counts_as_unread(self):
        self.assertEqual(correction(None, SESSION), 'unread')
        self.assertEqual(correction(self.gateway, 'local-z'), 'unread')
        self.gateway.executing[SESSION] = 8
        self.assertEqual(self.state(), 'unread')
        self.gateway.executing[SESSION] = 7
        del self.agent._pending_steer
        self.assertEqual(self.state(), 'unread')


if __name__ == '__main__':
    unittest.main()
