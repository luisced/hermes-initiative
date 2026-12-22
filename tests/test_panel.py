from datetime import datetime
from pathlib import Path
import tempfile
import unittest

from initiative.daily import Store
from initiative.panel import Panel
from initiative.private_tools import ZONE

NOW = datetime(2026, 12, 21, 22, 0, tzinfo=ZONE).timestamp()


class Buttons(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)/'plugin-data/initiative-conversations'
        self.root.mkdir(parents=True, mode=0o700)
        for name in ('enabled', 'daily-start', 'lock'):
            (self.root/name).touch(mode=0o600)
        self.store = Store(self.root, 'me')
        self.asked, self.taps, self.can = [], [], True
        self.panel = Panel(tmp.name, 'me', self.ask, lambda: self.can, clock=lambda: NOW, wait=0)

    def ask(self, question, choices):
        """Answers like Desktop does: with the label that was on the button."""
        self.asked.append((question, [c['label'] for c in choices]))
        tap = self.taps.pop(0) if self.taps else None
        if callable(tap):
            tap = tap()
        return next((c['value'] for c in choices if tap and tap in c['label']), None)

    def add(self, text, kind='reminder', **extra):
        return self.store.ingest(dict(dict(ref=text+kind, kind=kind, text=text, state='open', created=NOW), **extra))

    def row(self, key):
        return next(x for x in self.store.items() if x['id'] == key)

    def test_nothing_pending(self):
        self.assertEqual(self.panel.run(''), 'No tienes nada pendiente.')
        self.assertFalse(self.asked)

    def test_a_card_is_answered_with_its_own_options(self):
        key = self.add('¿Qué cenamos?', 'card', options=['Sushi', 'Tacos'], recommendation='Tacos')
        self.taps = ['¿Qué cenamos?', 'Sushi']
        self.assertIn('Sushi', self.panel.run(''))
        self.assertEqual((self.row(key)['state'], self.row(key)['answer']), ('closed', 'Sushi'))
        self.assertEqual(self.asked[1][1][:2], ['Sushi', 'Tacos (recomendada)'])

    def test_a_name_goes_straight_to_the_item(self):
        self.add('Pagar la luz')
        key = self.add('Sacar a Toby', due=NOW+60)
        self.taps = ['Hecho']
        self.panel.run('toby')
        self.assertEqual(self.row(key)['state'], 'closed')
        self.assertEqual(len(self.asked), 1)
        self.assertIn('Sacar a Toby', self.asked[0][0])

    def test_typing_alone_never_changes_anything(self):
        key = self.add('Sacar a Toby', due=NOW+60)
        for text in ('toby', 'toby hecho', 'done '+key, key):
            self.assertNotIn('Listo', self.panel.run(text))
        self.assertEqual(self.row(key)['version'], 1)

    def test_an_ambiguous_name_asks_which_one(self):
        self.add('Llamar a Eva', 'commitment')
        key = self.add('Llamar a Sara', 'commitment')
        self.taps = ['Sara', 'Descartar']
        self.panel.run('llamar')
        self.assertEqual(self.row(key)['state'], 'cancelled')
        self.assertEqual(len(self.asked[0][1]), 2)

    def test_postpone(self):
        key = self.add('Sacar a Toby', due=NOW+60)
        self.taps = ['Mañana']
        self.assertIn('22/12 09:00', self.panel.run('toby'))
        self.assertEqual(datetime.fromtimestamp(self.row(key)['due'], ZONE), datetime(2026, 12, 22, 9, 0, tzinfo=ZONE))
        self.taps = ['En una hora']
        self.panel.run('toby')
        self.assertEqual(self.row(key)['due'], NOW+3600)

    def test_one_day_of_a_series_is_skipped_without_moving_the_rest(self):
        key = self.add('Tomar agua', due=NOW+60, repeat=86400)
        self.taps = ['Saltar']
        self.panel.run('agua')
        self.assertEqual((self.row(key)['due'], self.row(key)['state']), (NOW+60+86400, 'open'))
        self.assertEqual(self.asked[0][1], ['Saltar la próxima', 'Dejar de repetir'])

    def test_what_someone_owes_waits_for_them(self):
        key = self.add('Sigo esperando la respuesta del casero', 'waiting', state='suggested')
        self.taps = ['casero', 'Sí']
        self.panel.run('sugerencias')
        self.assertEqual([self.row(key)[k] for k in ('kind', 'actor', 'state')], ['commitment', 'third', 'waiting'])

    def test_goals_are_met_or_dropped_never_postponed(self):
        self.add('Aprender a tocar el piano', 'goal')
        self.taps = ['piano']
        self.assertEqual(self.panel.run(''), 'Sin cambios.')
        self.assertEqual(self.asked[1][1], ['Cumplida', 'Descartar'])

    def test_pages_of_three_with_twins_told_apart(self):
        keys = [self.add('Comprar pan', due=NOW+n, ref=str(n)) for n in range(5)]
        self.taps = ['Ver más', keys[3][:6], 'Hecho']
        self.panel.run('')
        self.assertEqual([len(labels) for _, labels in self.asked[:2]], [4, 2])
        self.assertEqual([k for k in keys if self.row(k)['state'] == 'closed'], [keys[3]])

    def test_a_change_while_choosing_wins(self):
        key = self.add('Sacar a Toby', due=NOW+60)
        def meanwhile():
            self.store.ingest(dict(ref='x', target=key, state='waiting', due=None))
            return 'Hecho'
        self.taps = [meanwhile]
        self.assertIn('cambió', self.panel.run('toby'))
        self.assertEqual(self.row(key)['state'], 'waiting')

    def test_suggestions_have_their_own_list(self):
        key = self.add('Le debo 300 pesos a Pedro', 'commitment', state='suggested')
        self.add('Meta', 'goal')
        self.taps = ['Meta']
        self.panel.run('')
        self.assertNotIn('Pedro', str(self.asked))
        self.taps = ['Pedro', 'Sí, seguirlo']
        self.panel.run('sugerencias')
        self.assertEqual(self.row(key)['state'], 'open')

    def test_rows_of_another_system_are_left_to_it(self):
        self.add('De Hyperactive', delivery_owner='hyperactive')
        self.assertEqual(self.panel.run(''), 'No tienes nada pendiente.')

    def test_without_buttons_it_only_lists(self):
        self.can = False
        key = self.add('Sacar a Toby', due=NOW+60)
        answer = self.panel.run('')
        self.assertIn('Sacar a Toby', answer)
        self.assertIn(key, answer)
        self.assertFalse(self.asked)

    def test_paused_or_not_installed(self):
        self.add('Sacar a Toby', due=NOW+60)
        (self.root/'stop').touch(mode=0o600)
        self.assertIn('pausa', self.panel.run(''))
        (self.root/'stop').unlink()
        (self.root/'enabled').unlink()
        self.assertIn('no está disponible', self.panel.run(''))


if __name__ == '__main__':
    unittest.main()
