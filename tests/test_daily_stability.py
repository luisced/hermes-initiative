"""Contract of the scheduler-only release. Never dispatch outside disposable homes."""
from contextlib import closing
from datetime import datetime
import fcntl
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from initiative.daily import Store
from ops import private_tick
from ops.daily_intent import ZONE
from ops.daily_worker import capture
from tests import needs_hermes

SOURCE = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 21, 11, 0, tzinfo=ZONE).timestamp()


def turn(text, at, key, sid='x'):
    return private_tick.Entry(sid, at, text, key, '', at)


class Scheduler(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        for name, value in [('daily-start', '1'), ('enabled', '1'), ('lock', '')]:
            (self.root/name).write_text(value)
            (self.root/name).chmod(0o600)
        self.db = Store(self.root, 'me')

    def test_incomplete_moves_do_not_destroy_a_valid_schedule(self):
        create = turn('Recuérdame a las 13 enviar correo', NOW-7200, 'original')
        capture(self.db, [create], 0)
        original, = self.db.items()
        self.assertEqual(original['due'], NOW+7200)
        for n, order in enumerate(('Pospón enviar correo a una amiga para mañana',
                                   'Pospón enviar correo a dos clientes para mañana',
                                   'Pospón enviar correo a 2 clientes para mañana',
                                   'Pospón enviar correo en una hora y media',
                                   'Pospón enviar correo a una y media',
                                   'Pospón enviar correo a las 12 y media',
                                   'Aplaza '+original['id']+' en una hora y media')):
            with self.subTest(order=order):
                change = turn(order, NOW+n, str(n))
                capture(self.db, [change, change], 0)
                rows = Store(self.root, 'me').items()
                self.assertEqual(next(r for r in rows if r['id']==original['id']), original)
                self.assertEqual(len([r for r in rows if r['kind']=='clarification' and r['text']==order]), 1)
        capture(self.db, [turn('Pospón '+original['id']+' en 3 horas', NOW+10, 'ok')], 0)
        self.assertEqual(next(r['due'] for r in self.db.items() if r['id']==original['id']), NOW+10+3*3600)

    def test_old_clarification_is_not_a_second_obligation(self):
        commands = [turn('Cancela comprar pan', NOW, 'unknown'),
                    turn('Recuérdame en 30 minutos comprar pan', NOW+1, 'new'),
                    turn('Cancela comprar pan', NOW+2, 'cancel')]
        capture(self.db, commands, 0)
        capture(Store(self.root,'me'), commands, 0)
        rows = Store(self.root,'me').items()
        self.assertCountEqual([(x['kind'], x['state'], x['version']) for x in rows],
                              [('clarification','clarify',1), ('reminder','cancelled',2)])

    def test_real_undated_reminder_in_another_chat_still_vetoes(self):
        capture(self.db, [turn('Recuérdame comprar pan', NOW, 'first', 'other'),
                          turn('Recuérdame en 30 minutos comprar pan', NOW+1, 'new'),
                          turn('Cancela comprar pan', NOW+2, 'cancel')], 0)
        self.assertCountEqual([(r['kind'],r['state'])for r in self.db.items()],
                              [('reminder','clarify'),('reminder','open'),('clarification','clarify')])

    def test_a_different_chat_makes_a_name_ambiguous(self):
        capture(self.db, [turn('Recuérdame en 30 minutos comprar pan', NOW, 'a', 'a'),
                          turn('Recuérdame en 40 minutos comprar pan', NOW, 'b', 'b'),
                          turn('Cancela comprar pan', NOW+1, 'c', 'a')], 0)
        self.assertEqual([r['state'] for r in self.db.items()], ['open', 'open', 'clarify'])

    def test_quota_affects_only_optional_proposals_even_on_restart(self):
        marker = self.root/'delivery-2026-12-21'
        marker.write_bytes(b'prior')
        rows = [turn('Recuérdame en 1 minuto tomar agua', NOW, 'a'),
                turn('Recuérdame en 1 minuto comprar pan', NOW, 'b'),
                turn('Cancela un asunto distinto', NOW+1, 'c')]
        sent = []
        def send(sid, body, valid):
            self.assertTrue(valid())
            sent.append(sid)
            return True
        def run(at):
            return private_tick.tick(self.root, self.root/'unused', 'me', 1, lambda: at, self.fail, send)
        with patch.object(private_tick, 'collect', return_value=rows):
            self.assertEqual(run(NOW+10), 'daily-limit')
            self.assertEqual(run(NOW+90), 'filed')
            self.assertEqual(run(NOW+150), 'daily-limit')
        self.assertEqual(len(sent), 2)
        self.assertEqual(len(set(sent)), 2)
        self.assertEqual(marker.read_bytes(), b'prior')
        self.assertEqual([r['state'] for r in Store(self.root,'me').items() if r['kind']=='reminder'], ['waiting','waiting'])

    @needs_hermes
    def test_inbox_same_minute_leaves_room_for_rollback(self):
        from ops.desktop_pilot import post
        from persistence_assembly import open_persistence, profile_scope
        # Never open a profile unless the host path is the fresh fixture.
        home = self.root/'.hermes'
        home.mkdir(mode=0o700)
        with patch.dict(os.environ, HOME=str(self.root), HERMES_HOME=str(home)):
            profile = profile_scope()
            self.assertEqual(profile.profile_dir, home)
            subject = 'Recordatorio · 21/12 12:30'
            titles = set()
            for n in (1, 2):
                sid = f'initiative-same-minute-{n}'
                body = f'{subject}\n\nAviso sintético {n}'
                self.assertTrue(post(profile, sid, 'owner', body, lambda: True))
                with closing(open_persistence(profile)) as db:
                    titles.add(db.sessions.get_title(sid))
                    row, = db.messages.read_transcript(sid)
                    self.assertEqual(row.content, body)
            self.assertEqual(len(titles), 2)
            self.assertNotIn('Initiative · '+subject, titles)

    def test_conflict_rechecks_pause_epoch_and_lock_identity(self):
        from initiative import timebase
        self.assertTrue(hasattr(timebase, 'worker_lock'))
        for scenario in ('released', 'paused', 'replaced', 'epoch', 'revoked'):
            with self.subTest(scenario=scenario), (self.root/'lock').open('a') as held:
                fcntl.flock(held, fcntl.LOCK_EX)
                authorized = [True]
                def finish():
                    if scenario=='paused': (self.root/'stop').touch()
                    if scenario=='epoch': (self.root/'daily-start').write_text('2')
                    if scenario=='revoked': authorized[0] = False
                    if scenario=='replaced':
                        (self.root/'lock').unlink()
                        (self.root/'lock').touch(mode=0o600)
                    fcntl.flock(held, fcntl.LOCK_UN)
                timer = threading.Timer(.22, finish)
                timer.start()
                try:
                    with timebase.worker_lock(self.root, 3, lambda: authorized[0]) as valid:
                        self.assertEqual(valid(), scenario=='released')
                finally:
                    timer.join()
                    (self.root/'stop').unlink(missing_ok=True)
                    (self.root/'daily-start').write_text('1')

    def test_extended_conflict_fails_visibly(self):
        from initiative import timebase
        self.assertTrue(hasattr(timebase, 'worker_lock'))
        with (self.root/'lock').open('a') as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            begin = time.monotonic()
            with self.assertRaises(BlockingIOError):
                with timebase.worker_lock(self.root, .25, lambda: True):
                    self.fail('second writer')
            self.assertLess(time.monotonic()-begin, 1.5)

    def test_wait_budget_and_revocation_guard_before_source(self):
        clock = iter([NOW+120] + [NOW+205]*32)
        with patch.object(private_tick, 'collect', return_value=[turn('Recuérdame en 1 minuto tomar agua', NOW,'a')]):
            self.assertNotEqual(private_tick.tick(self.root, self.root/'unused', 'me', 1, lambda: next(clock),
                                                  self.fail, self.fail, budget=80), 'filed')
        with patch.object(private_tick, 'collect', side_effect=AssertionError('source read after revocation')):
            self.assertEqual(private_tick.tick(self.root, self.root/'unused', 'me', 1, lambda: NOW,
                                               self.fail, self.fail, active=lambda:False), 'paused')

    def test_foreign_or_uncertain_records_cannot_be_rearmed(self):
        for i, state in enumerate(('external', 'uncertain', 'suggested', 'open')):
            key = self.db.ingest(dict(ref='other'+str(i), text='Un asunto pendiente', kind='reminder',
                                      state=state, delivery_owner='another' if state=='open' else None))
            capture(self.db, [turn('Pospón '+key+' en 1 hora', NOW, 'order'+str(i))], 0)
            row = next(r for r in self.db.items() if r['id']==key)
            self.assertEqual((row['state'], row['version']), (state, 1))

    def test_mixed_deadlines_recover_without_masking_or_replaying_unknown(self):
        from ops.daily_worker import cycle
        rows = [turn('Recuérdame en 1 minuto comprar pan', NOW, 'a'),
                turn('Recuérdame en 1 minuto tomar agua', NOW+1, 'b')]
        sent = []
        def send(sid, body, valid):
            sent.append(sid)
            return len(sent) != 1
        self.assertEqual(cycle(self.root,'me',rows,NOW+70,send,lambda:True),'unconfirmed')
        self.assertEqual(len(sent), 2)
        cycle(self.root,'me',rows,NOW+170,self.fail,lambda:True)
        with self.db.db() as db:
            self.assertEqual(dict(db.execute('SELECT sid,status FROM receipts')),
                             {sent[0]:'unknown', sent[1]:'filed'})
        self.assertCountEqual([r['state'] for r in self.db.items()], ['waiting','uncertain'])

    def test_quiet_hours_rechecked_inside_transport(self):
        from ops.daily_pulse import run
        (self.root/'quiet-hours').write_text('12:00-14:00')
        self.db.ingest(dict(ref='one',text='Comprar pan',kind='reminder',due=NOW))
        clock = [NOW]
        checked = []
        def send(sid,body,valid):
            checked.append(valid())
            clock[0] = NOW+3600
            checked.append(valid())
            return False
        run(self.root, 'me','pulse',NOW,send,lambda:True,clock=lambda: clock[0])
        self.assertEqual(checked,[True,False])

    def test_budget_expired_before_capture_is_not_a_silent_success(self):
        with patch.object(private_tick, 'collect', side_effect=AssertionError('stale work')):
            self.assertEqual(private_tick.tick(self.root, self.root/'unused', 'me', 1,
                                               lambda: NOW,self.fail,self.fail,budget=0), 'stale')


if __name__ == '__main__':
    unittest.main()
