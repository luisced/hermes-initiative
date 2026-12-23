"""What the Brief adds to live goals: what is coming, what moved, what was left open.

Only the Brief reads outside, only about a goal or commitment of this week, and only by its own subject.
It writes nothing outside, sends nothing and changes no item. A file named `radar-off` turns it off.
"""
from collections import namedtuple
from datetime import datetime
import json
import os
import re
import time
from initiative import settings
from initiative.daily import identity
from ops.daily_health import record
from ops.daily_intent import ZONE
from ops.daily_radar_readers import MONTHS, SOURCES, WEEK, clip, text
from ops.desktop_context import words
from ops.private_tick import GENERIC, SKIP

Packet = namedtuple('Packet', 'lines keys counts', defaults=((), (), {}))
DAYS = 'lun mar mié jue vie sáb dom'.split()
ERRANDS = set('tramite sat renovar licencia pasaporte placas visa notario notaria'.split())
COMMON = SKIP | GENERIC | {w for name in (settings.values['assistant'], *settings.values['common_words']) for w in words(name)}     # in too many titles to tell anything apart


def terms(title):
    """Names tell a goal apart, and any of them will do. Without names, its two longest words together."""
    raw = re.findall(r'[^\W_]+', title)
    names = set() if title.isupper() else {
        words(w)[0] for n, w in enumerate(raw) if w.isupper() and len(w) >= 3 or n and w[0].isupper() and len(w) >= 3}-COMMON
    if names:
        return '|'.join(sorted(sorted(names, key=lambda w: (-len(w), w))[:2]))
    rest = sorted({w for w in words(title) if len(w) >= 4 and w.isalpha()}-COMMON, key=lambda w: (-len(w), w))[:2]
    return ' '.join(sorted(rest)) if len(rest) == 2 else ''


def wanted(row, now):
    due, waiting = row.get('due'), row.get('state') == 'waiting'
    return (row.get('kind') in ('goal', 'commitment') and (waiting or row.get('state') == 'open')
            and not row.get('delivery_owner') and row.get('feedback') != 'irrelevant'
            and (now < due <= now+WEEK if due is not None else 0 <= now-row.get('created', 0) <= (4*WEEK if waiting else WEEK)))


def collect(store, now, read, *, live=lambda: True, budget=24, monotonic=time.monotonic):
    """Every outside read happens with no database open."""
    root = store.path.parent
    def on():
        return live() and not any(os.path.lexists(root/name) for name in ('stop', 'radar-off'))
    if not on():
        return Packet()
    with store.db() as db:
        # Only what surely reached him counts as told, and when.
        used = dict(db.execute("SELECT sid,at FROM receipts WHERE sid LIKE 'radar:%'"))
    deadline, counts, found = monotonic()+budget, {}, []
    for row in sorted((r for r in store.items() if wanted(r, now)), key=lambda r: r.get('due') or float('inf')):
        if len(found) == 3:
            break
        try:
            title, query, facts = text(row['text']), terms(row['text']), {}
        except ValueError:
            continue
        for source in SOURCES if query else ():
            if (source == 'obsidian' and 'obsidian:' not in row.get('why', '')+row['text']
                    or source == 'memory' and any(facts.values())):
                continue
            left = deadline-monotonic()
            if left < .5 or not on():
                break
            good = counts.setdefault(source, [0, 0])
            try:
                answer = read(source, row, query, now, min(6, left))
                facts[source] = [f for f in answer if 'failed' not in f]
                good[len(facts[source]) != len(answer)] += 1
            except Exception:
                good[1] += 1
        line, keys = compose(row, title, facts, used, now)
        if line:
            found.append((row, line, keys))
    rows = store.items()
    found = [f for f in found if f[0] in rows] if on() else []
    return Packet(tuple(f[1] for f in found), tuple(k for f in found for k in f[2]), counts)


def compose(row, title, facts, used, now):
    """One line for one goal, or none when he already knows all of it."""
    today, parts, seen, fresh, going = datetime.fromtimestamp(now, ZONE).date(), [], set(), [], False
    for event in facts.get('calendar', ()):
        same = (event['text'], event['start'], event['end'])
        if same in seen:
            continue
        seen.add(same)
        at = datetime.fromtimestamp(event['start'], ZONE)
        ends = datetime.fromtimestamp(event['end']-bool(event.get('day')), ZONE)
        base = 'radar:'+identity(row['id']+event['ref'])+':'
        told = base+f"{int(event['start'])}-{int(event['end'])}"
        # The last version he was told, not any he ever was: going back to an earlier hour is a change too.
        last = max((k for k in used if k.startswith(base) and ':' not in k[len(base):]), key=used.get, default=None)
        keys = [told]
        say = f"{clip(event['text'], 80)}, {DAYS[at.weekday()]} {at.day} {MONTHS[at.month-1]}"+('' if event.get('day') else at.strftime(' %H:%M'))
        if last not in (None, told):
            say = 'cambió: '+say
            if last.startswith(told.rpartition('-')[0]+'-'):
                say += f' hasta el {ends.day} {MONTHS[ends.month-1]}' if event.get('day') else ends.strftime(' a %H:%M')
        if event.get('clash'):
            keys.append(told+':'+identity(event['clash']))
            say += ', se encima con '+clip(event['clash'], 60)
        if at.date() == today:
            keys.append(told+':day')
            going = True
        parts.append((say, [k for k in keys if k not in used or k == told != last]))
    if parts and set(words(title)) & ERRANDS:
        parts[-1] = (parts[-1][0]+'; confirma requisitos y estado antes de ir', parts[-1][1])
    for source, label, limit in (('meetings', '', 300), ('obsidian', 'en tu nota: ', 160), ('memory', 'en tu memoria: ', 160)):
        for fact in facts.get(source, ()):
            # Memory is a last resort: once for each goal, whatever it finds next time.
            key = 'radar:'+identity(row['id']+(source if source == 'memory' else fact['ref']+fact['text']))
            if key in seen:
                continue
            seen.add(key)
            parts.append((label+clip(fact['text'], limit), [] if key in used else [key]))
    fresh = [k for _, keys in parts for k in keys]
    if not fresh:
        return None, []
    # On the day itself he gets everything again, together.
    return f"• Para «{clip(title, 80)}»: "+'; '.join(say for say, keys in parts if keys or going)+f" [{row['id']}]", fresh


def prepare(store, now, live, read, budget=24):
    """Whatever happens here, the ordinary Brief goes out."""
    packet, root = Packet(counts=dict(radar=[0, 1])), store.path.parent
    try:
        packet = collect(store, now, read, live=live, budget=budget)
    except Exception:
        pass
    try:
        remember(root, packet.counts, now)
    except Exception:
        pass
    return packet


def remember(root, counts, now):
    """The days each source has failed in a row, for the health check."""
    path, today = root/'radar-sources', str(datetime.fromtimestamp(now, ZONE).date())
    try:
        state = record(path)
    except (OSError, ValueError):
        state = {}
    before = json.dumps(state)
    if set(counts) & set(SOURCES) and 'radar' not in counts:
        state.pop('radar', None)
    for source, (good, bad) in counts.items():
        if good:
            state.pop(source, None)
        elif bad:
            row = state.get(source)
            if not isinstance(row, dict) or not isinstance(row.get('days'), list):
                row = dict(since=int(now), days=[])
            state[source] = dict(row, days=sorted({*row['days'], today})[-3:])
    if json.dumps(state) != before:
        fresh = root/'radar-sources.new'
        with open(os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as out:
            json.dump(state, out)
        os.replace(fresh, path)
