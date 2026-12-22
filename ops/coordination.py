"""Read-only handoff policy. No model, account, dispatch, message, or board mutation.

Trusted inputs: the coordinator's authenticated route table, resolver, scoped source and
clock. Private Request/Grant/Brief objects stay here. Only the bounded body may travel.
"""
from dataclasses import dataclass
import json
import sqlite3
import re
from threading import Lock


@dataclass(frozen=True, repr=False)
class Request:
    owner: str
    project: str
    work: str
    operation: str


@dataclass(frozen=True, repr=False)
class Grant:
    request: Request
    assignee: str
    epoch: int
    start: int
    end: int


@dataclass(frozen=True, repr=False)
class Facts:
    request: Request
    revision: int
    values: dict


@dataclass(frozen=True, repr=False)
class Brief:
    grant: Grant
    revision: int
    body: str

    @property
    def assignee(self):
        return self.grant.assignee


_FIELDS = {'capacity': ('required_mib', 'available_mib'),
           'length': ('draft_chars', 'limit_chars')}


def _uint(n):
    return type(n) is int and 0 <= n < 2**53


def _valid(r):
    return (type(r) is Request and all(type(x) is str and x.strip() == x and 0 < len(x) <= 128
            and x.isprintable() and '*' not in x for x in (r.owner, r.project, r.work, r.operation))
            and r.operation in _FIELDS)


class Gate:
    def __init__(self, routes, resolve, read, clock):
        self.routes = dict(routes)
        self.resolve, self.read, self.clock = resolve, read, clock

    def _current(self, request):
        if not _valid(request):
            return None
        route = self.routes.get(request.operation)
        if (type(route) is not str or not re.fullmatch('[a-z][a-z0-9-]{0,39}', route)
                or route == 'default' or list(self.routes.values()).count(route) != 1):
            return None
        grant = self.resolve(request)
        now = self.clock()
        if (type(grant) is Grant and _valid(grant.request) and grant.request == request
                and type(grant.assignee) is str and grant.assignee == route
                and all(_uint(x) for x in (grant.epoch, grant.start, grant.end, now))
                and grant.epoch > 0 and grant.start <= now < grant.end):
            return grant
        return None

    def prepare(self, request, *, expected=None):
        grant = self._current(request)
        if not grant or (expected is not None and grant != expected):
            return None
        keys = _FIELDS[request.operation]
        snapshot = self.read(request, keys)
        if (type(snapshot) is not Facts or not _valid(snapshot.request) or snapshot.request != request
                or not _uint(snapshot.revision) or type(snapshot.values) is not dict):
            return None
        values = snapshot.values.copy()
        if set(values) != set(keys) or not all(map(_uint, values.values())):
            return None
        doc = {'facts': {key:values[key] for key in keys}, 'tools': [], 'operation': request.operation,
               'instruction': f'Calcula max(0, {keys[0]} - {keys[1]}). Sin acciones ni accesos externos.',
               'result': 'Solo un entero no negativo en el campo deficit.'}
        body = json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        if self._current(request) != grant:
            return None
        return Brief(grant, snapshot.revision, body)

TITLE = 'Read-only analysis'


@dataclass(frozen=True, repr=False)
class Attempt:
    """Private, controller-issued handle. Never reconstruct from a worker message."""
    brief: Brief
    task_id: str
    run_id: int
    claim: str
    expires: int
    board: tuple


def board_identity(conn):
    # Only a trusted coordinator-owned, fixed file is supported. No worker paths.
    from pathlib import Path
    rows = list(conn.execute('PRAGMA database_list'))
    main = [r[2] for r in rows if r[1] == 'main']
    if not main or not main[0] or any(r[1] not in ('main','temp') for r in rows):
        raise ValueError('single file-backed board required')
    path = Path(main[0])
    st = path.stat()
    return str(path), st.st_dev, st.st_ino


def _version(db):
    if db.in_transaction or db.execute('PRAGMA query_only').fetchone()[0] != 1:
        raise ValueError('fresh query-only board reader required')
    return db.execute('PRAGMA data_version').fetchone()[0]


