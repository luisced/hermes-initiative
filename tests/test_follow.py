"""A matter is followed until the owner closes it, without insisting and without hiding why."""
from datetime import datetime
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from initiative import follow, settings
from initiative.daily import Store
from initiative.goals_prompt import render
from initiative.panel import Panel
from ops.daily_intent import ZONE
from ops.daily_pulse import run

DAY = 86400


def at(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=ZONE).timestamp()


class Follow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)/'plugin-data/initiative-conversations'
        self.root.mkdir(parents=True, mode=0o700)
        for name in ('enabled', 'daily-start', 'lock'):
            (self.root/name).touch(mode=0o600)
        self.store, self.sent, self.now = Store(self.root, 'me'), [], at(1, 9)
        self.taps, self.buttons = [], []
        self.panel = Panel(tmp.name, 'me', self.ask, lambda: True, clock=lambda: self.now, wait=0)

    def ask(self, question, choices):
        self.buttons = [c['label'] for c in choices]
        tap = self.taps.pop(0) if self.taps else None
        return next((c['value'] for c in choices if tap and tap in c['label']), None)

    def tap(self, name, label):
        self.taps = [label]
        return self.panel.run(name)

    def add(self, text, due=None, kind='commitment', created=None, **extra):
        return self.store.ingest(dict(dict(ref=text, kind=kind, text=text, due=due, actor='owner', source='chat',
                                           created=self.now if created is None else created), **extra))

    def row(self, key):
        return next(x for x in self.store.items() if x['id'] == key)

    def fire(self, moment, engine='pulse', ok=True):
        self.now = moment
        def post(sid, body, check):
            self.assertTrue(check())
            self.sent.append((moment, body))
            return ok
        return run(self.root, 'me', engine, moment, post, lambda: True)

    def live(self, start, days, step=1800):
        """The scheduler, every half hour, with its Brief at eight."""
        for n in range(int(days*DAY/step)):
            moment = start+n*step
            if datetime.fromtimestamp(moment, ZONE).strftime('%H:%M') == '08:00':
                self.fire(moment, 'brief')
            self.fire(moment)

    def asked(self):
        return [(datetime.fromtimestamp(t, ZONE).strftime('%d %H:%M'), b) for t, b in self.sent if b.startswith('Seguimiento · ')]

    def test_it_asks_three_times_ever_later_and_then_stops(self):
        key = self.add('Mandar la propuesta a Ana', at(1, 12))
        self.live(at(1, 9), 28)
        asked = self.asked()
        self.assertEqual([t for t, _ in asked], ['01 15:00', '02 15:00', '05 15:00'])
        self.assertIn('¿ya quedó?', asked[0][1])
        self.assertIn('te lo recordé el 01/12 12:00', asked[0][1])
        self.assertIn('sigue pendiente', asked[1][1])
        self.assertIn('¿lo dejamos? No volveré a preguntar', asked[2][1])
        self.assertEqual(len(self.sent), 4)  # the reminder and three questions, nothing else
        self.assertEqual(self.row(key)['state'], 'waiting')  # it never closes anything by itself

    def test_closing_it_ends_the_questions(self):
        key = self.add('Mandar la propuesta', at(1, 12))
        self.live(at(1, 9), .3)
        self.assertIn('Cerrado', self.tap('propuesta', 'Ya quedó'))
        self.live(at(1, 17), 10)
        self.assertEqual((len(self.asked()), self.row(key)['state']), (1, 'closed'))

    def test_not_yet_starts_again_from_the_answer(self):
        self.add('Mandar la propuesta', at(1, 12))
        self.fire(at(1, 12)); self.fire(at(1, 15))
        self.now = at(1, 19)
        self.assertIn('02/12 19:00', self.tap('propuesta', 'Todavía no'))
        self.live(at(1, 19, 30), 1.2)
        asked = self.asked()
        self.assertEqual([t for t, _ in asked], ['01 15:00', '02 19:00'])
        self.assertIn('¿ya quedó? (me dijiste que todavía no)', asked[1][1])

    def test_a_new_reminder_starts_a_new_round(self):
        key = self.add('Mandar la propuesta', at(1, 12))
        self.fire(at(1, 12)); self.fire(at(1, 15))
        self.tap('propuesta', 'Recuérdamelo')
        self.assertEqual(self.row(key)['due'], at(2, 9))
        self.live(at(1, 15, 30), 1.2)
        self.assertEqual([t for t, _ in self.asked()], ['01 15:00', '02 12:00'])

    def test_what_someone_owes_gets_more_time_and_other_words(self):
        self.add('Pedro me debe el contrato', at(1, 12), actor='third')
        self.live(at(1, 9), 15)
        asked = self.asked()
        self.assertEqual([t for t, _ in asked], ['02 12:00', '05 12:00', '12 12:00'])
        self.assertIn('¿ya se resolvió?', asked[0][1])

    def test_a_promise_without_a_date_is_named_once_and_then_asked(self):
        self.add('Tengo que renovar el seguro')
        self.live(at(1, 9), 6)
        self.assertEqual(sum('renovar el seguro' in b for _, b in self.sent), len(self.asked())+1)
        self.assertGreaterEqual(len(self.asked()), 2)

    def test_never_at_night(self):
        self.add('Sacar la basura', at(1, 19), kind='reminder')
        self.live(at(1, 18), 1)
        self.assertEqual([t for t, _ in self.asked()], ['02 10:00'])

    def test_quiet_hours_hold_a_question_without_losing_it(self):
        (self.root/'quiet-hours').write_text('14:00-17:00')
        self.add('Pagar la luz', at(1, 12), kind='reminder')
        self.live(at(1, 9), .5)
        self.assertEqual([t for t, _ in self.asked()], ['01 17:00'])

    def test_many_matters_are_few_messages(self):
        for n in range(14):
            self.add(f'Asunto {n}', at(1, 9, 30), kind='reminder')
        self.live(at(1, 9, 30), .5)
        asked = self.asked()
        self.assertEqual([t for t, _ in asked], ['01 12:30', '01 14:30', '01 16:30'])
        self.assertTrue(all(b.count('¿ya quedó?') == 3 for _, b in asked))

    def test_series_goals_and_rows_of_others_are_not_followed(self):
        self.add('Tomar agua', at(1, 12), kind='reminder', repeat=DAY)
        self.add('Aprender piano', kind='goal')
        self.add('De otro', state='waiting', last_due=at(1, 9), delivery_owner='hyperactive')
        self.add('Aviso externo', kind='reminder', state='external')
        self.live(at(1, 9), 6)
        self.assertEqual(self.asked(), [])

    def test_old_matters_are_not_brought_back_by_an_update(self):
        self.add('Muy viejo', kind='reminder', state='waiting', last_due=at(1, 9), created=at(1, 8))
        self.fire(at(20, 12))
        self.assertEqual(self.asked(), [])

    def test_a_question_nobody_confirmed_is_not_the_same_as_silence(self):
        key = self.add('Pagar la luz', at(1, 12), kind='reminder')
        self.fire(at(1, 12))
        self.assertEqual(self.fire(at(1, 15), ok=False), 'unknown')
        self.fire(at(1, 17))
        self.assertEqual(len(self.asked()), 1)
        step = follow.plan(self.row(key), self.store.receipts(), at(1, 17))
        self.assertEqual((step.asked, step.last), (0, False))  # it does not say «sigue pendiente», but it counts
        for n in range(2, 28):
            self.fire(at(n, 15), ok=False)
        self.assertEqual(len(self.asked()), 3)
        self.assertIn('pregunté 3 veces', follow.plan(self.row(key), self.store.receipts(), at(28, 15)).why)

    def test_it_can_be_turned_off(self):
        self.add('Pagar la luz', at(1, 12), kind='reminder')
        with patch.dict(settings.values, followups=False):
            self.live(at(1, 9), 5)
            self.assertIn('No tengo nada más programado', self.panel.run('por qué luz'))
        self.assertEqual(self.asked(), [])

    def test_why(self):
        self.assertIn('Todavía no', self.panel.run('por qué'))
        self.add('Pagar la luz', at(1, 12), kind='reminder', why='Vence el recibo')
        self.add('Otra cosa', at(9, 12), kind='reminder')
        self.fire(at(1, 12)); self.fire(at(1, 15), ok=False)
        for asked in ('por qué', 'por que luz'):
            text = self.panel.run(asked)
            for part in ('«Pagar la luz»', 'Lo dijiste en un chat privado el 01/12 09:00', 'Motivo: Vence el recibo',
                         'Te lo recordé el 01/12 12:00.', 'Te pregunté el 01/12 15:00, sin poder confirmar', 'Próxima pregunta: 02/12 15:00'):
                self.assertIn(part, text)
        self.assertIn('Próximo aviso: 09/12 12:00', self.panel.run('por qué otra'))
        self.assertIn('No encontré', self.panel.run('por qué dentista'))

    def test_what_is_next(self):
        self.add('Pagar la luz', at(1, 12), kind='reminder')
        self.add('Ir al banco', at(3, 12), kind='reminder')
        self.fire(at(1, 12)); self.fire(at(1, 15))
        text = self.panel.run('próximo')
        self.assertLess(text.index('02/12 15:00 · preguntar por «Pagar la luz»'), text.index('03/12 12:00 · «Ir al banco»'))
        self.assertIn('Esperando tu respuesta:\n- «Pagar la luz»', text)

    def test_the_assistant_knows_what_was_asked(self):
        key = self.add('Pagar la luz', at(1, 12), kind='reminder')
        self.assertIn('asked if done] Pagar la luz', render([self.row(key)], {key}))
        self.assertNotIn('asked if done]', render([self.row(key)]))


if __name__ == '__main__':
    unittest.main()
