"""Following a matter until the owner closes it: when to ask again, when to stop, and why.

Only rules, no clock, no files and no sending. What was asked is read from the receipts, so nothing here keeps a
second memory of it. Pulse asks; the panel and the prompt show the same plan.
"""
from collections import namedtuple
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from . import settings

ZONE = ZoneInfo(settings.values['timezone'])
HOUR, DAY = 3600, 86400
OPENS, CLOSES = 10, 20   # hours of the day in which it may ask
TIMES = 3                # questions that reached him without an answer; then it stops
TRIES = 6                # the same, counting those nobody confirmed
OLD = 7*DAY              # what ended longer ago is not brought up for the first time
DAILY, APART, TOGETHER = 3, 2*HOUR, 3   # messages a day, seconds between them, matters in each

# at: when it may ask next, or None. asked: questions filed in this round. last: whether the next one is the last.
Plan = namedtuple('Plan', 'at asked last token why')


def when(at):
    return datetime.fromtimestamp(at, ZONE).strftime('%d/%m %H:%M')


def awake(at):
    """The same moment, or the next one inside the hours in which it may ask."""
    local = datetime.fromtimestamp(at, ZONE)
    if OPENS <= local.hour < CLOSES:
        return at
    day = local+timedelta(days=local.hour >= CLOSES)
    return day.replace(hour=OPENS, minute=0, second=0, microsecond=0).timestamp()


def followed(row):
    """Reminders already delivered and promises without a date ahead. A series asks by itself; goals come later."""
    return (row['kind'] in ('reminder', 'commitment') and not row.get('delivery_owner') and not row.get('repeat')
            and not row.get('due') and row.get('feedback') != 'irrelevant'
            and (row['state'] == 'waiting' or row['state'] == 'open' and row['kind'] == 'commitment'))


def plan(row, receipts, now):
    """What comes next for this matter, or None when it is not followed. ``receipts`` is sid -> (status, at)."""
    if not followed(row):
        return None
    third = row.get('actor') == 'third'
    ended, check = row.get('last_due'), row.get('check')
    if check and check > (ended or 0):
        start, first, why = check, check, 'me dijiste que todavía no'
    elif ended:
        start, first, why = ended, ended+(DAY if third else 3*HOUR), 'te lo recordé el '+when(ended)
    else:
        start = row.get('created') or 0
        # The Brief may have named it already: that counts as the last time it was brought up.
        named = [at for sid, (_, at) in receipts.items() if sid.startswith(f"highlight:{row['id']}:")]
        first = max([start, *named])+(3 if third else 2)*DAY
        why = ('lo esperas desde el ' if third else 'lo anotaste el ')+when(start)
    base = f"follow:{row['id']}:{int(start)}:"
    asked = sorted((at, status) for sid, (status, at) in receipts.items() if sid.startswith(base))
    reached = sum(status == 'filed' for _, status in asked)
    token = base+str(len(asked)+1)
    if reached >= TIMES or len(asked) >= TRIES:
        return Plan(None, reached, True, token, f'pregunté {reached} veces sin respuesta y ya no insisto')
    if asked:
        waits = (3*DAY, 7*DAY) if third else (DAY, 3*DAY)
        first = asked[-1][0]+waits[min(len(asked), 2)-1]
        why += ', y te pregunté el '+when(asked[-1][0])
    elif not check and now-first > OLD:
        return Plan(None, 0, False, token, 'es de hace más de una semana y no quise revivirlo')
    return Plan(awake(first), reached, reached == TIMES-1, token, why)


def shown(cite):
    at = when(cite['at'])
    return f"{cite['text']} el {at[:5] if cite['ref'].startswith('note:') else at}"  # a note only has a day


def proved(row, files):
    """What last showed this matter done, unless he said it was something else."""
    cite = files[0]['cite'] if files and files[0]['verdict'] == 'done' else None
    return cite if cite and cite['ref'] not in (row.get('rejected') or ()) else None


def drafted(files):
    """The last draft kept for this matter: None when it was never tried, '' when it needs none."""
    return next((file['draft'] for file in files if file.get('draft') is not None), None)


