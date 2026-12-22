"""Conservative clock and explicit acts. Model suggestions cannot set authority or dates."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import re, unicodedata
from initiative import settings
from initiative.secret_text import secret
from ops.desktop_context import safe

ZONE = ZoneInfo(settings.values['timezone'])
DAYS = 'lunes martes miercoles jueves viernes sabado domingo'.split()
NUM = 'cero una dos tres cuatro cinco seis siete ocho nueve diez once doce'.split()


def fold(text):
    return ' '.join(''.join(c for c in unicodedata.normalize('NFD', text.lower())
                            if not unicodedata.combining(c)).split()).strip(' .!¡')


# What a part of the day means when no hour is said, and when it is over. The answer shows the hour, so it can be moved.
_PARTS = dict(manana=(9, 12), temprano=(9, 12), mediodia=(12, 15), tarde=(16, 20), noche=(20, 24))
_PART = re.compile(r'\b(?:(?:en|por) la (?:manana|tarde|noche)|esta (?:tarde|noche)|al? medio ?dia|temprano)\b')
_SPAN = dict(manana=range(1, 12), tarde=range(12, 21), noche=range(18, 24))
_HOUR = re.compile(r'\ba las? (\d{1,2}|'+'|'.join(NUM)+r')(?::(\d\d))?(?: *(am|pm|(?:de|en|por) la (?:tarde|noche|manana)))?\b')
_WEEKDAY = '(?:'+'|'.join(DAYS)+')'
_SAID_DAY = re.compile(r'(?:^|,? )(?:hoy|manana|(?:(?:el|este) )?'+_WEEKDAY+r'(?: \d{1,2})?|\d{4}-\d\d-\d\d)$')
# Days this does not work out. Without another day in the request, it is asked.
_AWAY = re.compile(r'\b(?:(?:el|del|dia) \d{1,2}|(?:fin de|esta|siguiente) semana|proxim[oa]s?|dentro de|(?:semana|mes|quincena) (?:que|entrante|siguiente)'
                   r'|en (?:\w+ )?(?:semanas?|mes(?:es)?))\b')


def _part(text):
    """The only part of the day said as a time, and whether it is today's: opening the request or closing it, never its subject."""
    found = list(_PART.finditer(text))
    if len(found) != 1:
        return None, False
    said, before = found[0].group().replace('medio dia', 'mediodia').split(), text[:found[0].start()].rstrip(' ,')
    rest = _SAID_DAY.sub('', before)
    opens = re.search(r'\b(?:recuerdame|avisame|recordatorio|remind me)$', rest)
    closes = (found[0].end() == len(text) and (said[-1] != 'temprano' or rest != before)
              and not re.search(r'\b(?:recuerdame|avisame) que\b|\b(?:que|del?|para|desde|hasta)$', rest))
    return (said[-1], said[0] == 'esta') if opens or closes else (None, False)


def deadline(text, at):
    text = fold(text)
    if re.search(r'\b(?:hora de|zona horaria|hora local de|y media|y cuarto|mejor no|ya no|olvidalo|no lo hagas|excepto|a menos que|si no|si se|si hay|en caso de)\b',text):
        return None
    rel = re.findall(r'\ben (\d{1,4}|un|una) (minutos?|horas?|dias?)\b', text)
    now = datetime.fromtimestamp(at, ZONE)
    if rel:
        if len(rel)!=1 or re.search(r'\b(?:a las?|manana|y \d|pasado|cada)\b',text):
            return None
        amount,unit = rel[0]
        n = 1 if amount.startswith('un') else int(amount)
        return at + n * {'m':60,'h':3600,'d':86400}[unit[0]] if n else None
    hours = _HOUR.findall(text)
    if len(hours)>1 or re.search(r'\b(?:pasado|proximo mes|otra zona|utc|gmt|y media|y cuarto|menos cuarto|a\.m|p\.m)\b',text):
        return None
    part, today = _part(' '.join(_HOUR.sub(' ',text).split()))
    over = False
    if hours:
        h,m,tag = hours[0]
        h,m = NUM.index(h) if h in NUM else int(h), int(m or 0)
        if h>23 or m>59:
            return None
        if tag in ('am','pm'):
            if not 1<=h<=12:
                return None
            h = h%12 + 12*(tag=='pm')
        else:
            name = tag.split()[-1] if tag else part
            name = dict(temprano='manana',mediodia='tarde').get(name,name)
            if name:
                h += 12*(h<12 and name!='manana')
                if h not in _SPAN[name]:
                    return None
            over = name=='manana'
    elif part:
        h,m = _PARTS[part][0],0
        over = now.hour>=_PARTS[part][1]
    else:
        return None
    named = re.sub(r'\b(?:de|en|por) la manana\b','',text)
    days = re.findall(r'\b(hoy|manana|\d{4}-\d\d-\d\d|'+_WEEKDAY+r')\b(?: (\d{1,2})\b(?!:))?',named)
    if (len(days)>1 or days and today or not days and _AWAY.search(text) or re.search(r'\bdel? (?:hoy|manana|'+_WEEKDAY+r')\b',named)
            or re.search(r'\d/\d|\d de (?!la (?:manana|tarde|noche)\b)[a-z]|\b(?:enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|octubre|noviembre|diciembre)\b',text)):
        return None
    day,number = days[0] if days else ('hoy','')
    when = now.replace(hour=h,minute=m,second=0,microsecond=0)
    if day in DAYS:
        when += timedelta(days=(DAYS.index(day)-now.weekday())%7)
        if when<=now:
            when += timedelta(days=7)
        if number and int(number)!=when.day:
            return None
    elif day=='manana':
        # Past midnight "mañana" may be the day that is starting.
        if not hours and now.hour<5:
            return None
        when += timedelta(days=1)
    elif day!='hoy':
        try:
            when = datetime.combine(datetime.fromisoformat(day).date(),when.timetz())
        except ValueError:
            return None
    if when<=now and over and not days and not today:
        when += timedelta(days=1)
    return when.timestamp() if when>now else None


