"""Hyperactive history: follow it, compare with it, and take over its pending work reversibly.

Hyperactive stays the only sender of its rows until the owner pauses its jobs and runs
``legacy take``. From then on each row is claimed in Hyperactive's own database before
Initiative files it, so neither side can repeat the other. Callers hold the daily lock.
"""
from contextlib import closing
from datetime import datetime, timezone
import json, os, re, sqlite3
from pathlib import Path
from initiative.daily import identity
from initiative.secret_text import halves, secret
from ops.daily_worker import quiet_status

NAME = 'hyperactive'
LEAVING = 'releasing'  # neither side sends a row while it is being written back
FAULTS = (OSError, sqlite3.Error, ValueError, KeyError, TypeError, AttributeError)
# table: (column written when Hyperactive notifies, condition that means it still will)
CLAIMS = dict(followups=("status='sent',sent_at", "status='pending'"),
              commitments=('notified_at', "status='open' AND notified_at IS NULL"),
              decisions=('notified_at', "status='open' AND notified_at IS NULL"))
# column that keeps the moment of that notice
STAMP = dict(followups='sent_at', commitments='notified_at', decisions='notified_at')
# column that holds what the owner reads
TEXT = dict(goals='title', commitments='what', decisions='title', cards='question', followups='text')


def iso(at):
    return datetime.fromtimestamp(at, timezone.utc).isoformat(timespec='seconds')


def epoch(value):
    return datetime.fromisoformat(value).timestamp() if value else None


def plain(value, limit=500):
    text = re.sub(r'(?i)https?://|www\.|MEDIA:|[<>\[\]{}`]', '', value or '')
    text = ' '.join(re.sub(r':{2,}', ':', text).split())
    return text if len(text) <= limit else text[:limit-1].rstrip()+'\u2026'


