"""Words that tell a credential, in Spanish or English. Shared by every door into the journal.

Naming a secret is a task ("cambiar la contraseña"); telling it is not. In doubt this refuses: a refused task is
written again without the secret, a saved secret is not unwritten. What it cannot see is a plain word with nothing
that marks it as the value ("contraseña perrito" reads like "contraseña Dropbox").

Read word by word, each name with a bounded reach: a pattern with nested gaps took seconds on long texts.
"""
import re
import unicodedata


def _set(words):
    return frozenset(words.split())


_NAMES = _set('''pass pwd password passwords passwd passcode passphrase contrasena contrasenas token apikey
    cvv cvc nip nips pin pins otp otps bearer credenciales credentials''')
# These also name a key idea or a confidence: "la clave del éxito es la constancia", "el secreto es dormir".
_SOFT = _set('clave claves secreto secret contra')
# "punto clave: el presupuesto" is no key.
_KEY_WHAT = _set('punto puntos palabra palabras dato datos idea ideas pieza persona personas factor factores tema fecha fechas elemento concepto'
                 ' mensaje momento aspecto pregunta reunion cliente resultado')
_CODES = _set('acceso verificacion seguridad confirmacion autenticacion sms 2fa')
_OTHER_CODES = _set('postal error http estado area barras fuente penal civil producto descuento')
_OWN = _set('mi tu su mis tus sus my your')
_ARTICLES = _OWN | _set('el la los las un una the a an')
_IS = _set('es is son are era was sera seria fue')
_DIGITS = _set('cero uno dos tres cuatro cinco seis siete ocho nueve zero one two three four five six seven eight nine')
# "la contraseña es urgente" talks about it; "la contraseña es perrito" tells it.
_TALK = _set("""para lo que de del en muy mas mejor peor tan no urgente importante necesaria necesario obligatoria obligatorio
    opcional prioridad problema riesgo tema asunto pendiente paso cosa requisito misma mismo primera primero siguiente parte
    lata vieja viejo nueva nuevo debil insegura inseguro segura seguro correcta correcto incorrecta incorrecto valida valido
    invalida invalido temporal igual distinta distinto corta corto larga largo hoy manana lunes martes miercoles jueves
    viernes sabado domingo por porque antes despues luego vencida vencido caducada caducado nuevas nuevos urgent important required optional priority problem issue risk same first next old new weak
    wrong valid invalid expired temporary for today tomorrow""")
_ASKED = _set('cual quien que eso esto esta este ese esa ya no si falta sigue what which this that it')
_SET = _set('cambie puse changed set')
_USE = _set('usa uso use uses usar usare pon ponle pone poner puse puso deja deje')
_LEFT = _set('quedo queda quedara quedaria')
_PLACES = _set('sala piso depto departamento casa calle vuelo cuarto habitacion oficina local edificio interior int room flight')
_LOGIN = _set('usuario user username login')
_ACCOUNT = _set('cuenta correo account email')
_TOOLS = _set('gestor administrador generador manager cambio')
_REFS = _set('pr mr issue ticket folio pedido expediente factura commit')
_MONTHS = _set('enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre')
_BEFORE_YEAR = _MONTHS | _set('en hasta desde para in by until before since')
_BEFORE_OF = _MONTHS | _set('antes despues partir')
_UNITS = _set('pesos mxn usd dolares euros eur tokens minutos horas dias semanas personas veces')
_LINKS = _set('es is son como as de del para y e o en con por que a al and or for')
_TECH = _set('utf8 utf-8 base64 sha256 html5 css3 web3 php8 oauth2 python3 s3 r2 ec2 k8s ipv4 ipv6 wpa2 wpa3 mp3 mp4 h264 covid19')
_SHAPES = re.compile(r'(?i)\b(?:sk|ghp|gho|xox[abp])[-_][a-z0-9_-]{12,}|-----BEGIN|\b(?:\d[ -]?){14,19}\b')
_JOINED = re.compile(r'(?i)\b(nip|pin|cvv|cvc|otp|token|password|contrase\w{1,3}a)[-–—_/#]+(?=\w)')
_POSSESSED = re.compile(r"(?i)\b(nip|pin|cvv|cvc|otp|token|password|passcode|passphrase|code)['’]s\b")
_CLOCK = re.compile(r'\d\d(?:am|pm|hrs?|hs?)?')
_YEAR = re.compile(r'(?:19|20)\d\d')
_GAP = 5            # words from the name to a number that is surely its value
_REACH = 14         # words from the name to whatever else could tell it


