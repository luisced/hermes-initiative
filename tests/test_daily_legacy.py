"""Hyperactive history, side-by-side comparison and one reversible hand-over."""
from contextlib import closing
from datetime import datetime, timezone
import json, sqlite3, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
from initiative.daily import Store, identity
from ops.daily_control import command
from ops.daily_legacy import Legacy, operate
from ops.daily_pulse import run

SCHEMA = """
CREATE TABLE cards (
  id INTEGER PRIMARY KEY, goal_id INTEGER REFERENCES goals(id), question TEXT NOT NULL,
  options TEXT NOT NULL DEFAULT '[]', recommended TEXT NOT NULL,
  stakes TEXT NOT NULL DEFAULT 'low' CHECK (stakes IN ('low','money','public','irreversible')),
  action TEXT NOT NULL DEFAULT '{}', status TEXT NOT NULL DEFAULT 'open', due_at TEXT NOT NULL,
  asked_at TEXT, reasked_at TEXT, held_at TEXT, answer TEXT, answered_by TEXT, answered_at TEXT,
  result TEXT, created_at TEXT NOT NULL);
CREATE TABLE commitments (
  id INTEGER PRIMARY KEY, goal_id INTEGER REFERENCES goals(id),
  direction TEXT NOT NULL CHECK (direction IN ('i_owe','they_owe')),
  person_id INTEGER REFERENCES people(id), what TEXT NOT NULL, due_at TEXT,
  status TEXT NOT NULL DEFAULT 'open', created_at TEXT NOT NULL, notified_at TEXT, closed_at TEXT);
CREATE TABLE decisions (
  id INTEGER PRIMARY KEY, goal_id INTEGER REFERENCES goals(id), title TEXT NOT NULL,
  choice TEXT DEFAULT '', rationale TEXT DEFAULT '', review_at TEXT,
  status TEXT NOT NULL DEFAULT 'open', created_at TEXT NOT NULL, notified_at TEXT);
CREATE TABLE followups (
  id INTEGER PRIMARY KEY, goal_id INTEGER REFERENCES goals(id),
  kind TEXT NOT NULL DEFAULT 'followup', text TEXT NOT NULL, due_at TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending', created_at TEXT NOT NULL, sent_at TEXT);
CREATE TABLE goals (
  id INTEGER PRIMARY KEY, parent_id INTEGER REFERENCES goals(id),
  horizon TEXT NOT NULL CHECK (horizon IN ('life','year','quarter','week')),
  title TEXT NOT NULL, why TEXT DEFAULT '', status TEXT NOT NULL DEFAULT 'active',
  created_at TEXT NOT NULL, last_moved_at TEXT NOT NULL, nudged_at TEXT);
CREATE TABLE people (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE, notes TEXT DEFAULT '',
  last_contact_at TEXT);
"""
NOW = datetime(2026, 12, 22, 16, 0, tzinfo=timezone.utc).timestamp()   # 10:00 in Mexico City


def iso(offset=0):
    return datetime.fromtimestamp(NOW+offset, timezone.utc).isoformat()


