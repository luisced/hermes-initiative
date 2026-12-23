"""Whether the owner's routines still do their work. Reads the scheduler's own records and changes nothing."""
from collections import namedtuple
from contextlib import closing
from datetime import datetime
import json
import os
import sqlite3
import time
from initiative import settings
from initiative.daily import identity
from ops.daily_intent import ZONE
from ops.daily_worker import quiet_window

Routine = namedtuple('Routine', 'job label every optional', defaults=(False,))
# `more` holds the tokens of everything else the same line tells.
Problem = namedtuple('Problem', 'name token text more', defaults=((),))
# Only the routines this installation has: setup writes their ids. The last two belong to other plugins.
ROUTINES = {name: Routine(settings.values['jobs'][name], *rest) for name, rest in dict(
    conversations=('Conversaciones', 900),
    pulse=('Pulse', 300),
    brief=('Brief', None),
    mail=('Mail', 300),
    hyperactive=('Hyperactive', 300, True)).items() if name in settings.values['jobs']}
MAIL = settings.values['mail_queue']
ASLEEP = 1200       # longer than this without any routine means the computer was off
STUCK = 10          # attempts over the same message
AGAIN = 7*86400     # an incident whose start is forgotten is told again after this
RADAR = dict(calendar='sin poder leer tu calendario', meetings='sin poder leer tus reuniones',
             mail='sin poder leer tu correo', notes='sin poder leer tus notas', chats='sin poder leer tus chats',
             judge='sin poder usar el modelo', memory='sin poder consultar tu memoria', radar='sin poder preparar tus metas')
BROKEN = (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError, sqlite3.Error)
SMALL = 65536
LARGE = 4 << 20     # the scheduler's list of jobs


def problems(home, root, now, budget=4):
    """What stopped, each with a token that stays the same during one incident. Never longer than its seconds."""
    out, end = [], time.monotonic()+min(4, budget)
    for part in (_quiet_hours, _schedule, _brief_receipt, _mail_queue, _radar_sources):
        if time.monotonic() >= end:
            break
        try:
            out += part(home, root, now, end)
        except BROKEN as error:
            note(root, now, part.__name__, error)
    return list({p.name: p for p in reversed(out)}.values())[::-1]


def note(root, now, part, error):
    # A broken record is noted once an hour, not every five minutes.
    path, line = root/'daily-errors', f'health{part} {type(error).__name__}'
    try:
        for old in _tail(path) if path.exists() else ():
            at, _, rest = old.partition(' ')
            if rest == line and at.isdigit() and now-int(at) < 3600:
                return
        with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), 'a') as log:
            print(int(now), line, file=log)
    except (OSError, ValueError):
        pass


def _read(path, end):
    end = min(end, time.monotonic()+2)
    db = sqlite3.connect(path.as_uri()+'?mode=ro', uri=True, timeout=max(0, min(1, end-time.monotonic())))
    db.execute('PRAGMA query_only=ON')
    # `timeout` only bounds the wait for a lock; this bounds the reading itself.
    db.set_progress_handler(lambda: time.monotonic() > end, 10000)
    return closing(db)


def record(path, most=SMALL):
    """A JSON record of a known size. One that grew or broke is no record."""
    with path.open('rb') as handle:
        raw = handle.read(most+1)
    try:
        row = json.loads(raw) if len(raw) <= most else None
    except RecursionError:
        row = None
    if not isinstance(row, dict):
        raise ValueError('record')
    return row


def _tail(path):
    with path.open('rb') as handle:
        handle.seek(max(0, os.fstat(handle.fileno()).st_size-SMALL))
        return handle.read(SMALL).decode(errors='replace').splitlines()


def _at(text):
    return datetime.fromisoformat(text).timestamp()


def _clock(at):
    return datetime.fromtimestamp(at, ZONE).strftime('%d/%m %H:%M')


def _told(root, prefix, now, end):
    """The incident told lately. Hermes forgets old runs, so a long one loses the run it started from."""
    path = root/'daily.sqlite'
    if not path.exists():
        return None
    with _read(path, end) as db:
        row = db.execute('SELECT sid FROM receipts WHERE sid GLOB ? AND at>? ORDER BY at DESC LIMIT 1',
                         (prefix+'[0-9]*', now-AGAIN)).fetchone()
    return row and row[0]


