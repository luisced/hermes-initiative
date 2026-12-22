"""What free conversation may leave in the journal, and what must not."""
import json, tempfile, unittest
from pathlib import Path
from initiative.daily import Store
from ops import daily_worker as worker
from ops.daily_intent import interpret, plausible
from ops.private_tick import Entry

REAL = (
    'Este viernes entrego el mapa del jardín',
    'Quedé con Marta en mandarle las fotos',
    'Le prometí a mi mamá arreglar la impresora',
    'Tengo que pagar la luz antes del jueves',
    'Mañana le mando el contrato a Pedro',
    'Le debo 300 pesos a Pedro',
    'Ayer quedé con Ana en enviar el contrato el viernes',
    'Mañana tengo que pagar la renta, ¿me ayudas a organizarme?',
    'Mañana tengo que pagar la renta, me ayudas a organizarme?',
    'Ayúdame a organizarme, mañana tengo que pagar la renta',
    'Este viernes, si todo sale bien, entrego el análisis',
    'Imagina una casa azul. Mañana tengo que pagar la renta',
)
WAITING = (
    'El contador me va a mandar la declaración',
    'Sigo esperando la respuesta del casero',
    'Marta quedó de pasarme el presupuesto',
    'Todavía no me han pagado la factura de octubre',
)
CHATTER = (
    'No hace falta avisar, reparte las cuatro partes',
    'Reparte el trabajo, quiero que mañana temprano ya esté el mural',
    'No hay sombra, por eso voy a mover la maceta y voy a regarla',
    'Lo que aún no sé es cómo le voy a poner al gato que adopté',
    'No quiero pintar, voy a probar con acuarela',
    'Comparación de dos telescopios para principiantes',
    'ayúdame a conectar la impresora',
    'haz la lista de varias semillas y alternativas',
    'está muy caro comprar las macetas sueltas',
    '¿Tengo que pagar la luz antes del jueves?',
    'No tengo que ir mañana a la oficina',
    'Si tengo que pagar mañana te aviso',
    'Ayer tenía que entregar el reporte',
    'Quiero que mañana me entregues el análisis completo',
    '¿Crees que tengo que pagar la luz, o espero al viernes?',
    'Imagina que mañana entrego el reporte',
)


class Plausible(unittest.TestCase):
    def test_real_obligations_reach_the_model(self):
        for text in REAL:
            with self.subTest(text):
                self.assertEqual(plausible(text), 'commitment')
        for text in WAITING:
            with self.subTest(text):
                self.assertEqual(plausible(text), 'waiting')

    def test_chatter_and_orders_do_not(self):
        for text in CHATTER:
            with self.subTest(text):
                self.assertIsNone(plausible(text))

    def test_needs_and_worries_are_not_items(self):
        for text in ('Necesito otra pala', 'Me preocupa la entrevista', 'Me falta práctica', 'Me ayudas con esto'):
            with self.subTest(text):
                self.assertEqual(interpret(text, 100, 'owner'), [])


class Shadow(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.root.chmod(0o700)
        self.store = Store(self.root, 'me')

    def rows(self, *texts, reply=''):
        return [Entry('a', 100+n, text, f'k{n}', reply, 100+n) for n, text in enumerate(texts)]

    def test_model_never_sees_chatter_or_the_assistant(self):
        worker.shadow(self.store, self.rows(*CHATTER[:6], reply='Yo me encargo de coordinar todo el trabajo'),
                      10, self.fail, lambda: True)
        self.assertEqual(self.store.items(), [])

    def test_model_can_only_confirm_the_kind_already_read(self):
        asked = []
        def ask(doc):
            asked.extend(json.loads(doc))
            return json.dumps([dict(index=0, kind='commitment'), dict(index=1, kind='commitment')])
        worker.shadow(self.store, self.rows(REAL[0], WAITING[0]), 10, ask, lambda: True)
        self.assertEqual([x['text'] for x in asked], [REAL[0], WAITING[0]])
        self.assertEqual([(x['kind'], x['state'], x['due']) for x in self.store.items()], [('commitment', 'suggested', None)])
        worker.shadow(self.store, self.rows(REAL[0], WAITING[0]), 10, self.fail, lambda: True)


class Secrets(Shadow):
    TOLD = ('Tengo que guardar el NIP nuevo 2031', 'Mañana tengo que darle a Ana el token a1b2c3',
            'Recuérdame en 30 minutos que el NIP es 2031', 'Cancela el NIP nuevo 2031',
            'Tengo que guardar el NIP, que es 4821', 'Mañana tengo que guardar el NIP, que es 4821',
            'Recuérdame mañana a las 9 que el código que me mandó el banco por SMS es 884211',
            'Mañana tengo que darle a Ana la clave: perrito')

    def test_a_secret_said_in_the_chat_is_never_saved(self):
        worker.capture(self.store, self.rows(*self.TOLD, reply='Te aviso que tu NIP es 2031'), 0)
        self.assertEqual(self.store.items(), [])

    def test_a_secret_said_in_the_chat_never_reaches_the_model(self):
        worker.shadow(self.store, self.rows(*self.TOLD), 0, self.fail, lambda: True)
        self.assertEqual(self.store.items(), [])


    def test_a_secret_never_reaches_a_proposal(self):
        from ops.private_tick import options
        def offered(text='Tengo que preparar la entrevista con Marta', reply='Te preparo un borrador con preguntas', *more):
            rows = [Entry('a', 1000, text, 'k', reply, 1000), *more]
            return [packet for _, packet in options(rows, 1500, self.root)]
        before = Entry('b', 900, 'Preparar la entrevista con Marta: el NIP de la puerta es 4821', 'b', 'Anotado', 900)
        self.assertEqual(len(offered()), 1)
        self.assertEqual(offered('Tengo que preparar la entrevista con Marta, el NIP de la puerta es 4821'), [])
        self.assertEqual(offered(reply='Te preparo un borrador; el NIP de la puerta es 4821'), [])
        packet, = offered('Tengo que preparar la entrevista con Marta', 'Te preparo un borrador con preguntas', before)
        self.assertNotIn('4821', packet.prompt())


class Unclear(Shadow):
    def capture(self, reply):
        worker.capture(self.store, self.rows('Recuérdame más al rato hablarle a mi hermana', reply=reply), 0)
        return self.store.items()[0]['state']

    def test_reminder_without_a_time_waits_for_one(self):
        self.assertEqual(self.capture('¿A qué hora?'), 'clarify')

    def test_reminder_already_arranged_in_the_reply_is_not_asked_again(self):
        self.assertEqual(self.capture('Listo: hoy a las 9:30 pm te recuerdo hablarle.'), 'external')


if __name__ == '__main__':
    unittest.main()