def _scope(task, brief):
    return (task.assignee == brief.assignee and task.body == brief.body and task.title == TITLE
            and task.workspace_kind == 'scratch' and task.workspace_path is None
            and task.skills == [] and not task.goal_mode and task.tenant is None
            and all(x is None for x in (task.project_id, task.branch_name, task.model_override,
                                        task.provider_override, task.session_id)))


def _expected(ticket):
    return (f'# Kanban task {ticket.task_id}: {TITLE}\n\nAssignee: {ticket.brief.assignee}\n'
            'Status:   running\nWorkspace: scratch @ (unresolved)\n\n## Body\n'
            + ticket.brief.body + '\n')


def _check(gate, db, ticket):
    from hermes_cli import kanban_db as kb
    if board_identity(db) != ticket.board:
        return 'wrong_board', None
    if gate._current(ticket.brief.grant.request) != ticket.brief.grant:
        return 'revoked', None
    # Tenant tags are not an isolation boundary. Reject before reading other task text.
    if db.execute('SELECT 1 FROM tasks WHERE id<>? LIMIT 1',(ticket.task_id,)).fetchone():
        return 'unexpected_context', None
    task = kb.get_task(db, ticket.task_id)
    if task is None or not _scope(task, ticket.brief):
        return 'scope_changed', None
    run = kb.latest_run(db, ticket.task_id)
    if (not run or not _uint(ticket.run_id) or run.id != ticket.run_id
            or run.task_id != task.id or run.profile != ticket.brief.assignee
            or not ticket.claim or ticket.claim != run.claim_lock
            or not _uint(ticket.expires) or gate.clock() >= ticket.expires):
        return 'stale_claim', None
    return task, run


def _recheck(gate, db, ticket, version):
    brief = ticket.brief
    actual = gate.prepare(brief.grant.request, expected=brief.grant)
    if gate._current(brief.grant.request) != brief.grant:
        return 'revoked'
    if actual != brief:
        return 'source_changed'
    if gate.clock() >= ticket.expires:
        return 'stale_claim'
    if version != _version(db) or board_identity(db) != ticket.board:
        return 'board_changed'
    return None


def preflight(gate, db, ticket):
    """Check the actual native rendering without returning its untrusted contents."""
    from hermes_cli import kanban_db as kb
    version = _version(db)
    task, run = _check(gate, db, ticket)
    if not run:
        return task
    if (task.status != 'running' or run.status != 'running' or task.current_run_id != run.id
            or task.claim_lock != ticket.claim or run.claim_expires != ticket.expires
            or task.claim_expires != ticket.expires or run.ended_at is not None):
        return 'stale_claim'
    if kb.build_worker_context(db, task.id) != _expected(ticket):
        return 'unexpected_context'
    return _recheck(gate, db, ticket, version) or 'eligible'


@dataclass(frozen=True)
class Verdict:
    status: str
    deficit: int | None = None


@dataclass(frozen=True, repr=False)
class Release:
    status: str
    context: str | None = None


def _review_proof(db, ticket, task, run):
    if (task.status != 'review' or task.current_run_id is not None or task.claim_lock is not None
            or run.status != 'review' or run.outcome != 'review_requested'):
        return 'no_review'
    if (not _uint(run.ended_at) or not _uint(run.started_at)
            or not ticket.brief.grant.start <= run.started_at <= run.ended_at < ticket.expires):
        return 'stale_claim'
    events = [tuple(row) for row in db.execute(
        'SELECT kind,run_id FROM task_events WHERE task_id=? ORDER BY id LIMIT 4',(task.id,))]
    if ('review_requested',run.id) not in events:
        return 'no_review'
    if events != [('created',None), ('claimed',run.id), ('review_requested',run.id)]:
        return 'board_changed'
    # The SDK parses JSON before returning it and may collapse duplicate keys. Only
    # accept the exact one-integer wire format, not free prose or a second key.
    raw = db.execute('SELECT metadata FROM task_runs WHERE id=?',(run.id,)).fetchone()[0]
    if (type(raw) is not str or len(raw) > 128
            or not re.fullmatch(r'\s*\{\s*"deficit"\s*:\s*(?:0|[1-9][0-9]{0,15})\s*\}\s*',raw)
            or type(run.metadata) is not dict or set(run.metadata) != {'deficit'}
            or not _uint(run.metadata['deficit']) or run.metadata != json.loads(raw)):
        return 'bad_result'
    return None


