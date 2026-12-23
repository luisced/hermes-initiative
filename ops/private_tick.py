"""Owner-only private Hermes clients and opt-in direct messaging. No imports register hooks or jobs."""
from contextlib import closing
from dataclasses import dataclass
import json, os, re, sqlite3, time
from ops import desktop_context as c, desktop_pilot as pilot
from ops.owner_routes import native_rows
from initiative import settings
from initiative.secret_text import names, secret

DEFAULT_CLIENTS = (('desktop', 'hermes-desktop'), ('mobile', 'hermes-mobile-ios'))
# «Para» is also a preposition: only a whole message makes it an order, and after «sí» it may be an answer.
STOP=r'(?:pausa|desactiva|apaga|deten|stop|suspende)'
IT=r' (?:por favor )?(?:a )?(?:initiative|iniciativa)\b'
HELLO=(r'(?:(?:'+settings.NAME+r'|oye|hey|hola|hello|hi|ok|ya|bueno|buenas|buenos dias|buenas (?:tardes|noches)|gracias|thanks|'
       r'por favor|please|si puedes|si se puede|cuando puedas) )*')
BYE=r'(?: (?:'+settings.NAME+r'|por favor|please|ya|ahora|now|gracias|thanks|hasta(?: \w+){1,4}))*'
PAUSE=re.compile(HELLO+'(?:(?:si '+HELLO+')?'+STOP+'|para)'+IT+BYE)
SAID=re.compile(r'\b'+STOP+IT)
CLOSED=re.compile(r'\b(?:ya (?:quedo|termine|resolvi|no|esta hecho|lo hice|lo mande|lo envie)|no (?:quiero|hagas|prepares|insistas)|cancelado|resuelto|done|forget it)\b')
SIGNAL=re.compile(r'\b(?:necesito|debo|tengo que|tengo mi|pendiente|me falta|me cuesta|me preocupa|me ayudas|preparar|entrevista|manana|presento|compromiso|i need|i have to|deadline|prometiste|quedaste|propuesta|borrador|ayudame)\b')
PROMISE=re.compile(r'\b(?:te aviso|te avisare|te preparo|te entregare|te debo|me encargo de|te confirmare|i will prepare)\b')
SKIP=set('tengo manana necesito preparar cuando tengo hacer puedo puedes nosotros antes sobre despues quiero tienes ayudas donde mejor hacer porque favor falta tengo ayuda primero ultima ultimo tengo para como esto esta este todos alguien algunas otra otras cosas mucho sigue'.split())

def norm(text):return ' '.join(c.words(text))

MENTIONED='dice: pausa initiative'  # stands for a withheld message that mentions the order

@dataclass(frozen=True,repr=False)
class Entry:
    sid:str
    at:float
    text:str
    key:str
    reply:str
    end:float
    kind:str='turn'
    hidden:str=''  # 'text' or 'reply' when that one was withheld and speaks of a secret; the words themselves are not kept