def _fold(word):
    word = unicodedata.normalize('NFKD', word.casefold())
    return re.sub(r'^[\W_]+|[\W_]+$', '', ''.join(c for c in word if not unicodedata.combining(c))[:600])


def _mixed(word):
    """Letters and then digits, as in hunter2. Not a version nor a known name."""
    letter = next((i for i, c in enumerate(word) if c.isalpha()), len(word))
    return any(c.isdigit() for c in word[letter:]) and word not in _TECH and not re.fullmatch(r'v[\d.]+', word)


class _Text:
    def __init__(self, text):
        self.raw = re.findall(r'[:=]|[^\s:=]+', _POSSESSED.sub(r'\1 is', _JOINED.sub(r'\1 ', text)))
        self.words = [w if w in ':=' else _fold(w) for w in self.raw]

    def word(self, n):
        return self.words[n] if 0 <= n < len(self.words) else ''

    def ends(self, n, marks):
        return 0 <= n < len(self.raw) and self.raw[n][-1] in marks

    def named(self, n):
        """Where the value could start if a secret is named here, and whether the name alone says so."""
        word, before, after = self.word(n), self.word(n-1), self.word(n+1)
        if word in _NAMES or re.fullmatch('api[-_]key', word):
            return n+1, True
        if word == 'api' and after == 'key':
            return n+2, True
        if word == 'contra':
            # "en contra del plan" is against it; "la contra del wifi" is short for contraseña.
            return (n+1, before in _OWN or after in (':', '=')) if n == 0 or before in _ARTICLES else None
        if word in _SOFT:
            handed = after in (':', '=') and before not in _KEY_WHAT and self.told(n+2, soft=True)
            return n+1, before not in _IS and (n == 0 or before in _OWN or after in ('de', 'del', 'para') or word.startswith('secret') or handed)
        if word in ('codigo', 'codigos', 'code', 'codes'):
            kind = n+2 if after == 'de' else n+1
            if self.word(kind) in _CODES:
                return kind+1, True
            return None if self.word(kind) in _OTHER_CODES else (n+1, False)
        return None

    def number(self, n):
        """Digits that could be a code: not a year in a date, nor an amount."""
        word = self.word(n)
        year = _YEAR.fullmatch(word) and (self.word(n-1) in _BEFORE_YEAR or self.word(n-1) == 'de' and self.word(n-2) in _BEFORE_OF)
        named = word == '365' and self.word(n-1) in ('microsoft', 'office') or self.word(n-1) in _REFS
        return word.isdigit() and len(word) >= 3 and not year and not named and self.raw[n][0] not in '$€' and self.word(n+1) not in _UNITS

    def spelled(self, n):
        """48 21, or cuatro ocho."""
        def digit(at):
            return self.word(at).isdigit() or self.word(at) in _DIGITS
        return digit(n) and digit(n+1) and not self.ends(n, ',;.')

    def loose(self, n):
        """A code away from the name: digits that count nothing, or a long mix."""
        word, after = self.word(n), self.word(n+1)
        if word.isdigit():
            counts = after and not self.ends(n, ',;.)') and not self.named(n+1) and (after not in _LINKS or after == 'de' and not self.named(n+2))
            return self.number(n) and 4 <= len(word) <= 8 and self.word(n-1) not in _PLACES and not _YEAR.fullmatch(word) and not counts
        return len(word) >= 6 and sum(c.isdigit() for c in word) >= 2 and _mixed(word)

    def told(self, n, verb='', soft=False):
        """Whether what starts here is a value, not something said about the secret."""
        while n < len(self.words) and not self.word(n):
            n += 1
        article = self.word(n) in _ARTICLES
        n += article
        word = self.word(n)
        if soft and not any(c.isdigit() for c in word) and (article or re.search('[aei]r$', word)):
            return False
        if not word or word in _TALK or verb in ('fue', 'was', 'era') and re.fullmatch(r'\w+(?:[ai]d[oa]s?|ed)', word):
            return False
        return not word.isdigit() or len(word) > 2 or self.spelled(n)

    def before(self, n):
        """perrito es mi contraseña, 4821 como NIP, puse perrito de contraseña."""
        at = n-1
        if self.word(n) in ('cvv', 'cvc') and self.number(at):
            return True
        if self.raw[n][0] in '([' and (self.number(at) or _mixed(self.word(at)) or self.spelled(at-1)):
            return True
        if self.word(at) == 'de' and self.word(at-2) in _USE and self.word(at-1) not in _TOOLS:
            return True
        if self.word(at) in _ARTICLES:
            at -= 1
        value = self.word(at-1)
        if self.word(at) in ('como', 'as') and 'ó' not in self.raw[at].lower():
            return bool(value) and value not in _ASKED | {'algo', 'lo', 'asi'}
        if self.word(at) not in _IS or not value or value in _TALK | _ASKED:
            return value in ('que', 'which') and self.word(at) in _IS and self.ends(at-2, ',')
        start = at-1
        while start > max(0, at-8) and not self.ends(start-1, ',;.'):
            start -= 1
        return self.word(start) not in ('lo', 'what')

    def beside(self, n, start):
        """The value right after its name, or a few words later."""
        first, word = self.raw[start][0] if start < len(self.raw) else '', self.word(start)
        if first and first in '"\'“”«‘`' and self.told(start):
            return True
        if word in ('a', 'por', 'en', 'to') and any(self.word(i) in _SET for i in range(max(0, n-3), n)) and self.told(start+1):
            return True
        login = (any(self.word(i) in _LOGIN or '@' in self.raw[i] for i in range(max(0, n-6), n))
                 or self.ends(n-1, ',') and any(self.word(i) in _ACCOUNT for i in range(max(0, n-3), n)))
        if login and word and word not in _TALK | _LINKS | _IS | _ARTICLES and not self.ends(start-1, ',;.'):
            return True
        for at in range(start, min(start+_GAP+1, len(self.words))):
            if at > start and (self.ends(at-1, ',;.') or self.ends(start-1, ';.')):
                # "el NIP de mi tarjeta, 1985"
                return self.ends(at-1, ',') and self.number(at) and (at+1 == len(self.words) or self.ends(at, ',;.'))
            if self.number(at) or self.spelled(at) or _mixed(self.word(at)):
                return True
            if re.fullmatch(r'[-–—>→|]+', self.raw[at]) and self.told(at+1):
                return True
            if self.word(at).isdigit() or self.word(at) in _IS:
                return False
        return False

    def later(self, start, soft):
        """NIP ... es 4821, NIP ...: 4821, up to a new sentence about something else."""
        for at in range(start, min(start+_REACH, len(self.words))):
            word = self.word(at)
            if self.ends(at-1, ';.') and word not in _IS | _ARTICLES | {'que', 'ahora'}:
                return False
            if (word in _IS or self.word(at-1) in _LEFT and (word == 'como' or word == 'en' and self.word(at+1) not in _ARTICLES)) and self.told(at+1, word, soft):
                return True
            if word in (':', '=') and at+1 < len(self.words) and not (self.word(at-1).isdigit() and _CLOCK.fullmatch(self.word(at+1))):
                return True
        return False