class Legacies(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.root = self.home/'plugin-data/initiative-conversations'
        self.root.mkdir(parents=True, mode=0o700)
        self.source = self.home/'plugin-data/hyperactive/hyperactive.db'
        self.source.parent.mkdir()
        (self.home/'cron').mkdir()
        with closing(sqlite3.connect(self.source)) as db, db:
            db.executescript(SCHEMA)
        self.sql("INSERT INTO goals(id,horizon,title,why,status,created_at,last_moved_at) VALUES"
                 "(1,'week','Cerrar pendientes','Orden','active',?,?),(2,'week','Inbox','Things','active',?,?)", *[iso(-9e5)]*4)
        self.sql("INSERT INTO people(id,name) VALUES(1,'Marta')")
        self.sql("INSERT INTO commitments(id,goal_id,direction,person_id,what,status,created_at) VALUES(1,1,'i_owe',1,'Mandar fotos','open',?)", iso(-3600))
        self.sql("INSERT INTO decisions(id,goal_id,title,choice,rationale,status,created_at) VALUES(1,2,'Disco','Solo respaldo','Paz','open',?)", iso(-3600))
        self.sql("INSERT INTO followups(id,goal_id,kind,text,due_at,status,created_at,sent_at) VALUES"
                 "(1,1,'reminder','Ya enviado',?,'sent',?,?),(2,1,'followup','Llamar al contador',?,'pending',?,NULL)",
                 iso(-7200), iso(-9000), iso(-7100), iso(600), iso(-3600))
        with closing(sqlite3.connect(self.home/'cron/executions.db')) as db, db:
            db.execute('CREATE TABLE executions(id TEXT, job_id TEXT, status TEXT)')
        self.job(True)
        self.store = Store(self.root, 'me')
        self.legacy = Legacy(self.home, self.root)
        self.sent = []

    def sql(self, query, *args, path=None):
        with closing(sqlite3.connect(path or self.source)) as db, db:
            return db.execute(query, args).fetchall()

    def job(self, enabled):
        (self.home/'cron/jobs.json').write_text(json.dumps(dict(jobs=[
            dict(id='ha', script='hyperactive_pulse.py', enabled=enabled)])))

    def row(self, ref):
        return next(x for x in self.store.items() if x['id'] == identity('ha:'+ref))

    def pulse(self, offset=0, ok=True):
        def post(sid, body, check):
            self.assertTrue(check())
            self.sent.append(body)
            return ok
        return run(self.root, 'me', 'pulse', NOW+offset, post, lambda: True, legacy=self.legacy)

    def original(self):
        return self.sql('SELECT status FROM followups WHERE id=2')[0][0]

    def test_history_arrives_once_and_stays_with_hyperactive(self):
        before = self.source.read_bytes()
        self.assertEqual(self.pulse(), 'idle')
        rows = self.store.items()
        self.pulse(300)
        self.assertEqual(self.store.items(), rows)
        self.assertEqual({x['legacy'] for x in rows}, {'goals:1', 'commitments:1', 'decisions:1', 'followups:1', 'followups:2'})
        self.assertEqual((self.row('followups:1')['state'], self.row('followups:2')['delivery_owner']), ('closed', 'hyperactive'))
        self.assertEqual((self.row('commitments:1')['person'], self.row('commitments:1')['parent']), ('Marta', identity('ha:goals:1')))
        self.assertEqual((self.row('decisions:1')['answer'], self.row('decisions:1')['parent']), ('Solo respaldo', None))
        self.assertEqual(self.source.read_bytes(), before)

    def test_hyperactive_changes_are_followed(self):
        self.pulse()
        self.sql("UPDATE followups SET due_at=? WHERE id=2", iso(9000))
        self.sql("INSERT INTO followups(id,goal_id,kind,text,due_at,status,created_at) VALUES(3,2,'nudge','Nuevo',?,'pending',?)", iso(9000), iso())
        self.pulse(300)
        self.assertEqual((self.row('followups:2')['due'], self.row('followups:3')['delivery_owner']), (NOW+9000, 'hyperactive'))
        self.sql("UPDATE followups SET status='cancelled' WHERE id=2")
        self.pulse(600)
        self.assertEqual(self.row('followups:2')['state'], 'cancelled')

    def test_side_by_side_never_sends_and_reports_both(self):
        self.pulse()
        self.sql("UPDATE followups SET status='sent',sent_at=? WHERE id=2", iso(610))
        self.pulse(700)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.legacy.compare(self.store, NOW), [dict(id=2, due=iso(600), hyperactive=iso(610), initiative=iso(700))])

    def test_marker_alone_or_pause_alone_changes_nothing(self):
        self.job(False)
        self.pulse(700)
        self.job(True)
        (self.root/'takeover').touch()
        self.pulse(1000)
        self.assertEqual((self.sent, self.original()), ([], 'pending'))

    def test_a_running_hyperactive_keeps_its_rows(self):
        self.job(False)
        (self.root/'takeover').touch()
        self.sql("INSERT INTO executions VALUES('x','ha','running')", path=self.home/'cron/executions.db')
        self.pulse(700)
        self.assertEqual((self.sent, self.original()), ([], 'pending'))

    def take(self):
        self.job(False)
        return operate(self.store, self.root, ['take'], NOW)

    def test_take_needs_hyperactive_paused(self):
        with self.assertRaises(ValueError):
            operate(self.store, self.root, ['take'], NOW)
        self.assertFalse((self.root/'takeover').exists())

    def test_handover_sends_once_and_claims_the_original(self):
        self.pulse()
        self.take()
        self.assertEqual(self.pulse(700), 'filed')
        self.pulse(1000)
        self.assertEqual((len(self.sent), self.original()), (1, 'sent'))
        self.assertIn('Llamar al contador', self.sent[0])

    def test_closed_in_hyperactive_is_never_sent(self):
        self.take()
        self.sql("UPDATE followups SET status='cancelled' WHERE id=2")
        self.pulse(700)
        self.assertEqual((self.sent, self.row('followups:2')['state']), ([], 'cancelled'))

    def test_a_change_between_reading_and_claiming_wins(self):
        self.take()
        self.legacy.sync(self.store, NOW+700)
        self.sql("UPDATE followups SET status='cancelled' WHERE id=2")
        self.assertFalse(self.legacy.claim(self.store, self.row('followups:2'), NOW+700))
        self.assertEqual(self.original(), 'cancelled')

    def test_postponed_between_reading_and_claiming_keeps_the_new_date(self):
        self.take()
        self.legacy.sync(self.store, NOW+700)
        self.sql("UPDATE followups SET due_at=?,text='Llamar al notario' WHERE id=2", iso(9000))
        self.assertFalse(self.legacy.claim(self.store, self.row('followups:2'), NOW+700))
        self.assertEqual(self.original(), 'pending')
        self.pulse(1000)
        self.assertEqual((self.sent, self.row('followups:2')['due']), ([], NOW+9000))
        self.pulse(9100)
        self.assertIn('Llamar al notario', self.sent[0])

    def test_a_release_cut_short_sends_nothing_until_it_ends(self):
        self.take()
        self.pulse(700)
        row = self.row('followups:2')
        self.store.ingest(dict(ref='move', target=row['id'], expected=row['version'], state='open', due=NOW+2000))
        with patch('ops.daily_legacy.forget_claims', side_effect=OSError), self.assertRaises(OSError):
            operate(self.store, self.root, ['release'], NOW+800)
        self.assertEqual(self.original(), 'pending')
        self.pulse(2100)
        self.assertEqual(len(self.sent), 1)
        with self.assertRaises(ValueError):
            operate(self.store, self.root, ['take'], NOW+2100)
        # Hyperactive resumed and sent it before the owner finished the release.
        self.sql("UPDATE followups SET status='sent',sent_at=? WHERE id=2", iso(2150))
        operate(self.store, self.root, ['release'], NOW+2200)
        self.pulse(2400)
        self.assertEqual((len(self.sent), self.original(), self.row('followups:2')['delivery_owner']), (1, 'sent', 'hyperactive'))
        self.assertFalse((self.root/'releasing').exists())

    def test_a_release_cut_before_writing_keeps_the_owner_changes(self):
        self.take()
        row = self.row('followups:2')
        self.store.ingest(dict(ref='move', target=row['id'], expected=row['version'], state='open', due=NOW+9000))
        with patch.object(Legacy, 'give_back', side_effect=OSError), self.assertRaises(OSError):
            operate(self.store, self.root, ['release'], NOW+100)
        self.assertEqual(self.pulse(300), 'idle')
        operate(self.store, self.root, ['release'], NOW+400)
        self.assertEqual(self.sql('SELECT status,due_at FROM followups WHERE id=2'), [('pending', iso(9000))])

    def cut(self, where, offset):
        with where, self.assertRaises(OSError):
            operate(self.store, self.root, ['release'], NOW+offset)

    def test_a_release_cut_short_locks_its_rows_and_highlights_none(self):
        for where in (patch.object(Legacy, 'give_back', side_effect=OSError), patch.object(Path, 'unlink', side_effect=OSError),
                      patch('ops.daily_legacy.forget_claims', side_effect=OSError)):
            with self.subTest(where.attribute):
                self.setUp()
                self.take()
                row = self.row('followups:2')
                self.store.ingest(dict(ref='move', target=row['id'], expected=row['version'], state='open', due=NOW+9e5))
                self.cut(where, 100)
                self.assertTrue(all(x['delivery_owner'] for x in self.store.items()))
                self.assertEqual((self.pulse(2*86400), self.sent), ('idle', []))
                operate(self.store, self.root, ['release'], NOW+3*86400)
                self.assertEqual(self.sql('SELECT status,due_at FROM followups WHERE id=2'), [('pending', iso(9e5))])
                self.assertEqual({x['delivery_owner'] for x in self.store.items()}, {'hyperactive'})

    def test_the_operator_cannot_change_a_row_that_is_not_ours(self):
        self.pulse()
        row = self.row('followups:2')
        with self.assertRaisesRegex(ValueError, 'managed by hyperactive'):
            command(self.store, ['close', row['id']])
        self.assertEqual(self.row('followups:2'), row)
        self.take()
        self.assertEqual(command(self.store, ['close', row['id']])['state'], 'closed')

    def test_a_release_cut_before_it_starts_changes_nothing(self):
        self.take()
        self.cut(patch('ops.daily_legacy.os.open', side_effect=OSError), 100)
        self.assertFalse((self.root/'releasing').exists())
        self.assertEqual((self.pulse(700), len(self.sent)), ('filed', 1))

    def test_new_names_go_back_and_the_rest_stays_as_written(self):
        self.sql("UPDATE goals SET title='Cerrar <b>pendientes</b>' WHERE id=1")
        self.take()
        for ref, name in (('followups:2', 'Llamar al notario'), ('commitments:1', 'Mandar video')):
            row = self.row(ref)
            self.store.ingest(dict(ref='name'+ref, target=row['id'], expected=row['version'], text=name))
        operate(self.store, self.root, ['release'], NOW+100)
        self.assertEqual([self.sql(q)[0][0] for q in ('SELECT text FROM followups WHERE id=2', 'SELECT what FROM commitments',
                          'SELECT title FROM goals WHERE id=1')], ['Llamar al notario', 'Mandar video', 'Cerrar <b>pendientes</b>'])
        self.assertEqual((self.row('followups:2')['text'], self.row('followups:2')['due']), ('Llamar al notario', NOW+600))

    def test_a_name_changed_there_after_sending_is_not_undone(self):
        self.take()
        self.pulse(700)
        self.sql("UPDATE followups SET text='Llamar a la notaria' WHERE id=2")
        operate(self.store, self.root, ['release'], NOW+800)
        self.assertEqual((self.sql('SELECT text FROM followups WHERE id=2')[0][0], self.original()), ('Llamar a la notaria', 'sent'))

    def test_a_release_cut_before_the_marker_never_repeats(self):
        self.take()
        self.pulse(700)
        row = self.row('followups:2')
        self.store.ingest(dict(ref='move', target=row['id'], expected=row['version'], state='open', due=NOW+2000))
        with patch.object(Path, 'unlink', side_effect=OSError), self.assertRaises(OSError):
            operate(self.store, self.root, ['release'], NOW+800)
        self.pulse(2100)
        self.assertEqual((len(self.sent), self.original()), (1, 'pending'))
        self.sql("UPDATE followups SET status='sent',sent_at=? WHERE id=2", iso(2150))
        operate(self.store, self.root, ['release'], NOW+2200)
        self.assertEqual(self.original(), 'sent')

    def test_a_crash_after_claiming_still_delivers(self):
        self.take()
        self.legacy.sync(self.store, NOW+700)
        self.assertTrue(self.legacy.claim(self.store, self.row('followups:2'), NOW+700))
        with self.store.db() as db:
            db.execute("UPDATE receipts SET status='claiming' WHERE sid='ha-claim:followups:2'")
        self.assertEqual((self.pulse(1000), len(self.sent), self.pulse(1300)), ('filed', 1, 'idle'))

    def test_new_hyperactive_rows_after_the_handover_are_not_lost(self):
        self.take()
        self.sql("INSERT INTO followups(id,goal_id,kind,text,due_at,status,created_at) VALUES(3,2,'nudge','Creado tarde',?,'pending',?)", iso(650), iso(620))
        self.pulse(700)
        self.assertEqual(len(self.sent), 2)

    def test_pending_work_that_cannot_move_blocks_the_handover(self):
        self.sql("INSERT INTO followups(id,goal_id,kind,text,due_at,status,created_at) VALUES(5,1,'nudge','token: abc123456789',?,'pending',?)", iso(9000), iso())
        with self.assertRaisesRegex(ValueError, 'followups:5'):
            self.take()
        self.assertFalse((self.root/'takeover').exists())

    def test_any_live_row_left_behind_blocks_the_handover(self):
        self.sql("INSERT INTO commitments(id,goal_id,direction,what,due_at,status,created_at) VALUES(7,1,'i_owe','token: abc123456789',?,'open',?)", iso(9000), iso())
        self.sql("INSERT INTO cards(id,goal_id,question,recommended,due_at,created_at) VALUES(8,1,'password: abc123456789','x',?,?)", iso(9000), iso())
        self.sql("INSERT INTO decisions(id,goal_id,title,review_at,created_at) VALUES(9,1,'nip: 482100',?,?)", iso(9000), iso())
        with self.assertRaisesRegex(ValueError, 'commitments:7.*decisions:9.*cards:8'):
            self.take()
        self.assertFalse((self.root/'takeover').exists())

    def test_postponing_after_delivery_sends_again(self):
        self.take()
        self.pulse(700)
        row = self.row('followups:2')
        self.store.ingest(dict(ref='move', target=row['id'], expected=row['version'], state='open', due=NOW+2000))
        self.pulse(2100)
        self.assertEqual(len(self.sent), 2)

    def test_going_back_returns_pending_work_without_repeating(self):
        self.sql("INSERT INTO followups(id,goal_id,kind,text,due_at,status,created_at) VALUES(3,1,'nudge','Mover',?,'pending',?),(4,1,'nudge','Cerrar',?,'pending',?)",
                 iso(5000), iso(), iso(5000), iso())
        self.take()
        self.pulse(700)
        for ref, change in (('followups:3', dict(state='open', due=NOW+9000)), ('followups:4', dict(state='closed', due=None)),
                            ('goals:1', dict(state='closed'))):
            row = self.row(ref)
            self.store.ingest(dict(change, ref='edit'+ref, target=row['id'], expected=row['version']))
        operate(self.store, self.root, ['release'], NOW+800)
        self.job(True)
        self.assertEqual(self.sql('SELECT id,status,due_at FROM followups WHERE id>1 ORDER BY id'),
                         [(2, 'sent', iso(600)), (3, 'pending', iso(9000)), (4, 'cancelled', iso(5000))])
        self.assertEqual(self.sql('SELECT status FROM goals WHERE id=1'), [('done',)])
        self.pulse(9100)
        self.assertEqual((len(self.sent), self.row('followups:3')['delivery_owner']), (1, 'hyperactive'))

    def test_uncertain_delivery_is_not_repeated_by_anyone(self):
        self.take()
        self.pulse(700, ok=False)
        self.pulse(1000)
        self.pulse(1300)
        self.assertEqual((self.original(), self.row('followups:2')['state']), ('sent', 'uncertain'))
        self.assertEqual([x.startswith('Recordatorio · ') for x in self.sent], [True, False])
        self.assertIn('No pude confirmar', self.sent[1])

    def test_broken_source_does_not_stop_own_reminders(self):
        self.store.ingest(dict(ref='own', kind='reminder', actor='owner', text='Pan', due=NOW+600, created=NOW))
        self.source.write_bytes(b'broken')
        self.assertEqual(self.pulse(700), 'filed')
        self.assertIn('Pan', self.sent[0])

    def test_unreadable_schedule_delays_instead_of_dropping(self):
        self.take()
        (self.home/'cron/jobs.json').write_text('{')
        self.pulse(700)
        self.assertEqual((self.sent, self.row('followups:2')['state'], self.original()), ([], 'open', 'pending'))
        self.job(False)
        self.assertEqual(self.pulse(1000), 'filed')

    def test_secrets_and_markup_are_left_in_the_archive(self):
        self.sql("INSERT INTO followups(id,goal_id,kind,text,due_at,status,created_at) VALUES(5,1,'nudge','token: abc123456789',?,'pending',?)", iso(9000), iso())
        self.pulse()
        self.assertNotIn('followups:5', {x['legacy'] for x in self.store.items()})
        self.assertEqual(operate(self.store, self.root, ['status'], NOW)['skipped'], ['followups:5'])

    def test_a_row_the_source_no_longer_shows_is_released_too(self):
        self.take()
        self.sql("UPDATE followups SET text='El NIP es 4821' WHERE id=2")
        self.sql('DELETE FROM commitments WHERE id=1')
        operate(self.store, self.root, ['release'], NOW+100)
        self.assertEqual({x.get('delivery_owner') for x in self.store.items() if x.get('legacy')}, {'hyperactive'})

    def test_a_summary_lists_only_our_own_rows(self):
        self.store.ingest(dict(ref='s', kind='brief', actor='owner', text='Resumen', state='open', due=NOW+100, created=NOW))
        self.store.ingest(dict(ref='own', kind='goal', actor='owner', text='Meta propia', state='open', due=None, created=NOW))
        self.pulse(150)
        self.assertEqual(('Meta propia' in self.sent[0], 'Llamar al contador' in self.sent[0]), (True, False))

    def test_a_secret_split_in_two_fields_is_left_too(self):
        self.sql("INSERT INTO goals(id,title,why,horizon,status,created_at,last_moved_at) VALUES(9,'NIP del banco','4821','week','active',?,?)", iso(), iso())
        self.pulse()
        self.assertNotIn('goals:9', {x['legacy'] for x in self.store.items()})

    def test_a_secret_in_the_recommendation_is_left_too(self):
        self.sql("INSERT INTO cards(id,goal_id,question,recommended,due_at,created_at) VALUES(8,1,'Cual','Mi contraseña es un elefante azul',?,?)",
                 iso(9000), iso())
        self.pulse()
        self.assertNotIn('cards:8', {x['legacy'] for x in self.store.items()})


if __name__ == '__main__':
    unittest.main()