class Legacy:
    def __init__(self, home, root):
        self.home, self.root = Path(home), Path(root)
        self.source = self.home/'plugin-data/hyperactive/hyperactive.db'
        self.ready, self.skipped, self.stuck = False, [], []

    def open(self, mode='ro'):
        db = sqlite3.connect(self.source.as_uri()+'?mode='+mode, uri=True, timeout=3)
        db.row_factory = sqlite3.Row
        return db

    def silent(self):
        """Whether no Hyperactive job is scheduled or still running. Raises if that cannot be read."""
        jobs = json.loads((self.home/'cron/jobs.json').read_text())['jobs']
        mine = [j for j in jobs if Path(str(j.get('script') or '')).name.startswith(NAME+'_')]
        if any(j.get('enabled', True) for j in mine):
            return False
        with closing(sqlite3.connect((self.home/'cron/executions.db').as_uri()+'?mode=ro', uri=True, timeout=3)) as db:
            return not any(db.execute("SELECT 1 FROM executions WHERE job_id=? AND status IN ('claimed','running')",
                                      (j['id'],)).fetchone() for j in mine)

    def releasing(self):
        return (self.root/'releasing').exists()

    def active(self):
        return (self.root/'takeover').exists() and not self.releasing() and self.silent()

    def read(self):
        """Every row worth keeping, in journal terms. Secrets stay in Hyperactive's archive."""
        with closing(self.open()) as db:
            tables = {t: [dict(r) for r in db.execute(f'SELECT * FROM {t} ORDER BY id')]
                      for t in ('goals', 'people', 'commitments', 'decisions', 'cards', 'followups')}
        inbox = {r['id'] for r in tables['goals'] if r['title'] == 'Inbox'}
        people = {r['id']: r['name'] for r in tables['people']}
        self.skipped, self.stuck, found = [], [], []

        def add(table, r, delivered, **event):
            ref = f"{table}:{r['id']}"
            texts = [event[k] for k in ('text', 'why', 'answer', 'person', 'recommendation') if event.get(k)]+event.get('options', [])
            if any(map(secret, texts)) or halves(texts) or not plain(event['text']):
                self.skipped.append(ref)
                if event['state'] not in ('closed', 'cancelled'):
                    self.stuck.append(ref)
                return
            parent = r.get('parent_id') if table == 'goals' else r.get('goal_id')
            event = dict(dict(actor='owner', due=None), **event)
            event.update({k: plain(event[k], 600) for k in ('why', 'answer', 'person') if event.get(k)}, text=plain(event['text']),
                         **{k: [plain(x, 80) for x in event[k]] if k == 'options' else plain(event[k], 80)
                            for k in ('options', 'recommendation') if k in event},
                         parent=identity(f'ha:goals:{parent}') if parent and parent not in inbox else None,
                         created=epoch(r['created_at']), legacy=ref)
            event['legacy_rev'] = identity(json.dumps(event, sort_keys=True))
            found.append((ref, event, delivered))

        for r in tables['goals']:
            if r['id'] not in inbox:
                add('goals', r, False, kind='goal', text=r['title'], why=r['why'], horizon=r['horizon'],
                    state=dict(active='open', paused='held').get(r['status'], 'closed'))
        for r in tables['commitments']:
            due = None if r['notified_at'] else epoch(r['due_at'])
            add('commitments', r, bool(r['notified_at']), kind='commitment', text=r['what'], due=due,
                person=people.get(r['person_id']), actor='owner' if r['direction'] == 'i_owe' else 'third',
                state='closed' if r['status'] != 'open' else 'open' if due or r['direction'] == 'i_owe' else 'waiting')
        for r in tables['decisions']:
            due = epoch(r['review_at']) if r['status'] == 'open' and not r['notified_at'] else None
            add('decisions', r, bool(r['notified_at']), kind='decision', text=r['title'], answer=r['choice'], why=r['rationale'],
                due=due, state='open' if due else 'closed')
        for r in tables['cards']:
            add('cards', r, False, kind='card', text=r['question'], options=[str(x) for x in json.loads(r['options'])],
                recommendation=r['recommended'], answer=r['answer'], state='open' if r['status'] == 'open' else 'closed')
        for r in tables['followups']:
            pending = r['status'] == 'pending'
            add('followups', r, r['status'] == 'sent', kind='reminder', text=r['text'], due=epoch(r['due_at']) if pending else None,
                state='open' if pending else 'closed' if r['status'] == 'sent' else 'cancelled')
        return found

    def sync(self, store, now):
        """Follow the source and note what Initiative would have sent. A fault only holds back these rows."""
        self.ready = False
        if self.releasing():
            return  # Cut short: what the owner changed here is still being written back.
        try:
            active = self.active()
            self.follow(store, now, active)
            self.ready = active
        except FAULTS:
            pass

    def follow(self, store, now, active):
        owner = None if active else NAME
        rows = {x['legacy']: x for x in store.items() if x.get('legacy')}
        with store.db() as db:
            claimed = {r[0][9:] for r in db.execute("SELECT sid FROM receipts WHERE sid LIKE 'ha-claim:%'")}
        for ref, event, delivered in self.read():
            old = rows.get(ref)
            due = event['due'] or (delivered and old and old.get('due'))
            if not active and due and due <= now and not quiet_status(self.root, now):
                with store.db() as db:
                    db.execute('INSERT OR IGNORE INTO receipts VALUES(?,?,?)', (f'ha-shadow:{ref}:{int(due)}', 'shadow', now))
            if old is None:
                store.ingest(dict(event, ref='ha:'+ref, delivery_owner=owner))
                continue
            moved = old['legacy_rev'] != event['legacy_rev'] and not (active and ref in claimed)
            if moved or old.get('delivery_owner') != owner:
                store.ingest(dict(event if moved else {}, ref=f"ha:{ref}:{old['version']}", target=old['id'],
                                  expected=old['version'], delivery_owner=owner))

    def claim(self, store, item, now):
        """True once this row is Initiative's to file. False leaves it for the next cycle."""
        ref = item.get('legacy')
        if not ref:
            return True
        table, _, number = ref.partition(':')
        try:
            if not self.ready or not self.active():
                return False
            if table not in CLAIMS:
                return True
            key, (change, pending) = 'ha-claim:'+ref, CLAIMS[table]
            with store.db() as db:
                db.execute('INSERT OR IGNORE INTO receipts VALUES(?,?,?)', (key, 'claiming', now))
                status, at = db.execute('SELECT status,at FROM receipts WHERE sid=?', (key,)).fetchone()
            if status == 'claimed':
                return True
            with closing(self.open('rw')) as db, db:
                db.execute('BEGIN IMMEDIATE')
                ours = db.execute(f'SELECT 1 FROM {table} WHERE id=? AND {STAMP[table]}=?', (number, iso(at))).fetchone()
                if not ours:
                    # Postponed, reworded or settled there since it was read: that change goes first.
                    ours = self.revisions().get(ref) == item['legacy_rev']
                    if ours:
                        db.execute(f'UPDATE {table} SET {change}=? WHERE id=? AND {pending}', (iso(at), number))
            with store.db() as db:
                if ours:
                    db.execute("UPDATE receipts SET status='claimed' WHERE sid=?", (key,))
                else:
                    db.execute('DELETE FROM receipts WHERE sid=?', (key,))
            return bool(ours)
        except FAULTS:
            return False

    def revisions(self):
        return {ref: event['legacy_rev'] for ref, event, _ in self.read()}

    def lock(self, store):
        """From here on nothing in Initiative sends, highlights or changes these rows."""
        for x in store.items():
            if x.get('legacy') and not x.get('delivery_owner'):
                store.ingest(dict(ref=f"ha-lock:{x['id']}:{x['version']}", target=x['id'], expected=x['version'], delivery_owner=LEAVING))

    def give_back(self, store, now):
        """Write pending work and closures back, in one transaction, so Hyperactive resumes where this stopped.

        Only rows still as this side last saw or claimed them. Running it twice changes nothing more.
        """
        with store.db() as db:
            claims = {sid[9:]: iso(at) for sid, at in db.execute("SELECT sid,at FROM receipts WHERE sid LIKE 'ha-claim:%'")}
            # The words each row came with, to tell a new name given here from one that was only cleaned up.
            came = {}
            for key, data in db.execute('SELECT id,data FROM journal ORDER BY version'):
                row = json.loads(data)
                came.setdefault((key, row.get('legacy_rev')), row.get('text'))
        items = store.items()
        with closing(self.open('rw')) as db, db:
            db.execute('BEGIN IMMEDIATE')
            there = {ref: event for ref, event, _ in self.read()}
            for x in items:
                if not x.get('legacy') or x.get('delivery_owner') != LEAVING:
                    continue
                table, _, number = x['legacy'].partition(':')
                claimed = table in STAMP and x['legacy'] in claims and db.execute(
                    f'SELECT 1 FROM {table} WHERE id=? AND {STAMP[table]}=?', (number, claims[x['legacy']])).fetchone()
                source = there.get(x['legacy'], {})
                if not claimed and source.get('legacy_rev') != x['legacy_rev']:
                    continue
                if x['text'] != came[x['id'], x['legacy_rev']] == source.get('text'):
                    db.execute(f'UPDATE {table} SET {TEXT[table]}=? WHERE id=?', (x['text'], number))
                state, due = x['state'], x.get('due')
                over = state in ('closed', 'cancelled')
                again = iso(due) if state == 'open' and due else None
                if table == 'followups':
                    if again:
                        db.execute("UPDATE followups SET status='pending',due_at=?,sent_at=NULL WHERE id=?", (again, number))
                    elif over:
                        db.execute("UPDATE followups SET status='cancelled' WHERE id=? AND status='pending'", (number,))
                elif table == 'commitments':
                    if over:
                        db.execute("UPDATE commitments SET status=?,closed_at=? WHERE id=? AND status='open'",
                                   ('done' if state == 'closed' else 'dropped', iso(now), number))
                    elif again:
                        db.execute("UPDATE commitments SET due_at=?,notified_at=NULL WHERE id=? AND status='open'", (again, number))
                elif table == 'decisions':
                    if again:
                        db.execute("UPDATE decisions SET review_at=?,notified_at=NULL WHERE id=? AND status='open'", (again, number))
                    elif over:
                        db.execute("UPDATE decisions SET notified_at=? WHERE id=? AND review_at IS NOT NULL AND notified_at IS NULL",
                                   (iso(now), number))
                elif table == 'goals' and over:
                    db.execute("UPDATE goals SET status=? WHERE id=? AND status='active'",
                               ('done' if state == 'closed' else 'dropped', number))
                elif table == 'cards' and over:
                    db.execute("UPDATE cards SET status='answered',answer=?,answered_by='user',answered_at=? WHERE id=? AND status='open'",
                               (x.get('answer'), iso(now), number))

    def compare(self, store, since):
        """What each side sent, or would have sent, since a moment. A missing time is a difference."""
        with store.db() as db:
            seen = {tuple(sid.split(':')[2:]): at for sid, at in
                    db.execute("SELECT sid,at FROM receipts WHERE sid LIKE 'ha-shadow:followups:%'")}
        with closing(self.open()) as db:
            rows = db.execute('SELECT id,due_at,sent_at FROM followups ORDER BY id').fetchall()
        out = []
        for r in rows:
            would = seen.get((str(r['id']), str(int(epoch(r['due_at'])))))
            if max(epoch(r['sent_at']) or 0, would or 0) >= since:
                out.append(dict(id=r['id'], due=r['due_at'], hyperactive=r['sent_at'], initiative=would and iso(would)))
        return out


