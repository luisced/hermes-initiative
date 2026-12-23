"""Local engines. Host holds the daily lock and supplies owner validation and private post."""
from datetime import datetime
import re
from initiative import follow, settings
from initiative.daily import Store, identity
from ops.daily_intent import ZONE, fold
from ops.daily_worker import cycle, quiet_status
from ops.daily_health import note
from ops.daily_control import clean
from ops.evidence import missing

LABELS={'goal':'Meta sin avances','commitment':'Compromiso','promise':'Promesa del asistente',
        'decision':'Revisión','review':'Revisión','card':'Por decidir','reminder':'Recordatorio',
        'checkin':'Seguimiento'}
RESERVE=20  # seconds kept to deliver
ANSWER=1800  # what the owner has to answer in the chat before the Inbox asks again
SHOWN=5
# «Avísame cuando termine» is an errand for the assistant, not a reminder that lacks its hour.
ERRAND=re.compile(r'\bavisame (?:cuando|si|en cuanto|apenas|al)\b')


def notices(store,now,again=False):
    """Reminders that would be lost in silence, as (token, line): without a time, or whose delivery nobody confirmed.

    Each is told once. `again` also gives those whose own notice was not confirmed, for one last try.
    """
    rows=store.items()
    with store.db() as db:
        told=dict(db.execute("SELECT sid,status FROM receipts WHERE sid LIKE 'notice:%'"))
    for x in rows:
        if x.get('delivery_owner'):continue
        missed=x.get('missed') or (x.get('last_due') if x['state']=='uncertain' else None)
        if x['state']=='clarify' and x['kind']=='reminder':
            if ERRAND.search(fold(x['text'])):continue
            if x.get('asked'):
                made=x.get('created',0)
                if now-made<ANSWER or any(y['kind']=='reminder' and y['state']!='clarify' and y.get('source')==x.get('source')
                                          and y.get('created',0)>made for y in rows):continue
            token,label,after=f"notice:when:{x['id']}",'No entendí cuándo',''
        elif missed and (x['state']=='uncertain' or x['state']=='open' and x.get('repeat')):
            token=f"notice:missed:{x['id']}:{int(missed)}"
            label='No pude confirmar que te llegara, '+datetime.fromtimestamp(missed,ZONE).strftime('%d/%m %H:%M')
            after=' Los siguientes siguen en pie.' if x['state']=='open' else ''
        else:continue
        if token in told:
            if not again or told[token]=='filed' or token+':again' in told:continue
            token+=':again'
        try:text='«'+clean(x['text'])[:130]+'»'
        except ValueError:text='un recordatorio que no puedo mostrar aquí'
        yield token,f"• {label}: {text}.{after} [{x['id']}]"


def listed(lines):
    out=lines[:SHOWN]
    if len(lines)>SHOWN:out.append(f'• Y {len(lines)-SHOWN} más.')
    return out+['Escribe /initiative para ponerles hora o cerrarlos.']


def deliver(store,sid,body,keys,eligible,post,now):
    """Reserve every key, file once, and write down whether it was confirmed."""
    if not eligible():return 'paused'
    with store.db() as db:
        if any(db.execute('SELECT 1 FROM receipts WHERE sid=?',(k,)).fetchone() for k in keys):return 'idle'
        db.executemany('INSERT INTO receipts VALUES(?,?,?)',[(k,'reserved',now) for k in keys])
    if not eligible():
        with store.db() as db:db.executemany("DELETE FROM receipts WHERE sid=? AND status='reserved'",[(k,) for k in keys])
        return 'paused'
    status='filed' if post(sid,body,eligible) else 'unknown'
    with store.db() as db:
        db.executemany('UPDATE receipts SET status=? WHERE sid=?',[(status,k) for k in keys])
    return status


def questions(store,now):
    """The matters to ask about now, as (token, line, text, row, plan), the longest waiting first. Empty while there is no room."""
    receipts=store.receipts()
    day=settings.values['followups'] and follow.room(receipts,now)
    out=[]
    for x in store.items() if day else ():
        step=follow.plan(x,receipts,now)
        if not step or not step.at or step.at>now:continue
        try:text=clean(x['text'])
        except ValueError:continue
        out.append((step.at,step.token,f"• «{text[:130]}»: {follow.question(x,step)} ({step.why}) [{x['id']}]",text,x,step))
    return day,[found[1:] for found in sorted(out,key=lambda f:f[:2])[:follow.TOGETHER]]


def with_file(text,row,step,file):
    """The same question, knowing what was found."""
    cite=follow.proved(row,[file])
    why=step.why+('' if cite else missing(file))
    return f"• «{text[:130]}»: {follow.question(row,step,cite)} ({why}) [{row['id']}]"


