"""Proof that the running turn was typed by the owner in a private chat.

The gateway writes one admission row per turn before the model runs. Automation,
delegations, cron and peers leave their own request id, principal or payload
marker there, so the row is read back instead of trusting a client label or the
model. A process of the same Unix user could still forge it: this separates the
owner from Hermes' own machinery, it is not an operating system boundary.
"""
from contextlib import closing
from dataclasses import dataclass, field
import json
from pathlib import Path
import re
import sqlite3

CLIENTS = frozenset(('desktop', 'mobile', 'webapp'))
# Closed on purpose: display_v1 (text the owner did not type), finite,
# local_automation_v1 and any marker added later are refused until reviewed.
TYPED = frozenset(('text', 'surface_v1', 'cli_turn_v1', 'attachments_v1'))
REQUEST = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')

# Rows Hermes appends for itself while a turn runs. Any other user row after the
# turn's own message is treated as something the owner added or changed.
NOTICES = frozenset(('internal_notification', 'async_delegation_complete', 'process_complete', 'hidden', 'model_switch'))

_LATER = """
SELECT display_kind FROM messages WHERE session_id=? AND role='user' AND id>
 (SELECT max(id) FROM messages WHERE session_id=? AND platform_message_id=? AND role='user')
ORDER BY id LIMIT 200
"""
_RUNNING = """
SELECT a.admission_id, a.request_id, a.principal_id, a.payload_json, s.source, s.user_id,
       s.chat_type, s.parent_session_id, s.profile_name
FROM session_admissions a JOIN sessions s ON s.id=a.target_session_id
WHERE a.target_session_id=? AND a.status='started' LIMIT 2
"""


@dataclass(frozen=True)
class HumanTurn:
    session: str
    admission: str
    text: str = field(repr=False)
    later: int = 0          # user rows added after the message that opened the turn
    correction: str = ''    # '' none, 'read' the model received it, 'unread' it is still on its way


def _unique(pairs):
    if len(pairs) != len(dict(pairs)):
        raise ValueError('duplicate field')
    return dict(pairs)


def correction(authority, session):
    """What became of anything the owner sent into the running turn. Not knowing counts as unread.

    Hermes lists a queued message here before taking it off the queue, and keeps a direct
    one on the agent until the model receives it. Neither leaves a row until then. All of
    it moves under the session's own lock, taken here for reading only.
    """
    try:
        with authority.sessions[session].event_stream.lock:
            generation, agent = authority.adopted[session]
            state = vars(agent)
            moving = authority.steer_transfers.get(session) or (None, {})
            if (authority.executing[session] != generation or state['_pending_steer'] or state['_pending_redirect']
                    or moving[0] == generation and not all(moving[1].values())):
                return 'unread'
            return 'read' if state['_turn_user_intervened'] else ''
    except (AttributeError, KeyError, TypeError, ValueError, IndexError):
        return 'unread'


def human_turn(state, session, admission, owner, *, correction=''):
    """The caller's own turn while it is the single one running, or PermissionError.

    ``admission`` is the id the gateway bound to this call, so work left over from
    an earlier turn cannot borrow the one running now.
    """
    if not all(isinstance(value, str) and value for value in (session, admission, owner)):
        raise PermissionError('no-session')
    try:
        with closing(sqlite3.connect(Path(state).as_uri()+'?mode=ro', uri=True, timeout=2)) as db:
            db.execute('PRAGMA query_only=ON')
            db.execute('PRAGMA trusted_schema=OFF')
            rows = db.execute(_RUNNING, (session,)).fetchall()
            later = sum(kind not in NOTICES for kind, in db.execute(_LATER, (session, session, admission)))
    except (sqlite3.Error, ValueError):
        raise PermissionError('no-record') from None
    if len(rows) != 1:
        raise PermissionError('no-single-turn')
    running, request, principal, raw, source, user, chat, parent, profile = rows[0]
    if running != admission:
        raise PermissionError('not-this-turn')
    if (principal != owner or user != owner or source not in ('local', 'desktop') or chat != 'dm'
            or parent is not None or profile != 'default' or not REQUEST.fullmatch(request or '')):
        raise PermissionError('not-owner-chat')
    try:
        payload = json.loads(raw, object_pairs_hook=_unique)
        typed = (set(payload) <= TYPED and payload['surface_v1']['client']['kind'] in CLIENTS
                 and isinstance(payload['text'], str) and bool(payload['text'].strip()))
    except (ValueError, TypeError, KeyError, RecursionError):
        typed = False
    if not typed:
        raise PermissionError('not-typed')
    return HumanTurn(session, admission, payload['text'], later, correction)
