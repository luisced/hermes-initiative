"""What the Brief adds to live goals. No personal state and no provider calls."""
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from initiative.daily import Store
from ops import daily_radar as radar
from ops.daily_health import problems, record
from ops.daily_intent import ZONE
from ops.daily_pulse import run

NOW = datetime(2027, 1, 13, 8, tzinfo=ZONE).timestamp()
DAY = 86400


def event(ref='a:1', title='Comité Acme', at=NOW+DAY, **more):
    return dict(dict(ref=ref, text=title, start=at, end=at+3600), **more)


class Fixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.root.chmod(0o700)
        self.store = Store(self.root, 'owner')
        self.calls, self.posts, self.facts = [], [], {}

    def add(self, **changes):
        self.store.ingest(dict(dict(ref='goal', kind='goal', state='open', text='Preparar la entrevista de Acme',
                                    created=NOW, due=NOW+3*DAY), **changes))

    def read(self, source, item, query, now, timeout):
        self.calls.append((source, query))
        found = self.facts.get(source, [])
        if isinstance(found, Exception):
            raise found
        return found

    def lines(self, now=NOW):
        return radar.collect(self.store, now, self.read).lines

    def brief(self, now=NOW, engine='brief'):
        return run(self.root, 'owner', engine, now, lambda sid, body, ok: ok() and not self.posts.append(body),
                   lambda: True, radar=lambda store, at, live, budget: radar.prepare(store, at, live, self.read))


class Lines(Fixture):
    def test_names_what_is_coming_and_what_was_left_open(self):
        self.add()
        self.facts = dict(calendar=[event()], meetings=[dict(ref='m1', text='reunión del 8 ene: Enviar el contrato')])
        before = self.store.items()
        line, = self.lines()
        self.assertIn('Preparar la entrevista de Acme', line)
        self.assertIn('Comité Acme, jue 14 ene 08:00', line)
        self.assertIn('Enviar el contrato', line)
        self.assertEqual(self.store.items(), before)
        self.assertEqual({q for _, q in self.calls}, {'acme'})

    def test_memory_only_when_nothing_better(self):
        self.add()
        self.facts = dict(memory=[dict(ref='f1', text='Acme pide muestras')], calendar=[event()])
        self.assertNotIn('muestras', self.lines()[0])
        self.facts.pop('calendar')
        self.assertIn('en tu memoria: Acme pide muestras', self.lines()[0])

    def test_nothing_found_says_nothing(self):
        self.add()
        self.assertEqual(self.lines(), ())

    def test_errands_name_the_step_before_going(self):
        self.add(text='Renovar la licencia en Miraflores')
        self.facts = dict(calendar=[event(title='Cita Miraflores')])
        self.assertIn('confirma requisitos y estado antes de ir', self.lines()[0])

    def test_a_clash_is_only_pointed_out(self):
        self.add()
        self.facts = dict(calendar=[event(clash='Dentista')])
        self.assertIn('se encima con Dentista', self.lines()[0])
        self.facts = dict(calendar=[event(), event('b:2')])
        self.assertEqual(self.lines()[0].count('Comité Acme'), 1)
        self.assertTrue(all(x['state'] == 'open' for x in self.store.items()))

    def test_only_live_goals_and_commitments_of_this_week(self):
        for n, changes in enumerate((dict(state='held'), dict(state='waiting', due=None, created=NOW-29*DAY), dict(state='closed'), dict(kind='reminder'),
                                     dict(due=NOW-1), dict(due=NOW+8*DAY), dict(due=None, created=NOW-8*DAY),
                                     dict(delivery_owner='hyperactive'), dict(text='Terminar el pendiente'))):
            self.add(ref=str(n), **changes)
        self.assertEqual((self.lines(), self.calls), ((), []))

    def test_what_others_owe_him_is_watched_for_longer(self):
        self.add(kind='commitment', actor='third', state='waiting', due=None, created=NOW-27*DAY, text='Que Marta mande el contrato')
        self.facts = dict(meetings=[dict(ref='m1', text='reunión del 12 ene: Marta mandó el contrato')])
        self.assertIn('Marta mandó el contrato', self.lines()[0])
        self.assertEqual([x['state'] for x in self.store.items()], ['waiting'])

    def test_off_and_stop_read_nothing(self):
        self.add()
        for name in ('radar-off', 'stop'):
            (self.root/name).symlink_to(self.root/'missing')
            self.assertEqual((self.lines(), self.calls), ((), []))
            (self.root/name).unlink()

    def test_three_lines_at_most(self):
        for n in range(5):
            self.add(ref=str(n), text=f'Preparar Acme {n}')
        self.read = lambda source, item, *a: [dict(ref=item['id'], text='Acme dato '+item['id'])] if source == 'meetings' else []
        self.assertEqual(len(self.lines()), 3)

    def test_closed_while_reading_is_dropped(self):
        self.add()
        def read(source, *args):
            row, = self.store.items()
            if row['state'] == 'open':
                self.store.ingest(dict(ref='close', target=row['id'], state='closed'))
            return [dict(ref='m', text='Acme dato')] if source == 'meetings' else []
        self.read = read
        self.assertEqual(self.lines(), ())