def forget_claims(store):
    with store.db() as db:
        db.execute("DELETE FROM receipts WHERE sid LIKE 'ha-claim:%'")


def operate(store, root, argv, now):
    """``legacy status``, ``legacy take`` and ``legacy release``. None of them pauses or starts a job."""
    root = Path(root)
    legacy, marker, leaving = Legacy(root.parent.parent, root), root/'takeover', root/'releasing'
    if argv == ['take']:
        if leaving.exists():
            raise ValueError('finish the release first')
        if not legacy.silent():
            raise ValueError('pause the Hyperactive jobs first')
        if not marker.exists():
            legacy.read()
            if legacy.stuck:
                raise ValueError('pending work that cannot move: '+', '.join(legacy.stuck))
            forget_claims(store)
            os.close(os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        legacy.follow(store, now, True)
    elif argv == ['release']:
        # Rows first: cut there, the next cycle takes them again. Once the file exists they stay locked,
        # and a release cut short is finished by running it again.
        if marker.exists():
            legacy.lock(store)
        os.close(os.open(leaving, os.O_WRONLY | os.O_CREAT, 0o600))
        if marker.exists():
            legacy.give_back(store, now)
            marker.unlink()
        forget_claims(store)
        legacy.follow(store, now, False)
        for x in store.items():  # Gone from the source, or left out of it: nobody else lets go of these.
            if x.get('delivery_owner') == LEAVING:
                store.ingest(dict(ref=f"ha-left:{x['id']}:{x['version']}", target=x['id'], expected=x['version'], delivery_owner=NAME))
        leaving.unlink()
    elif argv != ['status']:
        raise ValueError('expected status, take or release')
    legacy.read()
    rows = [x for x in store.items() if x.get('legacy')]
    return dict(owner='releasing' if leaving.exists() else 'initiative' if marker.exists() else NAME, silent=legacy.silent(), rows=len(rows),
                open=sum(x['state'] in ('open', 'waiting') for x in rows), skipped=legacy.skipped,
                compared=legacy.compare(store, now-7*86400))