def collect(path,owner,now,*,bindings=(),clients=()):
    args=dict(owner=owner,since=now-30*86400,now=now)
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=2)) as db:
        db.row_factory=sqlite3.Row
        db.executescript('PRAGMA query_only=ON;PRAGMA trusted_schema=OFF;BEGIN;')
        def with_controls(query):
            term="a.status='terminal' AND a.outcome='completed'"
            assert term in query
            return query.replace(term,'1=1').replace('SELECT s.ended_at',f'SELECT ({term}) AS complete,a.status,s.ended_at')
        # Client labels qualify an already owner-bound local turn; they are not authentication.
        query = with_controls(c._OWNER).replace("='desktop'", "=:kind").replace("='hermes-desktop'", "=:name")
        query += ' ORDER BY m.timestamp DESC, m.id DESC LIMIT 1500'
        verified = list(native_rows(db, args, bindings, path.resolve().parent))
        for kind, name in dict.fromkeys(DEFAULT_CLIENTS + tuple(clients)):
            if kind not in ('desktop','mobile','webapp','tui') or not re.fullmatch(r'hermes-[a-z0-9._-]{1,57}',name):
                raise ValueError('invalid local client')
            allowed = {'surface_v1','text'}
            if kind == 'desktop':
                allowed.add('cli_turn_v1')
            for row in db.execute(query, dict(args,kind=kind,name=name)).fetchall():
                try:
                    data = json.loads(row['payload_json'], object_pairs_hook=c.desktop._unique)
                except (ValueError, RecursionError):
                    continue
                if isinstance(data,dict) and set(data) <= allowed:
                    verified.append(row)
        verified.sort(key=lambda row:(row['timestamp'],row['id']),reverse=True)
        out=[]
        for r in verified[:1500]:
            sid=r['session_id']
            text=r['content']
            if not r['complete'] or not c.safe(text):
                flag='pausa initiative' if pauses(text) else 'closed' if c.stopped(text) or CLOSED.search(norm(text)) else MENTIONED if mentions(text) else ''
                kind='pending' if r['status']!='terminal' else 'control'
                out.append(Entry(sid,r['timestamp'],flag,str(r['id']),'',r['timestamp'],kind,'text' if names(text) or secret(text) else ''))
                continue
            reply=db.execute("""SELECT content,timestamp FROM messages WHERE session_id=? AND id>?
                AND role='assistant' AND finish_reason='stop' AND tool_calls IS NULL AND active=1
                AND compacted=0 AND _compressed_summary=0 AND display_kind IS NULL AND length(content)<=8192
                AND id<coalesce((SELECT min(id) FROM messages WHERE session_id=? AND role='user' AND id>?),9223372036854775807)
                ORDER BY id DESC LIMIT 1""",(sid,r['id'],sid,r['id'])).fetchone()
            answer=reply[0] if reply and c.safe(reply[0]) else ''
            veiled='reply' if reply and not answer and (names(reply[0]) or secret(reply[0])) else ''
            out.append(Entry(sid,r['timestamp'],r['content'],c.sha256(norm(r['content']).encode()).hexdigest(),answer,reply[1] if reply else r['timestamp'],hidden=veiled))
        db.create_function('topic',1,lambda _:1)
        for w in db.execute(c._WORK,(owner,args['since'],now)):
            marker=json.loads(w['model_config'] or '{}',object_pairs_hook=c.desktop._unique).get('cron_inbox')
            text=w['content']
            if (isinstance(marker,dict) and marker.get('job_id')==w['id'] and c.safe(text)
                    and str(marker.get('job_name')).startswith('Initiative · ')
                    and marker.get('preview')==' '.join(text.split())[:280]
                    and w['timestamp']<=marker['delivered_at']<now):
                out.append(Entry(w['id'],w['timestamp'],text,w['id'],'',w['timestamp'],'piece'))
        return out


def pauses(text):
    """Whether the whole message is the order, give or take a greeting. With anything else beside it, nobody can tell."""
    return '?' not in text and bool(PAUSE.fullmatch(norm(text)))


def mentions(text):
    """Whether the order is somewhere in the message, outside a question."""
    parts = re.split(r'(?<=[.!?;:,\n])', re.sub(r'¿[^?]*\?', '\n', text))
    return not pauses(text) and any('?' not in part and (SAID.search(norm(part)) or PAUSE.fullmatch(norm(part))) for part in parts)


def paused(rows,start):return any(x.kind!='piece' and x.at>=start and pauses(x.text) for x in rows)

PAUSED = ('Initiative está en pausa\n\nLo pediste en un chat. No se borró nada, pero no te llegará ningún aviso ni recordatorio.\n\n'
          'Si no querías pausarlo, escribe esto en la terminal: hermes initiative resume')
HINT = ('Initiative sigue activo\n\nUn mensaje tuyo menciona la orden de pausarlo, pero dice algo más y no lo pausé.\n\n'
        'Para pausarlo, envía solo «pausa initiative».')


def reserve(root,x):return pilot._claim(root,x.key+'.once')

# A short, unqualified veto holds older proposals; it never deletes the task.
BARE_VETO = re.compile(r'(?:(?:ok|listo|gracias|'+settings.NAME+r') )?(?:ya (?:lo )?(?:resolvi|hice|mande|envie|termine|quedo|esta hecho)|'
                       r'no (?:hagas|prepares) nada|no insistas|olvidalo|no me lo recuerdes|cancelado|resuelto|done|forget it|never mind)'
                       r'(?: (?:gracias|'+settings.NAME+r'|por favor|no me lo recuerdes))*')


CORRECTION = re.compile(r'\b(?:cambio de plan(?:es)?|correccion|en realidad|mejor en|en vez de|'
                        r'no (?:uses|incluyas|menciones)|actually|instead|correction|change of plans)\b')
GENERIC = set('museo proyecto reunion entrevista presento exposicion visita preparar borrador agenda '
              'propuesta entrega pendiente quiero necesito tambien laboral equipo trabajo proxima '
              'semana viernes lunes martes miercoles jueves sabado domingo nueva ahora gracias '
              'sobre favor hacerlo terminado tengo hacerlo quiero puedes podria'.split())


def subject(text):
    words = c.words(text)
    terms = {w for w in words if len(w) >= 5 and w.isalpha()} - SKIP - GENERIC
    # Preserve compound names without matching on one common short word alone.
    terms.update(a+' '+b for a,b in zip(words,words[1:])
                 if 3 <= len(a) <= 4 and 3 <= len(b) <= 4 and len(a+b) >= 7
                 and a.isalpha() and b.isalpha() and a not in SKIP and b not in SKIP)
    return terms


