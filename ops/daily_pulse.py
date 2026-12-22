"""Local engines. Host holds the daily lock and supplies owner validation and private post."""
from datetime import datetime
from initiative.daily import Store, identity
from ops.daily_intent import ZONE
from ops.daily_worker import cycle, quiet_status
from ops.daily_health import note
from ops.daily_control import clean

LABELS={'goal':'Meta sin avances','commitment':'Compromiso','promise':'Promesa del asistente',
        'decision':'Revisión','review':'Revisión','card':'Por decidir','reminder':'Recordatorio',
        'checkin':'Seguimiento'}
RESERVE=20  # seconds kept to deliver


def candidates(store, now, local, engine):
    rows=store.items()
    touched={}
    with store.db() as db:
        for key,stamp in db.execute('SELECT id,max(at) FROM journal WHERE version>1 GROUP BY id'):
            touched[key]=stamp
        used={r[0] for r in db.execute("SELECT sid FROM receipts WHERE sid LIKE 'highlight:%'")}
    for x in rows:
        if x.get('parent'):
            parent=x['parent']
            touched[parent]=max(touched.get(parent,0),x.get('created',0),touched.get(x['id'],0))
    for x in rows:
        kind=x['kind']; due=x.get('due'); key=x['id']
        if x.get('delivery_owner') or kind not in LABELS or x['state'] not in ('open','waiting') or x.get('feedback')=='irrelevant':
            continue
        age=now-max(touched.get(key,0),x.get('created',now))
        token='highlight:'+key+':'+str(x['version'])
        if token in used:continue
        if due is not None:
            if engine!='brief' or due<=now or datetime.fromtimestamp(due,ZONE).date()!=local.date():continue
            # A scheduled reminder is delivered by Pulse, not echoed by Brief.
            if kind in ('reminder','checkin'):continue
            rank=0
        elif kind=='card' and age>=3600:rank=1
        elif kind in ('commitment','promise') and age>=86400:rank=2
        elif kind=='goal' and age>=259200:rank=3
        else:continue
        try:text=clean(x['text'])
        except ValueError:continue
        label='Esperando respuesta' if x.get('actor')=='third' else LABELS[kind]
        if due:label+=' '+datetime.fromtimestamp(due,ZONE).strftime('%H:%M')
        yield rank,due or -age,key,token,f'• {label}: {text[:130]} [{key}]'


def run(root,owner,engine,now,post,current,*,clock=None,legacy=None,health=None,radar=None,left=lambda:100):
    """`left` tells the seconds until this run loses its permission to deliver."""
    if engine not in ('pulse','brief'):raise ValueError('engine')
    clock=clock or (lambda: now)
    def live():return not (root/'stop').exists() and current()
    if not live():return 'paused'
    local=datetime.fromtimestamp(now,ZONE)
    if engine=='brief' and not 8<=local.hour<12:return 'outside'
    if engine=='pulse':
        if legacy:legacy.sync(Store(root,owner),now)
        result=cycle(root,owner,[],now,post,live,clock=clock,claim=legacy and legacy.claim)
        if result:return result
        if not 10<=local.hour<20:return 'idle'
    else:
        status=quiet_status(root,now)
        if status:return status
    store=Store(root,owner)
    today='initiative-'+identity(f'{owner}:{engine}:{local.date()}')
    def known(key):
        with store.db() as db:return db.execute('SELECT 1 FROM receipts WHERE sid=?',(key,)).fetchone()
    if engine=='brief' and known(today):return 'idle'
    def extra(part,*args):
        # Health and Radar only add. They keep off the time needed to deliver, and what breaks in them stays there.
        try:return part(*args) if part and left()>RESERVE else None
        except Exception as error:note(root,now,'_extra',error)
    broken=[p for p in extra(health,now,left()-RESERVE) or () if p.name!=engine and not all(map(known,(p.token,*p.more)))]
    take=5 if engine=='brief' else 1
    # A broken routine goes on its own: it must not use up the one highlight of the day.
    picks=[] if broken and engine=='pulse' else sorted(candidates(store,now,local,engine))[:take]
    found=extra(radar,store,now,live,min(24,left()-RESERVE)) if engine=='brief' else None
    if not picks and not broken and not (found and found.lines):return 'idle'
    keys=[t for t in dict.fromkeys(t for p in broken for t in (p.token,*p.more)) if not known(t)]+[p[-2] for p in picks]
    if engine=='brief':heading='Tu día · '+local.strftime('%d/%m')
    else:heading='Algo dejó de funcionar' if broken else 'Seguimiento pendiente'
    sid='initiative-'+identity(f'{owner}:health:{keys}') if broken and engine=='pulse' else today
    body=heading+'\n\n'+'\n'.join(['• '+p.text for p in broken]+[p[-1] for p in picks])
    if found and found.lines:
        body+='\n'*(1+bool(picks or broken))*bool(picks or broken)+'\n'.join(found.lines)
    keys.insert(0,sid)
    def eligible():
        if not live():return False
        at=clock()
        wall=datetime.fromtimestamp(at,ZONE)
        window = 8<=wall.hour<12 if engine=='brief' else 10<=wall.hour<20
        return window and wall.date()==local.date() and not quiet_status(root,at)
    if not eligible():return 'paused'
    with store.db() as db:
        if any(db.execute('SELECT 1 FROM receipts WHERE sid=?',(k,)).fetchone() for k in keys):return 'idle'
        db.executemany('INSERT INTO receipts VALUES(?,?,?)',[(k,'reserved',now) for k in keys])
    if not eligible():
        with store.db() as db:db.executemany("DELETE FROM receipts WHERE sid=? AND status='reserved'",[(k,) for k in keys])
        return 'paused'
    ok=post(sid,body,eligible)
    status='filed' if ok else 'unknown'
    with store.db() as db:
        db.executemany('UPDATE receipts SET status=? WHERE sid=?',[(status,k) for k in keys])
        # Unconfirmed, today is not sent again, but tomorrow Radar tells it.
        if ok and found:db.executemany("INSERT OR REPLACE INTO receipts VALUES(?,'filed',?)",[(k,now) for k in found.keys])
    return status