def question(row, step, cite=None):
    third = row.get('actor') == 'third'
    if cite:
        return f'parece que ya quedó: {shown(cite)}. ¿Lo cierro?'+' No volveré a preguntar.'*step.last
    if step.last:
        return '¿lo dejamos? No volveré a preguntar.'
    if step.asked:
        return 'que yo sepa, sigue pendiente. '+('¿Ya se resolvió?' if third else '¿Ya quedó, o lo movemos?')
    return '¿ya se resolvió?' if third else '¿ya quedó?'


def room(receipts, now):
    """The key of the next message today, or None while there is no room for one."""
    base = f'followday:{datetime.fromtimestamp(now, ZONE).date()}:'
    sent = [at for sid, (_, at) in receipts.items() if sid.startswith(base)]
    if awake(now) != now or len(sent) >= DAILY or sent and now-max(sent) < APART:
        return None
    return base+str(len(sent)+1)


def origin(row):
    ref = row.get('origin') or ''
    made = ' el '+when(row['created']) if row.get('created') else ''
    if row.get('legacy'):
        return 'Viene de Hyperactive.'
    if ref.startswith('tool:'):
        return f'Se lo pediste al asistente{made}.'
    if ref.startswith('manual:'):
        return f'Se agregó a mano{made}.'
    return f'Lo dijiste en un chat privado{made}.' if row.get('source') else f'Se guardó{made}.'


def explain(row, history, receipts, now, files=()):
    """Why this matter speaks: where it came from, what was sent, and what comes next."""
    lines = [f"«{row['text']}»", origin(row)]
    if row.get('why'):
        lines.append('Motivo: '+row['why'])
    told = []
    for old in history:
        status, _ = receipts.get(old.get('ref'), (None, 0))
        if status and old.get('last_due'):
            told.append((old['last_due'], 'Te lo recordé el '+when(old['last_due']), status))
    for sid, (status, at) in receipts.items():
        if sid.startswith(f"follow:{row['id']}:"):
            told.append((at, 'Te pregunté el '+when(at), status))
    for _, line, status in sorted(told)[-8:]:
        lines.append(line+('.' if status == 'filed' else ', sin poder confirmar que llegara.'))
    for file in files[:3]:
        looked = ', '.join(dict(mail='correo', chats='chats', notes='notas')[s]+('' if good else ' (no pude leerlo)') for s, good in file['looked'].items())
        if looked:
            cite = file['cite']
            verdict = ('encontré que '+shown(cite)+(', pero me dijiste que no era eso' if cite['ref'] in (row.get('rejected') or ()) else '')
                       if cite else 'encontré algo que podría tener que ver, pero no pude comprobarlo' if file.get('pending') else 'nada mostró que ya estuviera')
            lines.append(f"Busqué el {when(file['at'])} en {looked}: {verdict}.")
    if drafted(files):
        lines.append('Tienes un borrador: /initiative borrador '+row['id']+'.')
    step = plan(row, receipts, now)
    if row.get('due'):
        lines.append('Próximo aviso: '+when(row['due'])+'.')
    elif row['state'] == 'clarify':
        lines.append('No tengo próximo aviso: no entendí cuándo.')
    elif step and settings.values['followups']:
        lines.append(f'Próxima pregunta: {when(max(step.at, awake(now)))}, porque {step.why}.' if step.at else f'No volveré a preguntar: {step.why}.')
    else:
        lines.append('No tengo nada más programado.')
    return '\n'.join(lines)


def agenda(rows, receipts, now):
    """What comes next, what waits for an answer, and what it no longer asks about."""
    ahead, waiting, stopped = [], [], []
    for row in rows:
        name = f"«{row['text'][:80]}»"
        if row.get('due') and row['state'] in ('open', 'waiting'):
            ahead.append((row['due'], f"{when(row['due'])} · {name}"))
            continue
        step = plan(row, receipts, now) if settings.values['followups'] else None
        if step and step.at:
            at = max(step.at, awake(now))
            ahead.append((at, f'{when(at)} · preguntar por {name}'))
            if step.asked:
                waiting.append((at, name))
        elif step:
            stopped.append((0, name))
    out = []
    for title, found in (('Próximo', ahead), ('Esperando tu respuesta', waiting), ('Ya no pregunto', stopped)):
        if found:
            found.sort()
            out.append('\n'.join([title+':', *('- '+line for _, line in found[:10]), *([f'- Y {len(found)-10} más.'] if len(found) > 10 else [])]))
    return '\n\n'.join(out) or 'No tengo nada programado.'
