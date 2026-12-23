"""/initiative: what is pending, settled with a tap in the owner's own chat.

Typing only chooses what to look at. Every change comes from a button the owner
pressed, and is saved only if the item is still as it was shown.
"""
from datetime import datetime, timedelta
import os
from pathlib import Path
import sqlite3
import time

from . import follow, settings
from .daily import Store, identity
from .private_tools import OPEN, ROOT, WAIT, ZONE, words
from .timebase import worker_lock

PAGE = 3
MORE = 'more'
LISTED = 15
KINDS = dict(goal='Meta', commitment='Compromiso', promise='Promesa', decision='Decisión', review='Revisión',
             card='Por decidir', reminder='Recordatorio', checkin='Seguimiento', waiting='En espera')


def _when(due):
    return datetime.fromtimestamp(due, ZONE).strftime('%d/%m %H:%M')


def _label(row):
    text = row['text'] if len(row['text']) <= 60 else row['text'][:59]+'…'
    if row.get('due'):
        return text+' · '+_when(row['due'])
    if row['state'] == 'uncertain':
        return text+' · entrega sin confirmar'
    return text+' · falta la hora'*(row['state'] == 'clarify' and row['kind'] == 'reminder')


def _labels(rows):
    names = [_label(row) for row in rows]
    return [name+' · '+row['id'][:6] if names.count(name) > 1 else name for name, row in zip(names, rows)]