def _code(text, n, joined=False):
    """A code by its looks. Joined to the name by "es" or ":", a shorter one tells too."""
    word = text.word(n)
    if joined and word.isdigit():
        return text.number(n) and 4 <= len(word) <= 8 or text.word(n+1).isdigit() and text.spelled(n)
    return word.isdigit() and 4 <= len(word) <= 8 or len(word) >= (4 if joined else 6) and _mixed(word)


def _joined(text, start):
    for at in range(start, min(start+_REACH, len(text.words))):
        if text.ends(at-1, ';.') and text.word(at) not in _IS:
            return False
        if text.word(at) in _IS | {':', '='} and _code(text, at+1, True):
            return True
    return False


def secret(text):
    if _SHAPES.search(text):
        return True
    text = _Text(text)
    loose = [text.loose(n) for n in range(len(text.words))]
    for n in range(len(text.words)):
        found = text.named(n)
        if not found:
            continue
        start, sure = found
        if sure:
            if any(loose[max(0, n-_REACH):start+_REACH]) or text.before(n) or text.beside(n, start) or text.later(start, text.word(n) in _SOFT):
                return True
            continue
        # "código" and "clave" name many other things: only a code next to them, or joined by "es", tells.
        near = range(start, min(start+_GAP+1, len(text.words)))
        if _joined(text, start):
            return True
        if text.number(start) and _code(text, start) or text.word(n) in ('codigo', 'code') and text.number(n-1) and _code(text, n-1):
            return True
        if text.word(n) in _SOFT and any(_mixed(text.word(at)) and _code(text, at) for at in near):
            return True
        back = n-2 if text.word(n-1) in _ARTICLES else n-1
        if text.word(back) in _IS and _code(text, back-1):
            return True
    return False


