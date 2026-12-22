import unittest, tempfile
from pathlib import Path
from importlib.util import find_spec
class Daily2(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(find_spec('ops.daily_intent'),'ops.daily_intent not implemented')
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
    def test_scope(self):
        from ops.daily_intent import interpret
        def parse(text,who='owner'): return interpret(text,1797804180,who)
        self.assertEqual(parse('Recuérdame el lunes a las nueve llamar al dentista')[0]['due'],1797865200)
        self.assertEqual(parse('Recuérdame en 10 minutos revisar el pan')[0]['due'],1797804780)
        self.assertEqual(parse('Recuérdame mañana revisar el pan')[0]['state'],'clarify')
        self.assertEqual(parse('Le prometí a Marta enviar el contrato el viernes')[0]['actor'],'owner')
        self.assertEqual(parse('Te avisaré mañana del resultado','assistant')[0]['actor'],'assistant')
        self.assertEqual(parse('Necesito preparar una propuesta para el cliente Naranja'),[])
        self.assertEqual([parse('Tengo que comprar café')[0]['state'],parse('Ya terminé la propuesta')[0]['state']],['open','closed'])
        for t in ('Por ejemplo: recuérdame ir','Ya lo hice','No me recuerdes nada','Recuérdame en 5 minutos x https://example.org'):
            self.assertFalse(parse(t))
        self.assertFalse(parse('Recuérdame en 5 minutos comer','other'))
    def due(self, text, hour=23, minute=51):
        from datetime import datetime
        from ops.daily_intent import ZONE, interpret
        row, = interpret('Recuérdame '+text, datetime(2026,12,21,hour,minute,tzinfo=ZONE).timestamp(), 'owner')
        return row['due'] and datetime.fromtimestamp(row['due'], ZONE).strftime('%d %H:%M')

    def test_a_part_of_the_day_is_a_time(self):
        for text, when in (('mañana en la mañana pedirle a mi vecina una escalera', '22 09:00'),
                           ('pedirle a mi vecina una escalera mañana por la mañana', '22 09:00'),
                           ('mañana temprano sacar a Toby', '22 09:00'), ('mañana al mediodía comer', '22 12:00'),
                           ('mañana en la tarde ir al parque', '22 16:00'), ('el jueves por la noche llamar a Sara', '24 20:00'),
                           ('ir a una cita mañana en la tarde', '22 16:00'), ('en la mañana llamar al IMSS', '22 09:00')):
            self.assertEqual(self.due(text), when, text)
        for text, when in (('esta noche sacar a Toby', '21 20:00'), ('en la tarde ir al parque', '21 16:00'),
                           ('sacar a Toby en la noche', '21 20:00'), ('el viernes al mediodía pagar la renta', '25 12:00')):
            self.assertEqual(self.due(text, 10), when, text)

    def test_an_hour_with_its_part_of_the_day(self):
        for text, when in (('mañana a las 7 en la mañana correr', '22 07:00'), ('mañana a las 8 por la noche cenar', '22 20:00'),
                           ('mañana a las 8 de la noche cenar', '22 20:00'), ('a las 7 de la mañana sacar a Toby', '22 07:00'),
                           ('a las 7 en la mañana sacar a Toby', '22 07:00'), ('mañana a las 16 en la tarde ir al parque', '22 16:00'),
                           ('mañana en la noche a las 8 cenar', '22 20:00'), ('mañana a las 18:30 ir al parque', '22 18:30'),
                           ('mañana a las 7pm cenar', '22 19:00'), ('mañana a las 8 comprar vino para esta noche', '22 08:00'),
                           ('el jueves 24 a las 9 ir al banco', '24 09:00')):
            self.assertEqual(self.due(text), when, text)
        self.assertEqual(self.due('esta noche a las 9 sacar a Toby', 8), '21 21:00')

    def test_a_day_he_did_not_say_is_asked(self):
        for text in ('mañana que en la noche hay cena', 'que hay cena en la noche', 'esta noche sacar a Toby', 'mañana pedir el pan de la tarde',
                     'mañana en la mañana y en la noche tomar la pastilla', 'pasado mañana en la mañana correr',
                     'mañana en la mañana o el jueves por la tarde correr', 'el 3 de enero en la mañana correr', 'sacar a Toby en la noche'):
            self.assertIsNone(self.due(text), text)
        for text in ('esta noche que mañana tengo dentista', 'llamar a mi mamá el 24 en la noche', 'lavar el coche el fin de semana en la mañana',
                     'ir al IMSS la próxima semana en la tarde', 'dormirme temprano', 'que mañana en la noche hay cena',
                     'comprar vino para la cena de esta noche', 'confirmar la cena del jueves por la noche', 'el 24 a las 8 pm cenar',
                     'a las 18 la cita del viernes', 'la próxima semana a las 18 ir al IMSS', 'el jueves 31 a las 9 brindar',
                     'mañana a las doce de la noche brindar', 'mañana a las 11 de la tarde salir', 'avisarle a dos amigos mañana'):
            self.assertIsNone(self.due(text, 10), text)
        # Under way, or past midnight, he may mean either day.
        self.assertEqual([self.due('en la mañana llamar al IMSS', 9), self.due('en la noche sacar a Toby', 20),
                          self.due('mañana en la mañana correr', 0)], [None]*3)

    def test_no_invented_dates(self):
        from ops.daily_intent import interpret
        for text in ['Recuérdame en 2 horas y media ir al banco','Recuérdame mañana a las 9 y a las 10 dos cosas','Recuérdame mañana a las 9 hora de Madrid lo del mercado','Recuérdame en 5 minutos algo, mejor no']:
            self.assertFalse(any(x.get('due') for x in interpret(text,1797804180,'owner')),text)