_ORDER = re.compile(r'^(?:(?:'+settings.NAME+r'|por favor|oye|ok|va|si)[,:]? )*(?:usa|haz|hazlo|ayudame|revisa|investiga|busca|dime|dame|dile|crea|pon'
                    r'|manda|corrige|escribe|redacta|traduce|resume|no necesitas|puedes|podrias)\b|\b(?:quiero|necesito) que\b')
_FICTION = re.compile(r'\b(?:imagina|por ejemplo|hubiera)\b')
_UNREAL = re.compile(r'\b(?:no|si) (?:tengo|debo|quiero|voy|le|les)\b|\b(?:tenia que|debia|deberia|crees que|sabes si)\b')
_PACT = re.compile(r'\b(?:promet[io]|quede (?:con|en)|me comprometi)\b')
_OWED = re.compile(r'\b(?:me deben?|(?:estoy|sigo|seguimos) esperando|qued(?:o|aron) (?:de|en)|(?:todavia|aun) no (?:me|nos) (?:ha|han)'
                   r'|(?:me|nos) van? a (?:mandar|enviar|pasar|pagar|entregar|confirmar|responder|llamar|dar|avisar))\b')
_OWES = re.compile(r'\b(?:promet[io]|quede (?:con|en)|me comprometi|(?:les? )?debo|tengo que|me toca)\b')
_DOES = re.compile(r'\b(?:entrego|mando|envio|pago|llevo|presento|termino|paso|llamo|hablo|compro|firmo|reviso|preparo|voy a \w+r)\b')
_WHEN = re.compile(r'\b(?:hoy|manana|fin de semana|esta semana|proxima semana|el \d{1,2}|'+'|'.join(DAYS)+r')\b')


def stated(msg):
    """The parts the owner states as true: no fiction, questions, orders to the assistant, denials or what is already past."""
    asking = False
    msg = ' '.join(s for s in re.split(r'(?<=[.;?!])\s+', msg) if not _FICTION.search(s))
    for part in re.split(r'(?<=[,;.?!])\s+|\s*(?=¿)', msg):
        asking = asking or '¿' in part
        asked = asking or '?' in part
        if '?' in part:
            asking = False
        if not (asked or _ORDER.search(part) or _UNREAL.search(part) or (re.search(r'\bayer\b', part) and not _PACT.search(part))):
            yield part


def plausible(text):
    """The one kind of obligation this message may hold. Orders to the assistant, plans and chatter hold none."""
    msg = ' '.join(stated(fold(text)))
    if _OWED.search(msg):
        return 'waiting'
    return 'commitment' if _OWES.search(msg) or (_DOES.search(msg) and _WHEN.search(msg)) else None


def arranged(reply):
    """Whether the assistant already answered with a definite time, not with a question."""
    return any('?' not in s and '¿' not in s and re.search(r'\b(?:te (?:lo )?recuerdo|te recordare|te lo (?:puse|programe)|lo programe)\b',fold(s))
               and re.search(r'\b(?:a las?|en) \W*\d',fold(s)) for s in re.findall(r'[^.!?\n]+[.!?]?',reply))


def interpret(text, at, speaker):
    if speaker not in ('owner','assistant') or not 3<=len(text)<=600 or not safe(text) or secret(text):
        return []
    if re.search(r'https?://|[<>`\[\]{}\n]|::|media:|[¿?]|[“”"]',text,re.I):
        return []
    msg = fold(text)
    if re.search(r'\b(?:por ejemplo|ejemplo de|simula|prueba ficticia|no me recuerdes|no lo hagas|ignora|no me avises)\b',msg):
        return []
    state, due, repeat = 'open', None, None
    actor = speaker
    if speaker=='assistant':
        if not re.match(r'^(?:te (?:avisare|aviso|entregare|preparare|confirmare)|me encargo de|i will)\b',msg):
            return []
        kind='promise'
    elif re.match(r'^(?:(?:'+settings.NAME+r'|por favor|initiative)[,:]? )*(?:recuerdame|avisame|recordatorio|remind me)\b',msg):
        kind='reminder'
        due=deadline(text,at)
        if 'cada dia' in msg or 'todos los dias' in msg:
            repeat=86400
        elif 'cada semana' in msg:
            repeat=604800
        elif 'cada ' in msg or 'todos los ' in msg:
            due=None
        if due is None:
            state='clarify'
    elif re.match(r'^(?:ya (?:termine|resolvi|envie|entregue)|cierra|completa|cancela|pospon|aplaza|corrige|no me recuerdes mas)\b',msg):
        kind='change'
        state='cancelled' if msg.startswith(('cancela','no me')) else 'closed'
        if msg.startswith(('pospon','aplaza','corrige')):
            due=deadline(text,at)
            state='open' if due else 'clarify'
    elif re.match(r'^(?:le prometi|prometi|tengo que|debo|me comprometo|quede en|i promised)\b',msg):
        kind='commitment'
    elif re.match(r'^(?:estoy esperando|me deben|sigo esperando)\b',msg):
        kind,actor,state='commitment','third','waiting'
    else:
        return []
    return [dict(text=text,actor=actor,kind=kind,state=state,due=due,repeat=repeat)]