def halves(fields):
    """A secret told in two fields: its name in one, its value in another."""
    fields = [f for f in fields if isinstance(f, str) and f.strip()]
    if len(fields) < 2:
        return False
    read = [_Text(f) for f in fields]
    names = [[n for n in range(len(t.words)) if t.named(n)] for t in read]

    def asks(field, text, found):
        """¿Cuál es el NIP? Whatever comes with it is the answer."""
        return '?' in field and any(text.word(n) in _NAMES and text.word(n-1) in _ARTICLES and text.word(n-2) in _IS
                                    and text.word(n-3) in ('cual', 'what') for n in found)

    def value(field, text, found):
        return not found and (bool(re.search(r'\d(?:[ -]?\d){2}', field)) or any(map(_mixed, text.words))
                              or text.word(0) in _IS or any(map(text.spelled, range(len(text.words)))))
    parts = list(zip(fields, read, names))
    if any(asks(*p) for p in parts) and any(t.told(0) for _, t, found in parts if not found):
        return True
    joined = any(found and text.word(len(text.words)-1) in (':', '=') for _, text, found in parts)
    return (joined or any(value(*p) for p in parts)) and (secret(' '.join(fields)) or secret(' '.join(reversed(fields))))


def told(row):
    """Whether what an item says, read as one, tells a secret."""
    return halves([row.get(k) for k in ('text', 'why', 'person', 'recommendation', 'answer')]+list(row.get('options') or ()))


def names(text):
    """Whether it speaks of a secret, even if it does not tell it."""
    text = _Text(text)
    return any(text.named(n) for n in range(len(text.words)))


def parted(texts, at, reach=2):
    """Whether the text at this place tells a secret together with those around it: its name in one, its value in another.

    None stands for a text that was withheld because it speaks of a secret: nothing next to it can be trusted.
    """
    low = max(0, at-reach)
    around = texts[low:at+reach+1]
    if None in around or secret('\n'.join(around)):
        return True
    return any(halves([other, texts[at]]) or secret(other+'\n'+texts[at]) or secret(texts[at]+'\n'+other)
               for n, other in enumerate(around, low) if n != at and other)
