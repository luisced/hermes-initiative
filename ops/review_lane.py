"""A private Kanban receipt per draft. No dispatcher, model, shared board or account."""
from contextlib import closing,contextmanager
from pathlib import Path
import json,os,re,sqlite3,subprocess,sys,tempfile


def _worker_write():
    root=Path.cwd();home=root/'private'
    if (not root.name.startswith('length-') or root.stat().st_mode&0o077 or home.is_symlink()
            or root!=Path.home() or home!=Path(os.environ['HERMES_HOME']) or not sys.flags.isolated):
        raise PermissionError('private workspace required')
    def boundary(name,args):
        if name in ('socket.connect','socket.sendto','socket.getaddrinfo','socket.bind','subprocess.Popen',
                    'os.system','os.fork','os.exec','os.posix_spawn'):
            raise OSError('no transport')
        if name=='sqlite3.connect':
            target=str(args[0])
            if target!=':memory:' and not target.startswith((str(home)+'/',home.as_uri()+'/')):
                raise PermissionError('unexpected database')
    sys.addaudithook(boundary)
    from hermes_cli import kanban_db as kb
    from hermes_constants import get_hermes_home
    if get_hermes_home()!=home:raise PermissionError('profile mismatch')
    path=home/'board.db'
    data=json.loads(sys.stdin.buffer.read(1536))
    if data[0]=='create':
        if path.exists():raise ValueError('not fresh')
        kb.init_db(path)
    elif data[0]!='submit' or not path.is_file():raise ValueError('unknown action')
    with closing(sqlite3.connect(path,isolation_level=None))as db:
        db.row_factory=sqlite3.Row;db.execute('pragma foreign_keys=on')
        if data[0]=='create':
            _,title,route,body=data
            tid=kb.create_task(db,title=title,body=body,assignee=route,workspace_kind='scratch',
                               skills=[],completion_contract='local-only')
            task=kb.claim_task(db,tid,ttl_seconds=100,claimer='local-review',expect_assignee=route)
            print(json.dumps([tid,task.current_run_id,task.claim_lock,task.claim_expires]))
        else:
            _,tid,rid,deficit=data
            if not kb.request_review(db,tid,summary='Numeric constraint',metadata={'deficit':deficit},
                                     expected_run_id=rid):raise ValueError('review refused')
            print('true')


if __name__=='__main__':
    _worker_write()
    raise SystemExit(0)

from ops import coordination as co


# This executable never imports Hermes. Input is exactly two non-negative integers.
_DECIDE="""import sys
raw=sys.stdin.buffer.read(40).split()
if not sys.flags.isolated or not sys.flags.no_site or len(raw)!=2 or not all(x.isdigit() for x in raw):
    raise SystemExit(2)
size,limit=map(int,raw)
print(0 if size<=limit else size-limit)
"""


def specialist(size,limit,root):
    if not co._uint(size) or not co._uint(limit):raise ValueError('unsigned lengths required')
    value=subprocess.run([sys.executable,'-ISB','-c',_DECIDE],env={},cwd=root,
        input=f'{size} {limit}'.encode('ascii'),capture_output=True,close_fds=True,timeout=3,check=True)
    if value.stderr or not re.fullmatch(rb'(?:0|[1-9][0-9]{0,15})\n',value.stdout):
        raise ValueError('noncanonical numeric response')
    return int(value.stdout)


def write(root,*values):
    env=dict(HOME=str(root),HERMES_HOME=str(root/'private'),TMPDIR=str(root),PATH=os.defpath,
             TZ='UTC',LC_ALL='C.UTF-8',HERMES_DISABLE_LAZY_INSTALLS='1')
    p=subprocess.run([sys.executable,'-IB',str(Path(__file__).resolve())],env=env,cwd=root,
        input=json.dumps(values).encode(),close_fds=True,capture_output=True,check=True,timeout=12)
    return json.loads(p.stdout)


@contextmanager
def reader(path):
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,isolation_level=None))as db:
        db.row_factory=sqlite3.Row;db.executescript('PRAGMA query_only=1; PRAGMA trusted_schema=OFF;')
        yield db


class Service:
    def __init__(self,stack,scratch):
        self.stack,self.scratch=stack,scratch

    def run(self,gate,brief,current):
        try:
            return self._review(gate,brief,current)
        except (OSError,ValueError,TypeError,KeyError,RuntimeError,sqlite3.Error,subprocess.SubprocessError):
            return 'review-unavailable',None

    def _review(self,gate,brief,current):
        if brief.assignee!='local-length' or not current():return 'stale',None
        root=Path(self.stack.enter_context(tempfile.TemporaryDirectory(prefix='length-',dir=self.scratch)))
        path=root/'private/board.db';path.parent.mkdir(mode=0o700)
        # The solver is a fixed interpreter with neither tool inventory nor a bridge.
        parent=co.Controller(gate,lambda:((),()))
        ids=write(root,'create',co.TITLE,brief.assignee,brief.body)
        with reader(path)as db:
            ticket=co.Attempt(brief,*ids,co.board_identity(db))
            result=parent.admit(db,ticket)
        if result!='eligible':return result,None
        if not current():return 'stale',None
        with reader(path)as db:release=parent.release(db,ticket)
        if release.status!='ready':return release.status,None
        facts=json.loads(release.context.split('## Body\n',1)[1])['facts']
        if set(facts)!={'draft_chars','limit_chars'} or not current():return 'scope-changed',None
        answer=specialist(facts['draft_chars'],facts['limit_chars'],root)
        if not co._uint(answer) or not current():return 'stale',None
        if write(root,'submit',ticket.task_id,ticket.run_id,answer) is not True:return 'no-review',None
        with reader(path)as db:verdict=parent.review(db,ticket)
        if verdict.status!='verified':return verdict.status,None
        if verdict.deficit:return 'over-limit',None
        def valid():
            try:
                with reader(path)as db:return parent.still_verified(db,ticket)
            except (OSError,sqlite3.Error,ValueError):return False
        return 'verified',valid
