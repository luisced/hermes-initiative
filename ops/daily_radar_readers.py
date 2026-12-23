"""Read-only sources for the Brief. Importing this opens no personal data and no credentials."""
import json, multiprocessing, os, re, signal, stat, time, unicodedata
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import date, datetime, timezone
from pathlib import Path, PurePosixPath
from initiative import settings
from initiative.daily import identity
from initiative.secret_text import parted, secret
from ops.daily_intent import ZONE
from ops.desktop_context import safe, words

MAX_BYTES = 32768
WEEK = 604800
RECENT = 45         # days a meeting still says something about a live goal
SOURCES = ('calendar', 'meetings', 'obsidian', 'memory')
PROOF = ('mail', 'done')   # read only when a matter is about to be asked about
MEETINGS = tuple(settings.values['meetings'])
BLOCK = re.compile(r'<!-- ([\w-]+):generated:start(.*?)<!-- \1:generated:end', re.S)
MONTHS = 'ene feb mar abr may jun jul ago sep oct nov dic'.split()


def text(value, limit=500):
    if (not isinstance(value, str) or len(value.encode()) > MAX_BYTES or secret(value)
            or any(unicodedata.category(c) in ('Cc', 'Cf') and c not in '\n\r\t' for c in value)):
        raise ValueError('unsafe text')
    value = ' '.join(value.split())
    if not value or len(value) > limit or not safe(value) or re.search(r'[<>\[\]{}\\`]|::|MEDIA:', value, re.I):
        raise ValueError('unsafe text')
    return value


def clip(value, limit):
    return value if len(value) <= limit else value[:limit].rsplit(' ', 1)[0].rstrip(' ,;:.')+'…'


def plain(value):
    """Markdown as it reads."""
    value = re.sub(r'\A---\n.*?\n---\n', '', value, flags=re.S)
    value = re.sub(r'\[\[(?:[^\]|]*\|)?([^\]|]+)\]\]', r'\1', value)
    value = re.sub(r'\[([^\]]+)\]\([^)]*\)', r'\1', value)
    return re.sub(r'\*\*|__|`|(?m:^\s*#+\s+|^\s*[-*]\s+(?:\[[ xX]\]\s+)?)', '', value)


def about(query, value):
    """'a b|c' asks for a and b together, or for c."""
    found = set(words(value))
    return any(set(part.split()) <= found for part in query.split('|'))


def decode(raw):
    def unique(pairs):
        row = {}
        for key, value in pairs:
            if key in row:
                raise ValueError('duplicate key')
            row[key] = value
        return row
    def invalid(value):
        raise ValueError('nonfinite JSON')
    if len(raw) > MAX_BYTES:
        raise ValueError('response byte bound')
    try:
        return json.loads(raw, object_pairs_hook=unique, parse_constant=invalid)
    except RecursionError:  # before Python 3.12 deep nesting ends here
        raise ValueError('nested too deep') from None


def calendars(root):
    """The connections he chose, at most two, in a private file. Without it the calendar is never asked."""
    path = root/'radar-calendars'
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o777 != 0o600 or info.st_uid != os.getuid():
            return ()
        with path.open('rb') as handle:
            rows = decode(handle.read(MAX_BYTES+1))
    except (OSError, ValueError):
        return ()
    good = isinstance(rows, list) and len(rows) <= 2 and all(isinstance(r, str) and re.fullmatch(r'\w{2,64}', r) for r in rows)
    return tuple(dict.fromkeys(rows)) if good else ()


