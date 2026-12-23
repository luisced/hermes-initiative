"""No reminder is lost without a word: it is delivered, asked about, or told as unconfirmed."""
from datetime import datetime
from pathlib import Path
import tempfile
import unittest

from initiative.daily import Store
from initiative.panel import _label
from ops.daily_health import problems
from ops.daily_intent import ZONE
from ops.daily_pulse import run
from ops.daily_worker import capture
from ops.private_tick import Entry

NOW = datetime(2026, 12, 21, 21, 0, tzinfo=ZONE).timestamp()  # late, so nothing else has a reason to speak
MORNING = datetime(2026, 12, 22, 8, 1, tzinfo=ZONE).timestamp()


class Silent(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = Store(self.root, 'me')
        self.sent = []

    def say(self, text, reply='', at=NOW, sid='chat'):
        capture(self.store, [Entry(sid, at, text, text, reply, at)], 0)

    def add(self, text, **extra):
        return self.store.ingest(dict(dict(ref=text, kind='reminder', text=text, due=NOW, created=NOW-60), **extra))

    def row(self, key):
        return next(x for x in self.store.items() if x['id'] == key)

    def fire(self, at=NOW, engine='pulse', ok=True, **more):
        def post(sid, body, check):
            self.assertTrue(check())
            self.sent.append(body)
            return ok
        return run(self.root, 'me', engine, at, post, lambda: True, **more)

    def test_a_reminder_without_a_time_is_asked_once(self):
        self.say('Recuérdame más al rato hablarle a mi hermana', 'Listo, anotado.')
        self.assertEqual([self.fire(NOW+n*300) for n in range(3)], ['filed', 'idle', 'idle'])
        self.assertEqual(len(self.sent), 1)
        self.assertIn('No entendí cuándo', self.sent[0])
        self.assertIn('hablarle a mi hermana', self.sent[0])

    def test_a_question_in_the_chat_goes_first(self):
        self.say('Recuérdame más al rato hablarle a mi hermana', '¿A qué hora?')
        self.assertEqual(self.fire(NOW+600), 'idle')
        self.assertEqual(self.fire(NOW+1900), 'filed')

    def test_an_answer_in_the_chat_is_enough(self):
        self.say('Recuérdame más al rato hablarle a mi hermana', '¿A qué hora?')
        self.say('Recuérdame en 5 horas hablarle a mi hermana', 'Listo.', NOW+60)
        self.assertEqual(self.fire(NOW+1900), 'idle')

    def test_an_errand_for_the_assistant_is_not_a_reminder_without_a_time(self):
        self.say('Avísame cuando termine la descarga', 'Claro.')
        self.assertEqual(self.fire(), 'idle')

    def test_what_nobody_confirmed_is_told_and_never_sent_again(self):
        key = self.add('Sacar a Toby')
        self.assertEqual(self.fire(ok=False), 'unconfirmed')
        self.assertEqual([self.fire(NOW+300), self.fire(NOW+600)], ['filed', 'idle'])
        self.assertEqual([x.startswith('Recordatorio · ') for x in self.sent], [True, False])
        self.assertIn('No pude confirmar que te llegara, 21/12 21:00: «Sacar a Toby»', self.sent[1])
        self.assertEqual(self.row(key)['state'], 'uncertain')

    def test_a_series_survives_one_unconfirmed_day(self):
        key = self.add('Tomar agua', repeat=86400)
        self.fire(ok=False)
        self.assertEqual((self.row(key)['state'], self.row(key)['due']), ('open', NOW+86400))
        self.fire(NOW+300)
        self.assertIn('Los siguientes siguen en pie', self.sent[1])
        self.assertEqual(self.fire(NOW+86400), 'filed')
        self.assertTrue(self.sent[2].startswith('Recordatorio · '))
        self.assertIsNone(self.row(key)['missed'])
        self.assertEqual(self.fire(NOW+86700), 'idle')

    def test_one_already_moved_by_the_owner_is_not_told(self):
        key = self.add('Sacar a Toby')
        self.fire(ok=False)
        self.store.ingest(dict(ref='moved', target=key, state='open', due=NOW+7200))
        self.assertEqual(self.fire(NOW+300), 'idle')

    def test_the_brief_tries_once_more_when_the_notice_failed_too(self):
        self.add('Sacar a Toby')
        self.fire(ok=False)
        self.assertEqual(self.fire(NOW+300, ok=False), 'unknown')
        self.assertEqual(self.fire(NOW+600), 'idle')
        self.assertEqual(self.fire(MORNING, 'brief'), 'filed')
        self.assertIn('Sacar a Toby', self.sent[-1])
        self.assertEqual(self.fire(MORNING+86400, 'brief'), 'idle')

    def test_many_at_once_are_one_message(self):
        for n in range(8):
            self.add(f'Asunto {n}', state='clarify', due=None)
        self.assertEqual([self.fire(), self.fire(NOW+300)], ['filed', 'idle'])
        self.assertIn('Y 3 más', self.sent[0])

    def test_notices_respect_quiet_hours_and_pause(self):
        self.add('Pan', state='clarify', due=None)
        (self.root/'quiet-hours').write_text('20:00-22:00')
        self.assertEqual(self.fire(), 'quiet')
        self.assertEqual(self.fire(NOW+3600), 'filed')

    def test_rows_of_another_system_are_left_to_it(self):
        self.add('Pan', state='clarify', due=None, delivery_owner='hyperactive')
        self.assertEqual(self.fire(), 'idle')

    def test_quiet_hours_nobody_understands_do_not_stop_reminders(self):
        for spec in ('22-7', 'noche', '22:00-22:00', '25:00-07:00'):
            with self.subTest(spec=spec):
                (self.root/'quiet-hours').write_text(spec)
                self.add(spec)
                self.assertEqual(self.fire(), 'filed')
                found = [p for p in problems(self.root, self.root, NOW) if p.name == 'quiet']
                self.assertEqual(len(found), 1)

    def test_quiet_hours_told_once_and_only_when_wrong(self):
        noon = NOW-9*3600
        def health(now, budget):
            return [p for p in problems(self.root, self.root, now, budget) if p.name == 'quiet']
        (self.root/'quiet-hours').write_text('22:00-07:00')
        self.assertEqual(self.fire(noon, health=health), 'idle')
        (self.root/'quiet-hours').write_text('22-7')
        self.assertEqual([self.fire(noon+n*300, health=health) for n in range(2)], ['filed', 'idle'])
        self.assertIn('Horas de silencio', self.sent[0])

    def test_the_panel_says_what_is_wrong(self):
        row = dict(kind='reminder', text='Pan', due=None)
        self.assertEqual([_label(dict(row, state=s)) for s in ('clarify', 'uncertain', 'waiting')],
                         ['Pan · falta la hora', 'Pan · entrega sin confirmar', 'Pan'])


if __name__ == '__main__':
    unittest.main()