def candidates(store, now, local, engine):
    rows=store.items()
    receipts=store.receipts()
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
        # Once it is asked about, or he said not yet, it is not named again as something new.
        if x.get('check') or any(sid.startswith('follow:'+key+':') for sid in receipts):continue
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


def run(root,owner,engine,now,post,current,*,clock=None,legacy=None,health=None,radar=None,prove=None,draft=None,left=lambda:100):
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
        store=Store(root,owner)
        lost=list(notices(store,now))
        if lost:
            keys=[token for token,_ in lost]
            sid='initiative-'+identity(f'{owner}:notice:{keys}')
            body='Recordatorios que necesitan algo de ti\n\n'+'\n'.join(listed([line for _,line in lost]))
            return deliver(store,sid,body,[sid,*keys],lambda:live() and not quiet_status(root,clock()),post,now)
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
    if engine=='pulse' and not broken:
        day,asks=questions(store,now)
        # Not in quiet hours: it could not be sent, and it would look again every five minutes.
        quiet,files,ready=asks and quiet_status(root,now),{},''
        if asks and settings.values['evidence'] and not quiet:
            files=extra(prove,store,[row for *_,row,_ in asks],now,live) or {}
            asks=[(token,with_file(text,row,step,files[row['id']]) if row['id'] in files else line,text,row,step)
                  for token,line,text,row,step in asks]
        if asks and settings.values['drafts'] and not quiet:
            # One at a time, for what has waited longest and nothing shows done. Each matter gets one.
            for _,_,text,row,step in asks:
                file=files.get(row['id']) or dict(looked={},verdict='unknown',cite=None)
                kept=store.files(row['id'])
                if step.last or file.get('pending') or follow.proved(row,kept) or follow.drafted(kept) is not None:continue
                written=extra(draft,store,row,file,now,live)
                if written:ready=f'\n\nTe preparé un borrador para «{text[:130]}»:\n\n{written}\n\nNo se lo envié a nadie. Lo guardo en /initiative borrador.'
                break
        if asks:
            heading='Seguimiento · '+(asks[0][2][:60] if len(asks)==1 else f'{len(asks)} pendientes')
            body=heading+'\n\n'+'\n'.join(line for _,line,*_ in asks)+ready+'\n\nEscribe /initiative para responder, o dímelo en el chat.'
            keys=[day,*(token for token,*_ in asks)]
            sid='initiative-'+identity(f'{owner}:follow:{keys}')
            def open_hours():return live() and 10<=datetime.fromtimestamp(clock(),ZONE).hour<20 and not quiet_status(root,clock())
            return deliver(store,sid,body,[sid,*keys],open_hours,post,now)
        if any(k.startswith(f'followday:{local.date()}:') for k in store.receipts()):return 'idle'  # enough said today
    # A broken routine goes on its own: it must not use up the one highlight of the day.
    picks=[] if broken and engine=='pulse' else sorted(candidates(store,now,local,engine))[:take]
    found=extra(radar,store,now,live,min(24,left()-RESERVE)) if engine=='brief' else None
    lost=list(notices(store,now,again=True)) if engine=='brief' else []
    if not picks and not broken and not lost and not (found and found.lines):return 'idle'
    keys=[t for t in dict.fromkeys(t for p in broken for t in (p.token,*p.more)) if not known(t)]+[p[-2] for p in picks]+[token for token,_ in lost]
    if engine=='brief':heading='Tu día · '+local.strftime('%d/%m')
    else:heading='Algo dejó de funcionar' if broken else 'Seguimiento pendiente'
    sid='initiative-'+identity(f'{owner}:health:{keys}') if broken and engine=='pulse' else today
    body=heading+'\n\n'+'\n'.join(['• '+p.text for p in broken]+[p[-1] for p in picks]+(listed([line for _,line in lost]) if lost else []))
    if found and found.lines:
        body+='\n\n'*bool(picks or broken or lost)+'\n'.join(found.lines)
    keys.insert(0,sid)
    def eligible():
        if not live():return False
        at=clock()
        wall=datetime.fromtimestamp(at,ZONE)
        window = 8<=wall.hour<12 if engine=='brief' else 10<=wall.hour<20
        return window and wall.date()==local.date() and not quiet_status(root,at)
    status=deliver(store,sid,body,keys,eligible,post,now)
    if status=='filed' and found:
        # Unconfirmed, today is not sent again, but tomorrow Radar tells it.
        with store.db() as db:db.executemany("INSERT OR REPLACE INTO receipts VALUES(?,'filed',?)",[(k,now) for k in found.keys])
    return status