class Readers:
    def __init__(self, *, vault=settings.values['vault'], accounts=(), home=None):
        self.vault, self.accounts = vault and Path(vault), tuple(accounts)
        self.home = home or settings.hermes_home()

    def __call__(self, source, item, query, now, timeout):
        """Kill the entire read process group on deadline, including CLI children."""
        if source not in SOURCES+PROOF or not 0 < timeout <= 6:
            raise ValueError('reader scope')
        query = text(query, 80)
        ctx = multiprocessing.get_context('fork')
        receive, send = ctx.Pipe(duplex=False)
        def run():
            receive.close()
            os.setsid()
            # Its own group outlives a parent that is killed, so it also ends by itself, with its children.
            signal.signal(signal.SIGALRM, lambda *_: os.killpg(0, signal.SIGKILL))
            signal.setitimer(signal.ITIMER_REAL, timeout+.5)
            try:
                raw = json.dumps(self._read(source, item, query, now, timeout), allow_nan=False).encode()
                if len(raw) > MAX_BYTES:
                    raise ValueError('byte bound')
                send.send_bytes(raw)
            except BaseException:
                send.send_bytes(b'null')
            finally:
                send.close()
        process = ctx.Process(target=run, daemon=True)
        process.start()
        send.close()
        try:
            if not receive.poll(timeout):
                raise TimeoutError('source deadline')
            result = decode(receive.recv_bytes(MAX_BYTES))
            if not isinstance(result, list):
                raise ValueError('source unavailable')
            return result
        finally:
            receive.close()
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                # No group yet, or, on macOS, one where only the finished reader is left.
                process.kill() if process.is_alive() else None
            process.join()
            process.close()

    def _read(self, source, item, query, now, timeout):
        return getattr(self, '_'+source)(item, query, now, timeout)

    def _http(self, url, body, headers, timeout):
        import requests
        with requests.post(url, json=body, headers=headers, timeout=timeout, stream=True,
                           allow_redirects=False, verify=True) as response:
            if response.status_code != 200:
                raise ValueError('memory unavailable')
            return decode(response.raw.read(MAX_BYTES+1))

    def _cli(self, argv, timeout):
        import select, subprocess
        end, raw = time.monotonic()+timeout, bytearray()
        with subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL) as process:
            try:
                while True:
                    remaining = end-time.monotonic()
                    if remaining <= 0 or not select.select([process.stdout], [], [], remaining)[0]:
                        raise TimeoutError('CLI deadline')
                    block = os.read(process.stdout.fileno(), min(4096, MAX_BYTES+1-len(raw)))
                    if not block:
                        break
                    raw.extend(block)
                    if len(raw) > MAX_BYTES:
                        raise ValueError('CLI byte bound')
                if process.wait(timeout=max(.001, end-time.monotonic())):
                    raise ValueError('CLI unavailable')
                return decode(raw)
            finally:
                if process.poll() is None:
                    process.kill()

    def _memory(self, item, query, now, timeout):
        from urllib.parse import quote, urlsplit
        from ops.desktop_pilot import memory_config
        path = self.home/'hindsight/config.json'
        if not os.path.lexists(path):
            return []
        if path.resolve(strict=True) != path:
            raise ValueError('memory config symlink')
        with path.open('rb') as handle:
            cfg = decode(handle.read(MAX_BYTES+1))
        bank = cfg.get('bank_id') or cfg.get('banks', {}).get('hermes', {}).get('bankId')
        url, key, types = memory_config(cfg, bank)
        parts = urlsplit(url)
        if (parts.scheme != 'https' and not (parts.scheme == 'http' and parts.hostname in ('localhost', '127.0.0.1', '::1'))
                or parts.username or parts.password or parts.query or parts.fragment):
            raise ValueError('verified memory transport required')
        types = types or ['world', 'experience', 'observation']
        if not set(types) <= {'world', 'experience', 'observation'}:
            raise ValueError('memory types')
        body = dict(query=query.replace('|', ' '), types=types, max_tokens=480, budget='low', trace=False, include={})
        data = self._http(url.rstrip('/')+'/v1/default/banks/'+quote(bank, safe='')+'/memories/recall',
                          body, {'Authorization': 'Bearer '+key} if key else {}, timeout)
        if not isinstance(data['results'], list):
            raise ValueError('memory envelope')
        for row in data['results']:
            try:
                fact = text(row['text'], MAX_BYTES)
                # Imported archives open with a notice of their own instead of the fact.
                if row['type'] in types and about(query, fact) and not fact.startswith('Histórico '):
                    return [dict(ref=bank+':'+row['id'], text=clip(fact, 480))]
            except (KeyError, TypeError, ValueError):
                continue
        return []

    def _calendar(self, item, query, now, timeout):
        if not self.accounts:
            return []
        end = time.monotonic()+timeout
        def ask(job):
            account, topic, since, until = job
            try:
                return self._events(account, topic, since, until, end-time.monotonic()-.3)
            except Exception as error:
                return error
        with ThreadPoolExecutor(4) as pool:
            answers = list(pool.map(ask, [(a, q, now, now+WEEK) for a in self.accounts for q in query.split('|')]))
            failed = [a for a in answers if isinstance(a, Exception)]
            if len(failed) == len(answers):
                raise failed[0]
            today = datetime.fromtimestamp(now, ZONE).date()
            rows = {}
            for event in (e for a in answers if a not in failed for e in a):
                begins = datetime.fromtimestamp(event['start'], ZONE)
                if (about(query, event['text']) and event['start'] <= now+WEEK
                        and (event['start'] >= now or event.get('day') and begins.date() == today)):
                    rows.setdefault(event['ref'], event)
            rows = sorted(rows.values(), key=lambda e: (e['start'], e['ref']))[:3]
            first = next((e for e in rows if not e.get('day')), None)
            if first and end-time.monotonic() > .6:
                # What else is booked at that hour. Not knowing it takes nothing away from the event.
                others = pool.map(ask, [(a, None, first['start'], first['end']) for a in self.accounts])
                for other in (e for a in others if not isinstance(a, Exception) for e in a):
                    if (not other.get('day') and not other.get('free') and other['ref'] != first['ref'] and other['text'] != first['text']
                            and max(other['start'], first['start']) < min(other['end'], first['end'])):
                        first['clash'] = other['text']
                        break
        return rows+([dict(failed=True)] if failed else [])

    def _events(self, account, topic, since, until, timeout):
        from urllib.parse import urlencode
        def iso(at):
            return datetime.fromtimestamp(at, timezone.utc).isoformat()
        params = dict(timeMin=iso(since), timeMax=iso(until), maxResults=10, singleEvents='true', orderBy='startTime',
                      fields='items(id,summary,start,end,status,transparency,attendees(self,responseStatus))')
        if topic:
            params['q'] = topic
        data = self._cli([str(Path.home()/'.local/bin/composio'), 'proxy',
                          'https://www.googleapis.com/calendar/v3/calendars/primary/events?'+urlencode(params),
                          '--toolkit', 'googlecalendar', '--account', account, '--method', 'GET'], timeout)
        rows = data['items']
        if data.get('error') or not isinstance(rows, list):
            raise ValueError('calendar envelope')
        out = []
        for row in rows:
            try:
                if (row['status'] != 'confirmed'
                        or any(a.get('self') and a.get('responseStatus') == 'declined' for a in row.get('attendees', ()))):
                    continue
                event = dict(ref=identity(row['id']), text=text(row['summary'], 200))
                for side in ('start', 'end'):
                    when = row[side]
                    if 'date' in when:
                        event['day'] = True
                        at = datetime.fromisoformat(when['date']).replace(tzinfo=ZONE)
                    else:
                        at = datetime.fromisoformat(when['dateTime'].replace('Z', '+00:00'))
                        if not at.tzinfo:
                            raise ValueError('calendar zone')
                    event[side] = at.timestamp()
                if row.get('transparency') == 'transparent':
                    event['free'] = True
                if event['start'] < event['end']:
                    out.append(event)
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
        return out

    def _meetings(self, item, query, now, timeout):
        """What the last meeting on the subject left open. Titles choose the note; no other note is opened."""
        if not self.vault or not MEETINGS:
            return []
        for day, name in self._notes_about(query, now):
            left = self._left_open(name)
            if left:
                return [dict(ref=name, text=f'reunión del {int(day[8:])} {MONTHS[int(day[5:7])-1]}: '+'; '.join(left))]
        return []

    def _notes_about(self, query, now):
        """The last three meeting notes whose title is about it."""
        today, found, places = datetime.fromtimestamp(now, ZONE).date(), [], [p for p in MEETINGS if (self.vault/p).is_dir()]
        if not places:
            raise FileNotFoundError('meeting notes')
        for place in places:
            for name in os.listdir(self.vault/place):
                match = re.fullmatch(r'(\d{4}-\d\d-\d\d)[ _-]+(.+)\.md', name)
                try:
                    if match and about(query, match[2]) and 0 <= (today-date.fromisoformat(match[1])).days <= RECENT:
                        found.append((match[1], place+'/'+name))
                except ValueError:
                    continue
        return sorted(found, reverse=True)[:3]

    def _done(self, item, query, now, timeout):
        """Actions ticked off in meeting notes about it."""
        out = []
        for day, name in self._notes_about(query, now) if self.vault and MEETINGS else ():
            block = BLOCK.search(self._note(name, head=True).decode('utf-8', 'ignore'))
            # A note only has a day: the end of it, so one from the day the matter was noted still counts.
            at = min(now, datetime.fromisoformat(day+'T23:59').replace(tzinfo=ZONE).timestamp())
            lines = [line for line in (block[2] if block else '').splitlines() if line.strip()]
            for n, line in enumerate(lines):
                ticked = re.match(r'- \[[xX]\] (.+)$', line)
                if not ticked or parted(lines, n):
                    continue
                line = ticked[1]
                try:
                    said = clip(text(plain(line), MAX_BYTES), 120)
                    out.append(dict(ref='note:'+identity(name+said), at=at, text=f'en tu reunión quedó marcado «{said}»'))
                except ValueError:
                    continue
        return out

    def _mail(self, item, query, now, timeout):
        """Headers only: what he sent, or what the other person sent him. The search happens here, not in the server."""
        from initiative import mailbox
        third, out = item.get('actor') == 'third', []
        mails = mailbox.headers(mailbox.config(self.home.joinpath(*settings.ROOT)), 'inbox' if third else 'sent', item.get('created', now), timeout)
        for mail in mails:
            who = ' '.join(name+' '+address.partition('@')[0] for name, address in mail['people'])
            if not about(query, who+' '+mail['subject']):
                continue
            # Read with the other subjects to the same people, wanted or not.
            shared = {address for _, address in mail['people']}
            thread = [m for m in mails if shared & {address for _, address in m['people']}]
            if parted([m['subject'] for m in thread], next(n for n, m in enumerate(thread) if m is mail)):
                continue
            try:
                name, address = mail['people'][0]
                name = clip(text(name if name and '@' not in name else address.partition('@')[0], 200), 60)
                about_what = clip(text(mail['subject'] or 'sin asunto', 1000), 120)
            except ValueError:
                continue
            out.append(dict(ref='mail:'+identity(mail['id']), at=mail['at'],
                            text=f'{name} te escribió «{about_what}»' if third else f'le escribiste a {name} «{about_what}»'))
            if len(out) == 5:
                break
        return out

    def _left_open(self, name):
        head = self._note(name, head=True).decode('utf-8', 'ignore')
        block = BLOCK.search(head)
        parts = re.split(r'(?m)^## +(.+?) *$', block[2] if block else '')
        sections = dict(zip(parts[1::2], parts[2::2]))
        decided = [line for line in sections.get('Decisiones', '').splitlines()
                   if line.strip() and line[0] not in '> \t' and not re.match(r'\W*(?:sin decisi|sin interpretar|no hay|no se |ningun)', line, re.I)]
        for lines in (re.findall(r'(?m)^- \[ \] (.+)$', sections.get('Acciones', '')), decided):
            left = []
            for line in lines:
                what, *more = [p.strip() for p in line.split(' — ') if p.strip().casefold() != 'unresolved'] or ['']
                try:
                    what = clip(text(plain(what), MAX_BYTES).rstrip('.'), 90)
                    left.append(what+(f' ({clip(text(plain(", ".join(more))), 40)})' if more else ''))
                except ValueError:
                    continue
            if left:
                return left[:3]
        return []

    def _obsidian(self, item, query, now, timeout):
        """Only the notes he cited, by their literal path."""
        names = list(dict.fromkeys(a or b for a, b in re.findall(r'obsidian:(?:"([^"\n]+)"|([^\s;,]+))',
                                                                 item.get('why', '')+' '+item.get('text', ''))))
        if len(names) > 3:
            raise ValueError('note count')
        if not self.vault:
            return []
        return [dict(ref=name, text=clip(text(plain(self._note(name).decode('utf-8')), MAX_BYTES), 480)) for name in names]

    def _note(self, name, head=False):
        path = PurePosixPath(name)
        if (path.is_absolute() or path.as_posix() != name or path.suffix != '.md'
                or any(p.startswith('.') for p in path.parts) or len(name) > 250):
            raise ValueError('literal note path')
        if self.vault.resolve(strict=True) != self.vault:
            raise ValueError('literal vault root')
        with ExitStack() as stack:
            def opened(name, flags, **kw):
                fd = os.open(name, flags | os.O_NOFOLLOW, **kw)
                stack.callback(os.close, fd)
                return fd
            fd = opened(self.vault, os.O_RDONLY | os.O_DIRECTORY)
            for part in path.parts[:-1]:
                fd = opened(part, os.O_RDONLY | os.O_DIRECTORY, dir_fd=fd)
            fd = opened(path.name, os.O_RDONLY | os.O_NONBLOCK, dir_fd=fd)
            before = os.fstat(fd)
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size > MAX_BYTES and not head:
                raise ValueError('bounded regular note')
            raw = os.read(fd, MAX_BYTES)
            after = os.fstat(fd)
            if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                raise ValueError('note changed')
        return raw