class Brief(Fixture):
    def test_told_once_then_on_its_day_and_when_it_moves(self):
        self.add(due=NOW+6*DAY)
        self.facts = dict(calendar=[event(at=NOW+2*DAY)])
        self.assertEqual([self.brief(), self.brief(), self.brief(NOW+DAY), self.brief(NOW+2*DAY)], ['filed', 'idle', 'idle', 'filed'])
        self.facts = dict(calendar=[event(at=NOW+4*DAY)])
        self.assertEqual(self.brief(NOW+3*DAY), 'filed')
        self.assertIn('cambió: Comité Acme, dom 17 ene 08:00', self.posts[-1])
        self.assertEqual(len(self.posts), 3)

    def test_a_new_clash_is_told_and_its_day_brings_everything(self):
        self.add(due=NOW+6*DAY)
        self.facts = dict(calendar=[event(at=NOW+2*DAY)], meetings=[dict(ref='m', text='Acme dato')])
        self.brief()
        self.facts['calendar'] = [event(at=NOW+2*DAY, clash='Dentista')]
        self.assertEqual([self.brief(NOW+DAY), self.brief(NOW+DAY)], ['filed', 'idle'])
        self.assertNotIn('Acme dato', self.posts[-1])
        self.assertEqual(self.brief(NOW+2*DAY), 'filed')
        self.assertIn('Acme dato', self.posts[-1])

    def test_one_account_down_keeps_the_other_and_counts_as_failing(self):
        self.add(due=NOW+6*DAY)
        self.facts = dict(calendar=[event(), dict(failed=True)])
        for n in range(3):
            self.brief(NOW+n*DAY)
        self.assertIn('Comité Acme', self.posts[0])
        self.assertIn('radar-calendar', [p.name for p in problems(self.root, self.root, NOW+2*DAY+60)])

    def test_a_broken_source_leaves_the_rest_and_pulse_alone(self):
        self.add()
        self.facts = dict(calendar=TimeoutError('private detail'), meetings=[dict(ref='m', text='Acme dato')])
        self.assertEqual(self.brief(), 'filed')
        self.assertIn('Acme dato', self.posts[0])
        self.assertNotIn('private', repr(self.posts))
        self.calls.clear()
        self.brief(NOW+7200, 'pulse')
        self.assertEqual(self.calls, [])

    def test_a_crash_never_stops_the_brief(self):
        self.add(due=NOW+3600)
        with patch.object(radar, 'collect', side_effect=ValueError('private')):
            self.assertEqual(self.brief(), 'filed')
        self.assertIn('Preparar la entrevista', self.posts[0])

    def test_a_source_down_three_days_is_reported(self):
        self.add(due=NOW+6*DAY)
        self.facts = dict(calendar=TimeoutError())
        for n in range(3):
            self.assertNotIn('calendario', repr(problems(self.root, self.root, NOW+n*DAY)))
            self.brief(NOW+n*DAY)
        found = [p for p in problems(self.root, self.root, NOW+2*DAY+60) if p.name == 'radar-calendar']
        self.assertEqual([p.text for p in found], ['Radar: llevo tres días sin poder leer tu calendario.'])
        self.facts = {}
        self.brief(NOW+3*DAY)
        self.assertFalse([p for p in problems(self.root, self.root, NOW+3*DAY+60) if p.name == 'radar-calendar'])