class Controller:
    """Short-lived controller. Only the parent can admit or consume a review.

    No dispatch, no automatic completion. Losing this handle invalidates pending work.
    """
    def __init__(self, gate, tools=lambda:None):
        self.gate = gate
        self.tools = tools
        self._lock = Lock()
        self._used = set()
        self._pending = set()
        self._released = set()
        self._verified = {}

    def admit(self, db, ticket):
        key = ticket.brief.grant.request
        with self._lock:
            if key in self._used:
                return 'duplicate'
            try:
                reason = preflight(self.gate, db, ticket)
            except (OSError, ValueError, sqlite3.Error):
                return 'unavailable'
            if reason == 'eligible':
                self._used.add(key)
                self._pending.add(ticket)
            return reason

    def _no_tools(self):
        # The complete inventory and the native projection must both be empty.
        # An empty visible catalog alone may simply mean deferred schemas.
        inventory = self.tools()
        return (type(inventory) is tuple and len(inventory) == 2
                and all(type(items) in (list,tuple) and not items for items in inventory))

    def release(self, db, ticket):
        # Consume even on refusal. Rebuild from trusted fields instead of forwarding
        # a later board rendering; this is not a change to Hermes' live dispatcher.
        with self._lock:
            if ticket not in self._pending:
                return Release('not_admitted')
            self._pending.remove(ticket)
            try:
                version = _version(db)
                if not self._no_tools():
                    return Release('tools_not_empty')
                reason = preflight(self.gate, db, ticket)
                if reason == 'eligible':
                    if not self._no_tools():
                        return Release('tools_not_empty')
                    # Inventory resolution is a host callback, not part of a DB snapshot.
                    grant = ticket.brief.grant
                    if self.gate._current(grant.request) != grant:
                        return Release('revoked')
                    if self.gate.clock() >= ticket.expires:
                        return Release('stale_claim')
                    if version != _version(db) or board_identity(db) != ticket.board:
                        return Release('board_changed')
            except (OSError, ValueError, sqlite3.Error):
                return Release('unavailable')
            if reason != 'eligible':
                return Release(reason)
            self._released.add(ticket)
            return Release('ready', _expected(ticket))

    def review(self, db, ticket):
        with self._lock:
            if ticket in self._pending:
                self._pending.remove(ticket)
                return Verdict('not_released')
            if ticket not in self._released:
                return Verdict('not_admitted')
            self._released.remove(ticket)
        try:
            verdict = self._verify(db, ticket)
            if verdict.status == 'verified':
                with self._lock:
                    self._verified[ticket] = verdict
            return verdict
        except (OSError, ValueError, sqlite3.Error):
            return Verdict('unavailable')

    def still_verified(self, db, ticket):
        """Read-only filing fence. A loss of evidence invalidates this receipt permanently."""
        with self._lock:
            expected = self._verified.get(ticket)
            if expected is None:
                return False
            try:
                if self._verify(db,ticket) == expected:
                    return True
            except (OSError, ValueError, sqlite3.Error):
                pass
            self._verified.pop(ticket,None)
            return False

    def _verify(self, db, ticket):
        version = _version(db)
        task, run = _check(self.gate, db, ticket)
        if not run:
            return Verdict(task)
        failure = _review_proof(db, ticket, task, run)
        if failure:
            return Verdict(failure)
        # Tool scope may drift while the worker is running or before filing.
        # Resolve it before the final grant and database fences, on each readback.
        if not self._no_tools():
            return Verdict('tools_not_empty')
        deny = _recheck(self.gate, db, ticket, version)
        if deny:
            return Verdict(deny)
        # Recompute against the parent snapshot only after a fresh authorized match.
        request = ticket.brief.grant.request
        data = json.loads(ticket.brief.body)['facts']
        x, y = _FIELDS[request.operation]
        expected = max(0, data[x] - data[y])
        if run.metadata['deficit'] != expected:
            return Verdict('contradicted')
        return Verdict('verified', expected)
