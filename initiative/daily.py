"""Owner-bound local journal. All writers run under the launcher lock."""
import json, os, sqlite3, time
from contextlib import closing, contextmanager
from hashlib import sha256
from .files import private_dir, _regular


def identity(value):
    return sha256(value.encode()).hexdigest()[:20]


class Store:
    def __init__(self, folder, owner):
        self.path = folder / 'daily.sqlite'
        if not owner:
            raise PermissionError('owner')
        with private_dir(folder) as fd:
            handle = os.open(self.path.name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=fd)
            try:
                _regular(os.fstat(handle))
            finally:
                os.close(handle)
        with self.db() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS principal(slot INTEGER PRIMARY KEY CHECK(slot=1), owner TEXT);
            CREATE TABLE IF NOT EXISTS journal(id TEXT, version INTEGER, at REAL, data TEXT, PRIMARY KEY(id,version));
            CREATE TABLE IF NOT EXISTS seen(ref TEXT PRIMARY KEY, id TEXT);
            CREATE TABLE IF NOT EXISTS receipts(sid TEXT PRIMARY KEY, status TEXT, at REAL);
            CREATE TABLE IF NOT EXISTS files(id TEXT, at REAL, data TEXT, PRIMARY KEY(id,at));
            """)
            db.execute('INSERT OR IGNORE INTO principal VALUES(1,?)',(owner,))
            if db.execute('SELECT owner FROM principal').fetchone()[0] != owner:
                raise PermissionError('owner mismatch')

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self.path.as_uri()+'?mode=rw',uri=True,timeout=3)) as db, db:
            db.execute('PRAGMA trusted_schema=OFF')
            db.execute('BEGIN IMMEDIATE')
            yield db

    def known(self, ref):
        with self.db() as db:
            return db.execute('SELECT id FROM seen WHERE ref=?',(ref,)).fetchone()

    def ingest(self, event, marks=(), check=None):
        """Append one version. ``marks`` are other references to the same words, saved with it or not at all.

        ``check`` runs last, before the commit; if it raises, nothing is saved.
        """
        ref = event['ref']
        with self.db() as db:
            old = db.execute('SELECT id FROM seen WHERE ref=?',(ref,)).fetchone()
            if old:
                return old[0]
            key = event.get('target') or identity(ref)
            prev = db.execute('SELECT data FROM journal WHERE id=? ORDER BY version DESC LIMIT 1',(key,)).fetchone()
            if bool(prev) != bool(event.get('target')):
                raise ValueError('missing or conflicting target')
            row = json.loads(prev[0]) if prev else dict(id=key,version=0,state='open',due=None,origin=ref)
            if event.get('expected',row['version']) != row['version']:
                raise ValueError('stale revision')
            row.update({k:v for k,v in event.items() if k not in ('version','id','origin','expected','target')})
            row['version'] += 1
            if row['state'] in ('closed','cancelled'):
                db.execute('DELETE FROM files WHERE id=?',(key,))  # what was read about it, and its draft, are no longer needed
            db.execute('INSERT INTO journal VALUES(?,?,?,?)',(key,row['version'],time.time(),json.dumps(row,ensure_ascii=False)))
            db.execute('INSERT INTO seen VALUES(?,?)',(ref,key))
            db.executemany('INSERT OR IGNORE INTO seen VALUES(?,?)',[(mark,key) for mark in marks])
            if check:
                check()
            return key

    def items(self):
        with self.db() as db:
            return [json.loads(r[0]) for r in db.execute('SELECT data FROM journal WHERE (id,version) IN (SELECT id,max(version) FROM journal GROUP BY id) ORDER BY rowid')]

    def receipts(self):
        with self.db() as db:
            return {sid: (status, at) for sid, status, at in db.execute('SELECT sid,status,at FROM receipts')}

    def history(self, key):
        with self.db() as db:
            return [json.loads(r[0]) for r in db.execute('SELECT data FROM journal WHERE id=? ORDER BY version', (key,))]

    def file(self, key, at, data):
        """Keep what was looked at about a matter, and what it showed."""
        with self.db() as db:
            db.execute('INSERT OR REPLACE INTO files VALUES(?,?,?)', (key, at, json.dumps(data, ensure_ascii=False)))

    def files(self, key):
        """The last eight and, however old, the one that holds its draft. Newest first, each with its moment."""
        with self.db() as db:
            return [dict(json.loads(data), at=at) for at, data in
                    db.execute('''SELECT at,data FROM files WHERE id=:id AND (at IN (SELECT at FROM files WHERE id=:id ORDER BY at DESC LIMIT 8)
                        OR at=(SELECT max(at) FROM files WHERE id=:id AND json_extract(data,'$.draft') IS NOT NULL)) ORDER BY at DESC''', dict(id=key))]

    def list_open(self):
        return [x for x in self.items() if x['state'] in ('open','waiting','clarify')]