def evidence(x, related, work, budget=9000):
    """Select whole entries, never clip an instruction. Hold if vital context cannot fit."""
    current = (c._item('new', 'user', x.at, x.text, x.key),)
    history = []
    seen = {('user', x.text)}

    def keep(source, actor, at, text, key):
        if not text or (actor,text) in seen:
            return True
        # Like what does not fit: without it, vital context holds the proposal and an example is left out.
        if secret(text):
            return False
        item = c._item(source, actor, at, text, key)
        if len(c.Packet(current, (*history, item)).prompt()) > budget:
            return False
        history.append(item)
        seen.add((actor,text))
        return True

    if not keep('work', 'assistant', x.end, x.reply, x.key):
        return None
    for y in related:
        # All corrections and vetoes precede optional examples, even beyond eight entries.
        if CORRECTION.search(norm(y.text)) or c.stopped(y.text) or CLOSED.search(norm(y.text)):
            if not keep('previous', 'user', y.at, y.text, y.key):
                return None
    for w in work:
        if not keep('work','assistant',w.at,w.text,w.key):
            return None
    for y in related[:8]:
        if len(y.text) <= 1600 and keep('previous','user',y.at,y.text,y.key):
            if len(y.reply) <= 2400:
                keep('work','assistant',y.end,y.reply,y.key)
    if not history:
        return None
    return c.Packet(current, tuple(history))


def tells(packet):
    """A secret no message tells alone: its name in one, its value in the next."""
    return secret('\n'.join(e.text for e in sorted((*packet.new, *packet.history), key=lambda e: e.at or 0)))


def options(rows, now, root):
    if any(y.kind == 'pending' for y in rows):
        return
    turns = [y for y in rows if y.kind == 'turn']  # newest first from collect()
    terms = {y: subject(y.text) for y in rows}
    veto = max((y.at for y in turns if BARE_VETO.fullmatch(norm(y.text))), default=-1)
    visited = set()
    for x in turns:
        if x.key in visited or x.at <= veto:
            continue
        visited.add(x.key)
        if now-x.end < 180 or now-x.at > 3*86400 or (root/(x.key+'.once')).exists():
            continue
        msg = norm(x.text)
        if (root/'daily-start').is_file():
            if x.at<float((root/'daily-start').read_bytes()) or re.search(r'\b(recuerdame|avisame|recordatorio|remind me|pospon|cancela)\b',msg):
                continue
        if (not 18 <= len(msg) <= 1600 or 'initiative' in msg or c.stopped(x.text)
                or CLOSED.search(msg) or not (SIGNAL.search(msg) or PROMISE.search(norm(x.reply))) or secret(x.text)):
            continue
        if any(y.at >= x.at and y != x and y.kind != 'piece' and
               (y.sid == x.sid or (y.kind == 'control' and y.text == 'closed')) for y in rows):
            continue
        related = [y for y in turns if y != x and (y.key == x.key or terms[x] & terms[y]
                   or (y.sid == x.sid and (CORRECTION.search(norm(y.text)) or c.stopped(y.text))))]
        if any(y.at >= x.at and (c.stopped(y.text) or CLOSED.search(norm(y.text))
                                 or CORRECTION.search(norm(y.text))) for y in related):
            continue
        work = [w for w in rows if w.kind == 'piece' and terms[x] & terms[w]]
        packet = evidence(x, related, work)
        if packet and not tells(packet):
            yield x, packet