def _schedule(home, root, now, end):
    jobs = {j['id']: j for j in record(home/'cron/jobs.json', LARGE)['jobs']}
    with _read(home/'cron/executions.db', end) as db:
        def ask(*query):
            # Each query may wait for a lock, so the time left is checked before every one.
            if time.monotonic() >= end:
                raise TimeoutError
            return db.execute(*query)
        runs = {name: [(status, _at(claimed)) for status, claimed in ask(
            'SELECT status,claimed_at FROM executions WHERE job_id=? ORDER BY claimed_at DESC LIMIT 400', (r.job,))]
            for name, r in ROUTINES.items()}
        last = {name: ask("SELECT max(claimed_at) FROM executions WHERE job_id=? AND status='completed'", (r.job,)).fetchone()[0]
                for name, r in ROUTINES.items()}
    seen = sorted((at for rows in runs.values() for _, at in rows if at <= now), reverse=True)
    awake = now
    for at in seen:
        if awake-at > ASLEEP:
            break
        awake = at
    morning = datetime.fromtimestamp(now, ZONE).replace(hour=8, minute=0, second=0, microsecond=0).timestamp()
    out = []
    for name, routine in ROUTINES.items():
        job = jobs.get(routine.job)
        good = last[name] and _at(last[name])
        def token(prefix, since):
            # Without its last good run, the day it is seen names it: an old date could be one already told.
            return f'{prefix}{int(since)}' if good is not None else _told(root, prefix, now, end) or f'{prefix}{int(now//86400*86400)}'
        if job is None:
            if not routine.optional:
                out.append(Problem(name, token(f'health:{name}:gone:', good or 0), f'{routine.label}: la rutina ya no existe.'))
            continue
        # Paused by hand is a decision, not a failure.
        if not job.get('enabled', True) or job.get('state') == 'paused':
            continue
        since = max(good or 0, _at(job['created_at']))
        if routine.every:
            if now-max(since, awake) > max(3*routine.every, 1800):
                out.append(Problem(name, token(f'health:{name}:', since), f'{routine.label}: no termina bien desde el {_clock(since)}.'))
        elif now-morning > 3600 and since < morning and any(morning <= at < morning+4*3600 for at in seen):
            out.append(Problem(name, f'health:{name}:{int(morning)}', f'{routine.label}: hoy no llegó.'))
    return out


def _brief_receipt(home, root, now, end):
    path = root/'engine-events'
    if not path.exists():
        return []
    today, last = datetime.fromtimestamp(now, ZONE).date(), None
    for line in _tail(path)[-600:]:
        at, engine, status = line.split(maxsplit=2)
        if engine == 'brief' and datetime.fromtimestamp(int(at), ZONE).date() == today and status in ('filed', 'unknown'):
            last = status
    return [Problem('brief', f'health:brief:unknown:{today}', 'Brief: no pude confirmar que llegara al Inbox.')] if last == 'unknown' else []


def _radar_sources(home, root, now, end):
    path = root/'radar-sources'
    if not path.exists():
        return []
    # One bad morning is the network. Three are a connection that needs him.
    return [Problem('radar-'+name, f"health:radar-{name}:{row['since']}", f'Radar: llevo tres días {RADAR[name]}.')
            for name, row in record(path).items() if name in RADAR and len(row['days']) >= 3]


def _quiet_hours(home, root, now, end):
    try:
        quiet_window(root)
    except ValueError:
        changed = int((root/'quiet-hours').lstat().st_mtime)
        return [Problem('quiet', f'health:quiet:{changed}', 'Horas de silencio: no las entiendo y no las aplico. El formato es 22:00-07:00.')]
    return []


def _mail_queue(home, root, now, end):
    path = MAIL and home/MAIL
    if not path or not path.exists():
        return []
    with _read(path, end) as db:
        rows = db.execute("SELECT ref,max(attempts) FROM queue WHERE state<>'unsupported' AND attempts>=? GROUP BY ref ORDER BY 2,ref LIMIT 200", (STUCK,)).fetchall()
    # Every run ends well while one message is tried forever. Each names itself: solving another is no news.
    tokens = ['health:mail:stuck:'+identity(ref) for ref, _ in rows]
    return [Problem('mail', tokens[0], f'Mail: {len(rows)} correo atorado.' if len(rows) == 1 else f'Mail: {len(rows)} correos atorados.',
                    tuple(tokens[1:]))] if rows else []
