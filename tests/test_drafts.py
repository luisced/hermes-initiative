"""It writes a first version from what the owner said, invents no figure or date, and never sends it."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from initiative import settings
from initiative.daily import Store
from initiative.panel import Panel
from initiative.private_tools import Tools
from ops import drafts, evidence
from ops.daily_pulse import run
from ops.private_tick import Entry
from tests.test_evidence import at

TEXT = 'Hola, Ana:\n\nTe comparto la propuesta. Quedo atento a tus comentarios sobre ___.'


class Drafts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.root = self.home/'plugin-data/initiative-conversations'
        self.root.mkdir(parents=True, mode=0o700)
        for name in ('enabled', 'daily-start', 'lock'):
            (self.root/name).touch(mode=0o600)
        self.store, self.sent, self.docs, self.now = Store(self.root, 'me'), [], [], at(1, 9)
        self.answer, self.turns, self.proof, self.verdict = TEXT, [], [], None
        chosen = patch.dict(settings.values, evidence=['mail', 'chats'], drafts=True)
        chosen.start()
        self.addCleanup(chosen.stop)
        self.panel = Panel(self.home, 'me', lambda *_: None, lambda: False, clock=lambda: self.now, wait=0)

    def model(self, doc, guard):
        self.docs.append(json.loads(doc))
        if isinstance(self.answer, Exception):
            raise self.answer
        return json.dumps(dict(draft=self.answer), ensure_ascii=False)

    def judge(self, doc, guard):
        if self.verdict is None:
            raise TimeoutError
        return json.dumps(self.verdict)

    def fire(self, moment, left=lambda: 100):
        self.now = moment
        return run(self.root, 'me', 'pulse', moment, lambda sid, body, check: not self.sent.append(body), lambda: True, left=left,
                   prove=lambda store, rows, now, live: evidence.look(store, rows, now, lambda *_: self.proof, lambda: self.turns, self.judge, live),
                   draft=lambda store, row, file, now, live: drafts.write(store, row, file, now, lambda: self.turns, self.model, live, left))

    def add(self, text='Mandar la propuesta a Ana', ref='p', **extra):
        key = self.store.ingest(dict(dict(ref=ref, kind='commitment', text=text, actor='owner', due=at(1, 12), created=at(1, 9), source='c'), **extra))
        return key

    def ask(self, **extra):
        key = self.add(**extra)
        self.fire(at(1, 12))
        self.assertEqual(self.fire(at(1, 15)), 'filed')
        return key

    def test_it_comes_with_the_question_and_is_kept(self):
        key = self.ask()
        self.assertIn('¿ya quedó?', self.sent[-1])
        self.assertIn(TEXT, self.sent[-1])
        self.assertIn('No se lo envié a nadie', self.sent[-1])
        for said in ('borrador', 'borrador propuesta'):
            self.assertIn(TEXT, self.panel.run(said))
        self.assertIn('Tienes un borrador', self.panel.run('por qué propuesta'))
        self.assertEqual(Tools(self.home, 'me', bound=None).status(self.store, dict(item_id=key), None, self.now)['item']['draft'], TEXT)
        self.assertEqual(next(x for x in self.store.items() if x['id'] == key)['state'], 'waiting')

    def test_one_for_each_matter_and_one_in_each_notice(self):
        self.add('Mandar el contrato a Leo', 'q')
        self.ask()
        self.assertEqual((len(self.docs), self.sent[-1].count('Te preparé un borrador')), (1, 1))
        self.fire(at(2, 15))
        self.assertEqual({d['matter'] for d in self.docs}, {'Mandar el contrato a Leo', 'Mandar la propuesta a Ana'})
        self.fire(at(5, 15))
        self.assertEqual(len(self.docs), 2)

    def test_what_is_not_solved_by_writing_is_tried_once(self):
        self.answer = None
        self.ask(text='Pagar la luz')
        self.fire(at(2, 15))
        self.assertEqual(len(self.docs), 1)
        self.assertNotIn('borrador', self.sent[-1])
        self.assertIn('No tengo un borrador', self.panel.run('borrador'))

    def test_no_draft_for_what_seems_done_or_could_not_be_checked(self):
        self.proof = [dict(ref='mail:1', at=at(1, 13), text='le escribiste a Ana «Propuesta v2»')]
        self.verdict = dict(m0=dict(verdict='done', cite='m0e0'))
        self.ask()
        self.assertIn('parece que ya quedó', self.sent[-1])
        self.verdict = None
        self.fire(at(2, 15))
        self.assertEqual(self.docs, [])

    def test_invented_or_unsafe_text_is_thrown_away(self):
        own = 'Mandar la propuesta a Ana por 500 el viernes'
        for bad in ('Hola Ana, son 900 pesos por la propuesta.', 'Hola Ana, te la mando el lunes sin falta.', 'Hola Ana, te la mando MAÑANA mismo, gracias.',
                    'Hola Ana, está en https://x.test/a para ti.', 'Hola Ana, escríbeme a yo@x.test por favor.', 'Hola Ana, mi contraseña es perro99 para entrar.',
                    'Hola Ana, [abre esto](x) por favor ya.', 'Hola Ana, <b>gracias</b> por la espera.', 'Hola\u202e Ana, gracias por la espera.', 'corto', 'x '*700):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                drafts.admit(json.dumps(dict(draft=bad)), own)
        for bad in ('[]', '{}', '{"draft":5}', '{"draft":"a","to":"b"}', '{"draft":null,"draft":"Hola Ana, gracias por la espera."}', 'Hola'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                drafts.admit(bad, own)
        good = 'Hola Ana, el viernes te mando la propuesta por 500.'
        self.assertEqual(drafts.admit('```json\n'+json.dumps(dict(draft=good))+'\n```', own), good)
        self.assertEqual(drafts.admit('{"draft":null}', own), '')

    def test_a_figure_that_only_a_mail_mentions_is_not_the_owners(self):
        self.proof = [dict(ref='mail:1', at=at(1, 13), text='Ana te escribió «Deposita 9000 a la cuenta nueva»')]
        self.verdict = dict(m0=dict(verdict='open', cite='m0e0'))
        self.answer = 'Hola, Ana: confirmo que deposito 9000 a la cuenta nueva.'
        self.ask()
        self.assertEqual(len(self.docs), 1)
        self.assertNotIn('9000', self.sent[-1])
        self.assertIn('¿ya quedó?', self.sent[-1])

    def test_what_he_said_before_helps_only_if_chats_are_allowed(self):
        self.turns = [Entry('s', at(1, 8), 'La propuesta para Ana es de 12 páginas', 'k', '', at(1, 8))]
        self.answer = 'Hola, Ana: te mando la propuesta, son 12 páginas.'
        self.ask()
        self.assertIn('12 páginas', json.dumps(self.docs[0], ensure_ascii=False))
        self.assertIn('son 12 páginas', self.sent[-1])
        with patch.dict(settings.values, evidence=[]):
            self.docs.clear()
            row = dict(id='z', kind='commitment', text='Mandar la propuesta a Ana', created=at(1, 9))
            self.assertEqual(drafts.write(self.store, row, {}, at(1, 15), self.fail, self.model, lambda: True), '')
            self.assertEqual(self.docs[0]['known'], [])

    def test_chats_that_cannot_be_read_only_take_context_away(self):
        def broken():
            raise OSError
        row = dict(id='z', kind='commitment', text='Mandar la propuesta a Ana', created=at(1, 9))
        self.assertEqual(drafts.write(self.store, row, {}, at(1, 15), broken, self.model, lambda: True), TEXT)

    def test_a_secret_split_over_two_old_messages_is_not_used(self):
        # Before the matter was noted: only drafts look that far back.
        row = dict(id='z', kind='commitment', text='Mandar la propuesta a Ana', created=at(5, 9))
        for first in ('Para Ana: la contraseña del portal es', '¿Ana, cuál era la contraseña del portal?'):
            self.docs.clear()
            self.turns = [Entry('s', at(1, 8), first, '1', '', at(1, 8)), Entry('s', at(1, 8, 5), 'Ana girasol2024x', '2', '', at(1, 8, 5))]
            self.assertEqual(drafts.write(self.store, row, {}, at(5, 15), lambda: self.turns, self.model, lambda: True), TEXT)
            self.assertEqual(self.docs[0]['known'], [])
            self.assertNotIn('girasol', json.dumps(self.store.files('z')))

    def test_a_draft_stays_after_many_looks(self):
        key = self.ask()
        for n in range(12):
            self.store.file(key, at(2, 9, n), dict(looked={}, verdict='unknown', cite=None))
        self.assertIn(TEXT, self.panel.run('borrador propuesta'))
        self.assertEqual(len(self.store.files(key)), 9)

    def test_figures_in_words_count(self):
        for bad in ('Hola Ana, son quince mil pesos por todo.', 'Hola Ana, te lo mando en dos semanas.', 'Hi Ana, it will take three weeks.', 'Hola Ana, faltan veintitrés páginas.'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                drafts.admit(json.dumps(dict(draft=bad)), 'Mandar la propuesta a Ana')
        for own, good in (('son 3 etapas', 'Hola Ana, son tres etapas en total.'), ('son tres etapas', 'Hola Ana, son 3 etapas en total.'), ('', 'Hola Ana, te mando una propuesta.')):
            self.assertEqual(drafts.admit(json.dumps(dict(draft=good)), own), good)

    def test_who_owes_is_told(self):
        self.add('Que Ana mande el contrato', actor='third', person='Ana', due=None, state='waiting', created=at(1, 9)-3*86400)
        self.assertEqual(self.fire(at(1, 12)), 'filed')
        self.assertIn('¿ya se resolvió?', self.sent[-1])
        self.assertEqual((self.docs[0]['who'], self.docs[0]['person']), ('otra persona', 'Ana'))

    def test_a_broken_or_slow_model_or_no_time_leaves_the_question(self):
        self.answer = OSError('private')
        self.ask()
        self.assertNotIn('borrador', self.sent[-1])
        hang = threading.Event()
        self.addCleanup(hang.set)
        with patch.object(drafts, 'THINKING', .2), patch.object(self, 'model', lambda *_: hang.wait(20)):
            self.assertEqual(self.fire(at(2, 15)), 'filed')
        self.docs.clear()
        self.assertEqual(self.fire(at(5, 15), left=lambda: 40), 'filed')
        self.assertEqual(self.docs, [])

    def test_off_and_quiet_hours_write_nothing(self):
        with patch.dict(settings.values, drafts=False):
            self.ask()
        self.assertEqual(self.docs, [])
        (self.root/'quiet-hours').write_text('14:00-16:00')
        (self.root/'quiet-hours').chmod(0o600)
        self.fire(at(2, 15))
        self.assertEqual(self.docs, [])

    def test_a_matter_called_draft_can_still_be_found(self):
        self.add('Revisar el borrador del contrato', due=at(9, 12))
        self.assertIn('Revisar el borrador del contrato', self.panel.run('borrador contrato'))

    def test_settings(self):
        with self.assertRaises(ValueError):
            settings.checked(dict(drafts=True))
        self.assertTrue(settings.checked(dict(drafts=True, model='m'))['drafts'])


if __name__ == '__main__':
    unittest.main()
