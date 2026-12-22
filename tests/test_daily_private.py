"""A secret told between two messages, or between a question and its answer, goes nowhere."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from initiative.daily import Store
from ops import daily_worker, private_tick
from ops.daily_control import command
from ops.daily_intent import interpret
from ops.private_tick import Entry, options

NOW = 1797900000


class Private(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.root.chmod(0o700)

    def packets(self, *turns):
        rows = [Entry('s', NOW-3600+60*n, text, 'k'+str(n), reply, NOW-3600+60*n+20) for n, (text, reply) in enumerate(turns)]
        return [p.prompt() for _, p in options(rows[::-1], NOW, self.root)]

    def test_what_two_messages_tell_together_never_reaches_the_model(self):
        self.assertEqual(len(self.packets(('Necesito guardar el NIP del banco', 'Claro, usa tu gestor de siempre'))), 1)
        self.assertEqual(self.packets(('Necesito guardar el NIP del banco', 'Es 4821')), [])
        self.assertEqual(self.packets(('Necesito guardar el NIP del banco', 'Es cuatro ocho dos uno')), [])

    def test_nor_what_an_earlier_turn_tells(self):
        said = self.packets(('Necesito ayuda con el NIP del banco', 'Dime cuál'), ('4821, necesito guardarlo para el banco', 'Listo'))
        self.assertEqual([p for p in said if '4821' in p and 'NIP' in p], [])

    def test_nor_two_suggestions_read_together(self):
        asked = []
        def ask(doc):
            asked.append(doc)
            return '[]'
        rows = [Entry('s', NOW, 'Tengo que guardar bien el NIP del banco', 'a', '', NOW),
                Entry('s', NOW+5, '4821 tengo que apuntarlo en algún lado', 'b', '', NOW+5)]
        store = Store(self.root, 'me')
        for _ in range(3):
            daily_worker.shadow(store, rows[::-1], 0, ask, lambda: True)
        self.assertEqual((len(asked), [d for d in asked if 'NIP' in d and '4821' in d]), (2, []))

    def test_a_proposal_that_tells_one_is_withheld(self):
        sent = []
        rows = [Entry('s', NOW-3600, 'Necesito preparar la visita al banco', 'k', 'Te preparo una lista de papeles', NOW-3580)]
        with patch.object(private_tick, 'collect', lambda *a, **k: rows), patch.object(private_tick.pilot, 'admit', lambda raw, *a: raw):
            for name, raw in (('a', 'Pendiente · Banco\n\nLleva tu identificación oficial y el contrato. Tu NIP del banco es 4821'),
                              ('b', 'Pendiente · Banco\n\nLleva tu identificación oficial y el contrato firmado')):
                root = self.root/name
                root.mkdir(mode=0o700)
                private_tick.tick(root, None, 'me', 0, lambda: NOW, lambda *a: raw, lambda sid, body, ok: sent.append(body) or True)
        self.assertEqual(sent, ['Banco\n\nLleva tu identificación oficial y el contrato firmado'])

    def test_an_answer_is_read_with_its_question(self):
        store = Store(self.root, 'me')
        for text, answer in (('NIP del banco', '4821'), ('NIP del banco', 'Es cuatro ocho dos uno'), ('¿Cuál es la contraseña del wifi?', 'girasol')):
            key = store.ingest(dict(ref=text+answer, kind='decision', actor='owner', text=text, state='open', due=None, created=NOW))
            with self.assertRaises(ValueError):
                command(store, ['answer', key, answer])
            row = next(x for x in store.items() if x['id'] == key)
            self.assertEqual((row['state'], row.get('answer')), ('open', None))
            # Closing it adds nothing, so it is never refused.
            self.assertEqual(command(store, ['close', key])['state'], 'closed')
        key = store.ingest(dict(ref='c', kind='decision', actor='owner', text='Elegir color', state='open', due=None, created=NOW))
        self.assertEqual(command(store, ['answer', key, 'Verde'])['answer'], 'Verde')

    def test_a_request_that_names_a_password_is_never_kept(self):
        # Its value may be anywhere in it: "dejar de usar girasol y cambiar la contraseña".
        for text in ('Recuérdame mañana a las 9 dejar de usar girasol para entrar al banco y cambiar la contraseña',
                     'Recuérdame mañana a las 9 cambiar la contraseña del wifi por girasol', 'Recuérdame mañana a las 9 que la contraseña es girasol',
                     'Recuérdame mañana a las 9 cambiar la contraseña del archivo por lunes', 'Recuérdame mañana a las 9 guardar el CVV 365'):
            self.assertFalse(interpret(text, NOW, 'owner'), text)
            with self.assertRaises(ValueError):
                command(Store(self.root, 'me'), ['add', 'goal', text])


if __name__ == '__main__':
    unittest.main()