class Panel:
    def __init__(self, home, owner, ask, can, *, clock=time.time, wait=WAIT):
        self.root = Path(home).joinpath(*ROOT)
        self.owner, self.ask, self.can, self.clock, self.wait = owner, ask, can, clock, wait

    def run(self, text):
        try:
            closed = self.closed()
            if closed:
                return closed
            store = Store(self.root, self.owner) if (self.root/'daily.sqlite').exists() else None
            said = words(text or '')
            if store and said == ['proximo']:
                return follow.agenda(self.mine(store), store.receipts(), self.clock())
            if store and said[:2] == ['por', 'que']:
                return self.why(store, said[2:])
            if store and said[:1] == ['borrador']:
                found = self.draft(store, said[1:])
                if found:
                    return found
            return self.browse(store, said)
        except BlockingIOError:
            return 'Initiative está ocupado; inténtalo en un momento.'
        except (OSError, sqlite3.Error, ValueError):
            return 'Initiative no está disponible ahora.'

    def closed(self):
        if not all(os.path.lexists(self.root/part) for part in ('enabled', 'daily-start', 'lock')):
            return 'Initiative no está disponible ahora.'
        return 'Initiative está en pausa.' if os.path.lexists(self.root/'stop') else None

    @staticmethod
    def mine(store):
        return [x for x in store.items() if x['state'] in OPEN+('held', 'uncertain') and not x.get('delivery_owner')]

    def why(self, store, said):
        """The matter it names, or the last one that was brought up."""
        receipts, found = store.receipts(), []
        for row in self.mine(store):
            history = store.history(row['id'])
            told = [at for sid, (_, at) in receipts.items() if sid.startswith(f"follow:{row['id']}:")]
            told += [receipts[old['ref']][1] for old in history if old.get('ref') in receipts]
            if row['id'] in said or said and set(said) <= set(words(row['text'])) or not said and told:
                found.append((max(told, default=0), row, history))
        if not found:
            return 'No encontré nada pendiente con ese nombre.' if said else 'Todavía no te he avisado de nada que siga pendiente.'
        _, row, history = max(found, key=lambda x: x[0])
        text = follow.explain(row, history, receipts, self.clock(), store.files(row['id']))
        return text+(f'\n\nHay {len(found)-1} más con ese nombre.' if said and len(found) > 1 else '')

    def draft(self, store, said):
        """The one it names, or the newest. None when a matter is itself called «borrador…» and there is no draft of it."""
        found = []
        for row in self.mine(store):
            files = store.files(row['id'])
            text = follow.drafted(files)
            if text and (not said or row['id'] in said or set(said) <= set(words(row['text']))):
                found.append((max(f['at'] for f in files if f.get('draft') == text), row['text'], text))
        if found:
            _, name, text = max(found)
            return f'Borrador para «{name}»\n\n{text}\n\nNo se lo envié a nadie.'+f'\n\nHay {len(found)-1} más.'*(len(found) > 1)
        named = any(set(['borrador', *said]) <= set(words(row['text'])) for row in self.mine(store))
        return None if named else 'No tengo un borrador de eso. Pídeselo al asistente en el chat.'

    def browse(self, store, said):
        suggested = said[:1] == ['sugerencias']
        states = ('suggested',) if suggested else OPEN+('held', 'uncertain')
        rows = [x for x in (store.items() if store else ()) if x['state'] in states and not x.get('delivery_owner')]
        rows.sort(key=lambda x: (x.get('due') is None, x.get('due') or -x.get('created', 0)))
        said = said[suggested:]
        if said:
            rows = [x for x in rows if x['id'] in said or set(said) <= set(words(x['text']))]
            if not rows:
                return 'No encontré nada pendiente con ese nombre.'
        if not rows:
            return 'No hay sugerencias.' if suggested else 'No tienes nada pendiente.'
        if not self.can():
            lines = [f"- {KINDS.get(x['kind'], x['kind'])}: {_label(x)} [{x['id']}]" for x in rows[:LISTED]]
            return '\n'.join(lines+([f'Y {len(rows)-LISTED} más.'] if len(rows) > LISTED else []))
        row = rows[0] if said and len(rows) == 1 else self.pick(rows)
        return self.settle(store, row) if row else 'Sin cambios.'

    def pick(self, rows):
        names = _labels(rows)
        for start in range(0, len(rows), PAGE):
            page = [dict(value=row['id'], label=name, description=KINDS.get(row['kind'], row['kind']))
                    for row, name in zip(rows[start:start+PAGE], names[start:start+PAGE])]
            if start+PAGE < len(rows):
                page.append(dict(value=MORE, label='Ver más'))
            value = self.ask('¿Cuál?', page)
            if value != MORE:
                return next((row for row in rows if row['id'] == value), None)
        return None

    def options(self, row, cite=None):
        """Label, what is told afterwards, and the change each button makes."""
        drop = ('Descartar', 'Descartado', dict(state='cancelled', due=None))
        if row['state'] == 'suggested':
            # What someone else owes waits for them; what the owner owes is the owner's to do.
            keep = dict(kind='commitment', actor='third', state='waiting') if row['kind'] == 'waiting' else dict(state='open')
            return [('Sí, seguirlo', 'Lo sigo', keep), drop]
        if row['kind'] == 'card' and row.get('options'):
            out = [(o+(' (recomendada)' if o == row.get('recommendation') else ''), 'Elegiste «'+o+'»',
                    dict(state='closed', answer=o, due=None)) for o in row['options']]
            return out+[drop] if len(out) <= PAGE else out
        if row['kind'] == 'goal':
            return [('Cumplida', 'Meta cumplida', dict(state='closed', due=None)), drop]
        if row.get('repeat') and row.get('due'):
            # Moving one day of a series would move all the following ones.
            skip = row['due']+row['repeat']
            return [('Saltar la próxima', 'Vuelve el '+_when(skip), dict(state='open', due=skip)),
                    ('Dejar de repetir', 'Ya no se repite', dict(state='cancelled', due=None))]
        now = self.clock()
        tomorrow = (datetime.fromtimestamp(now, ZONE)+timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)
        if follow.followed(row) and settings.values['followups']:
            third = row.get('actor') == 'third'
            again = follow.awake(now+(3 if third else 1)*follow.DAY)
            return [('Ya se resolvió' if third else 'Ya quedó', 'Cerrado', dict(state='closed', due=None)),
                    ('No era eso', 'Te vuelvo a preguntar el '+_when(again),
                     dict(check=again, rejected=[*(row.get('rejected') or ()), cite['ref']])) if cite else
                    ('Todavía no', 'Te vuelvo a preguntar el '+_when(again), dict(check=again)),
                    ('Recuérdamelo mañana', 'Te aviso el '+_when(tomorrow.timestamp()), dict(state='open', due=tomorrow.timestamp())),
                    drop]
        return [('Hecho', 'Hecho', dict(state='closed', due=None)),
                ('En una hora', 'Te aviso el '+_when(now+3600), dict(state='open', due=now+3600)),
                ('Mañana', 'Te aviso el '+_when(tomorrow.timestamp()), dict(state='open', due=tomorrow.timestamp())), drop]

    def settle(self, store, row):
        cite = follow.proved(row, store.files(row['id'])) if follow.followed(row) else None
        options = self.options(row, cite)
        value = self.ask(_label(row)+(' · '+follow.shown(cite) if cite else ''), [dict(value=str(n), label=label) for n, (label, _, _) in enumerate(options)])
        if value is None:
            return 'Sin cambios.'
        _, told, change = options[int(value)]
        with worker_lock(self.root, self.wait, lambda: True) as valid:
            now = next((x for x in store.items() if x['id'] == row['id']), None)
            if now != row:
                return 'Eso cambió mientras elegías; no toqué nada.'
            if not valid() or self.closed():
                return 'Initiative está en pausa.'
            store.ingest(dict(change, ref='panel:'+identity(f"{row['id']}:{row['version']}"),
                              target=row['id'], expected=row['version']))
        return f"Listo. {told}: {row['text']}"