class Confirmed(Fixture):
    """Only what surely reached him counts as told."""
    def told(self, now, ok=True, **parts):
        def post(sid, body, check):
            self.posts.append(body)
            return ok
        return run(self.root, 'owner', 'brief', now, post, lambda: True,
                   **dict(dict(radar=lambda store, at, live, budget=24: radar.prepare(store, at, live, self.read)), **parts))

    def test_an_unconfirmed_brief_is_not_resent_but_tomorrow_tells_it(self):
        self.add(due=NOW+6*DAY)
        self.facts = dict(calendar=[event(at=NOW+4*DAY)])
        self.assertEqual([self.told(NOW, ok=False), self.told(NOW+60), self.told(NOW+DAY), self.told(NOW+2*DAY)],
                         ['unknown', 'idle', 'filed', 'idle'])
        self.assertIn('Comité Acme', self.posts[1])

    def test_going_back_to_an_earlier_hour_is_a_change(self):
        self.add(due=NOW+6*DAY)
        for n, at in enumerate((5*DAY, 5*DAY+3600, 5*DAY)):
            self.facts = dict(calendar=[event(at=NOW+at)])
            self.assertEqual(self.told(NOW+n*DAY), 'filed', n)
        self.assertIn('cambió: Comité Acme, lun 18 ene 08:00', self.posts[-1])
        self.assertEqual(self.told(NOW+3*DAY), 'idle')

    def test_a_new_ending_is_a_change(self):
        self.add(due=NOW+6*DAY)
        self.facts = dict(calendar=[event(at=NOW+5*DAY)])
        self.told(NOW)
        self.facts = dict(calendar=[event(at=NOW+5*DAY, end=NOW+5*DAY+7200)])
        self.assertEqual(self.told(NOW+DAY), 'filed')
        self.assertIn('cambió: Comité Acme, lun 18 ene 08:00 a 10:00', self.posts[-1])

    def test_a_longer_day_event_says_until_when(self):
        self.add(due=NOW+6*DAY)
        start = NOW+5*DAY-8*3600
        self.facts = dict(calendar=[event(at=start, end=start+DAY, day=True)])
        self.told(NOW)
        self.facts = dict(calendar=[event(at=start, end=start+2*DAY, day=True)])
        self.told(NOW+DAY)
        self.assertIn('cambió: Comité Acme, lun 18 ene hasta el 19 ene', self.posts[-1])

    def test_a_delivered_brief_reads_nothing_again(self):
        self.add(due=NOW+6*DAY)
        self.facts = dict(calendar=[event(at=NOW+5*DAY)])
        self.told(NOW)
        self.calls.clear()
        self.assertEqual((self.told(NOW+60), self.calls), ('idle', []))

    def test_a_damaged_record_of_sources_is_started_again(self):
        self.add(due=NOW+6*DAY)
        self.facts = dict(calendar=TimeoutError())
        for n, damaged in enumerate(('[]', '['*200000, 'x', '{"calendar":3}')):
            (self.root/'radar-sources').write_text(damaged)
            self.told(NOW+n*DAY)
            self.told(NOW+(n+1)*DAY)
            self.assertEqual(len(record(self.root/'radar-sources')['calendar']['days']), 2, damaged[:20])

    def test_the_same_note_cited_twice_is_told_once(self):
        self.add(why='obsidian:a.md obsidian:a.md')
        self.facts = dict(obsidian=[dict(ref='a.md', text='Acme dato')]*2)
        self.assertEqual(self.told(NOW), 'filed')
        self.assertEqual(self.posts[0].count('Acme dato'), 1)

    def test_nothing_optional_can_stop_the_brief(self):
        self.add(due=NOW+3600)
        def broken(*a):
            raise RecursionError
        self.assertEqual(self.told(NOW, radar=broken, health=broken), 'filed')
        (self.root/'radar-sources').write_text('['*200000)
        self.assertEqual(self.told(NOW+DAY-DAY, health=lambda now, budget: problems(self.root, self.root, now, budget)), 'idle')
        self.assertIsNotNone(problems(self.root, self.root, NOW))

    def test_optional_parts_leave_time_to_deliver(self):
        self.add(due=NOW+3600)
        asked = []
        def optional(name):
            return lambda *a: asked.append((name, a[-1]))
        for day, (left, expected) in enumerate(((90, ['health', 'radar']), (30, ['health', 'radar']), (15, []))):
            asked.clear()
            self.told(NOW+day*DAY, left=lambda: left, health=optional('health'), radar=optional('radar'))
            self.assertEqual([name for name, _ in asked], expected, left)
            for name, budget in asked:
                if name == 'radar':
                    self.assertLessEqual(budget, min(24, left-20))


class Terms(unittest.TestCase):
    def test_names_first_then_the_words_that_tell_it_apart(self):
        for title, query in (('Preparar las cuatro maquetas del Science Day de Initech Inc', 'initech|science'),
                             ('Enviar ACME revisado a Globex esta semana', 'acme|globex'),
                             ('Pagar predial de la casa', 'pagar predial'), ('Constancia anual ante el IMSS', 'imss'),
                             ('Ordenar el archivo de Umbrella con Eva', 'eva'), ('Terminar el pendiente', '')):
            self.assertEqual(radar.terms(title), query, title)


if __name__ == '__main__':
    unittest.main()