def tick(root,path,owner,start,clock,draft,post,*,bindings=(),clients=(),integration=None,classify=None,budget=100,active=lambda:True):
    bindings, clients = tuple(bindings), tuple(clients)
    def snapshot(at):
        return collect(path,owner,at,bindings=bindings,clients=clients)
    from datetime import datetime
    from zoneinfo import ZoneInfo
    now=clock()
    if not active() or (root/'stop').exists():return 'paused'
    if budget<=0:return 'stale'
    def live():
        return active() and not (root/'stop').exists() and 0<=clock()-now<budget
    rows=snapshot(now)
    if not live():return 'stale'
    if paused(rows,start):
        if not pilot._claim(root,'stop'):return 'paused'
        # Everything else checks `stop` before it posts, so this notice has a check of its own. It is tried once.
        sid='initiative-'+c.sha256(f'{owner}:paused:{now}'.encode()).hexdigest()[:24]
        try:told=post(sid,PAUSED,lambda:(root/'stop').exists() and 0<=clock()-now<budget)
        except Exception:told=False
        return 'paused' if told else 'paused-unconfirmed'
    day=datetime.fromtimestamp(now,ZoneInfo(settings.values['timezone'])).date().isoformat()
    limit='delivery-'+day
    if (root/'daily-start').is_file():
        from ops.daily_worker import cycle
        mark=(root/'daily-start').read_bytes()
        def still_valid():
            return (live() and
                    (root/'daily-start').read_bytes()==mark and
                    (integration is None or integration.enabled()) and
                    [y for y in snapshot(clock()) if y.kind!='piece']==[y for y in rows if y.kind!='piece'] and live())
        daily=cycle(root,owner,rows,now,post,still_valid,start=float(mark),clock=clock,active=active)
        if daily:
            return daily
        if classify is not None:
            from ops.daily_worker import shadow, Store
            try:
                shadow(Store(root,owner),rows,float(mark),lambda doc: classify(doc,still_valid),still_valid)
            except Exception as err:
                with (root/'daily-errors').open('a') as log:
                    print(int(now),'suggestion',type(err).__name__,file=log)
    from ops.daily_worker import quiet_status
    if any(x.kind!='piece' and x.at>=max(start,now-86400) and mentions(x.text) for x in rows) and not quiet_status(root,now):
        # At most one a day, whatever the number of messages.
        if live() and pilot._claim(root,'pause-hint-'+day):
            sid='initiative-'+c.sha256(f'{owner}:pause-hint:{day}'.encode()).hexdigest()[:24]
            return 'filed' if post(sid,HINT,live) else 'unconfirmed'
    if draft is None:return 'idle'
    if (root/limit).exists():return 'daily-limit'
    def proposal_window():
        from ops.daily_worker import quiet_status
        at=clock()
        return (live() and not quiet_status(root,at) and
                datetime.fromtimestamp(at,ZoneInfo(settings.values['timezone'])).date().isoformat()==day)
    for x,packet in options(rows,now,root):
        if not proposal_window():return 'stale'
        cycle = integration.bind(owner,x) if integration is not None else None
        if integration is not None and cycle is None:
            continue
        if not reserve(root,x):continue
        def current():
            return (live() and
                    (cycle is None or cycle.current()) and
                    snapshot(clock())==rows and proposal_window())
        if not current():return 'stale'
        if cycle is not None:
            packet = cycle.enrich(packet,current)
            if not current():return 'stale'
            if packet is None:return 'insufficient-evidence'
        if tells(packet):return 'withheld'
        raw=draft(packet.prompt(),current)
        if not current():return 'stale'
        if not isinstance(raw,str):return 'withheld'
        if raw.strip()=='SILENCIO':return 'silent'
        body=pilot.admit(raw,packet,'Pendiente')
        if not body or secret(body) or re.search(r'(?i)MEDIA:|::|data-hermes|[<>]|!\[|\]\(',body):return 'withheld'
        if pilot._repeats(body.split('\n\n',1)[-1],[w for w in rows if w.kind=='piece']):return 'withheld'
        proposed = body.removeprefix('Pendiente · ')
        if cycle is not None:
            review = cycle.verify(proposed,current)
            if review != 'verified':return review
        if not current() or not pilot._claim(root,limit):return 'blocked'
        return 'filed' if post('initiative-'+x.key[:24],proposed,current) else 'unconfirmed'
    return 'idle'


def main(root,home,owner,*,bindings=(),clients=(),integration=None):
    from initiative.timebase import worker_lock
    began=time.monotonic()
    from persistence_assembly import profile_scope
    profile=profile_scope()
    if (profile.name!='default' or profile.profile_dir!=home or home.resolve()!=home
            or owner!=f'uid:{os.getuid()}' or root.resolve()!=root or root.stat().st_mode&0o777!=0o700
            or root.stat().st_uid!=os.getuid()):raise PermissionError('profile')
    if os.path.lexists(root/'stop'):
        with (root/'events').open('a') as log:print(int(time.time()),'paused',file=log)
        return
    def enabled():
        return time.monotonic()-began<100 and (integration is None or integration.enabled())
    with worker_lock(root,20,enabled) as active:
        if not active():
            with (root/'events').open('a') as log:print(int(time.time()),'paused',file=log)
            return
        start=float((root/'enabled').read_text())
        def draft(doc,current):
            with closing(pilot.client_for_pilot()) as client:return pilot.generate(client,doc,current)
        def classify(doc,current):
            from ops.daily_worker import GUIDE
            with closing(pilot.client_for_pilot()) as client:
                return pilot.generate(client,doc,current,guide=GUIDE)
        def post(sid,body,current):return pilot.post(profile,sid,owner,body,current)
        result='error'
        try:
            # Without a chosen model, no text of a chat leaves this machine from here.
            result=tick(root,home/'state.db',owner,start,time.time,draft if pilot.MODEL else None,post,bindings=bindings,clients=clients,
                        integration=integration,classify=classify if pilot.MODEL else None,
                        budget=100-(time.monotonic()-began),active=active)
        except Exception as err:
            result='error:'+type(err).__name__;raise
        finally:
            with (root/'events').open('a') as log:print(int(time.time()),result,file=log)
