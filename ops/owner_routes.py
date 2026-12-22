"""Private Hermes ingress. Bindings come from the operator, never from a message.

No discovery, network, configuration side effects or implicit identity equivalences.
"""
import json
import os
import stat
from typing import NamedTuple

from initiative.desktop import _unique


class Binding(NamedTuple):
    owner: str
    platform: str
    sender: str
    chat: str
    route: str
    connector: str
    profile: str | None = None


# Reviewed native DM transports. Never treat a webhook, email or arbitrary plugin as a DM.
NATIVE = frozenset({'telegram', 'whatsapp', 'whatsapp_cloud', 'signal', 'discord', 'slack',
                    'matrix', 'mattermost', 'bluebubbles', 'sms'})


class BoundRoute(NamedTuple):
    identity: Binding
    stored_user: str


def read_bindings(path,owner):
    """Read exact operator-provisioned tuples only. Never derive an owner from traffic."""
    if not os.path.lexists(path):return ()
    if path.resolve(strict=True)!=path:raise PermissionError('route path')
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,'rb')as f:
        info=os.fstat(fd)
        if (info.st_uid!=os.getuid() or not stat.S_ISREG(info.st_mode) or info.st_nlink!=1
                or stat.S_IMODE(info.st_mode)!=0o600 or info.st_size>65536):
            raise PermissionError('route scope')
        rows=json.loads(f.read(65537),object_pairs_hook=_unique)
    if type(rows)is not list or len(rows)>32:raise ValueError('route shape')
    result=[]
    for row in rows:
        if type(row)is not dict or set(row)!=set(Binding._fields)|{'stored_user'}:raise ValueError('fields')
        stored=row.pop('stored_user');route=BoundRoute(Binding(**row),stored)
        parameters(route,{'owner':owner})
        if route in result or any((r.identity.platform,r.identity.chat)==(route.identity.platform,route.identity.chat) for r in result):
            raise ValueError('ambiguous route')
        result.append(route)
    return tuple(result)


def parameters(binding, args):
    b = binding.identity if type(binding) is BoundRoute else Binding(*binding)
    stored = binding.stored_user if type(binding) is BoundRoute else b.sender
    if (not isinstance(stored,str) or not stored or stored not in (b.sender,b.chat)
            or (stored!=b.sender and b.platform!='whatsapp')):
        raise ValueError('unverified storage actor')
    if (not all(isinstance(x, str) and 0 < len(x) <= 512 and x == x.strip()
                and x.isprintable() and '*' not in x for x in b[:6])
            or b.owner != args['owner'] or b.platform not in NATIVE
            or b.profile not in (None, 'default')):
        raise ValueError('invalid direct-message binding')
    # Match gateway.session_authority exactly, including null vs explicit default profile.
    principal = 'messaging:' + json.dumps([b.profile, b.platform, b.chat, None, b.sender],
                                            separators=(',', ':'))
    return dict(args, **b._asdict(), principal=principal, stored_user=stored)


# Native platform_message_id contains the provider message ID, NOT the admission ID.
# Apply scope in SQL before projecting content. Do not widen the historical query for
# accounts with the same ID on another platform or for shared/channel turns.
_NATIVE_SQL = """
SELECT (a.status='terminal' AND a.outcome='completed') AS complete,a.status,
       m.id,m.timestamp,m.session_id,m.platform_message_id,m.content,a.payload_json
FROM sessions s JOIN messages m ON m.session_id=s.id
JOIN session_admissions a ON a.target_session_id=s.id AND a.request_id=m.platform_message_id
WHERE s.profile_name='default' AND s.source=:platform AND s.user_id=:stored_user
  AND s.chat_type='dm' AND s.chat_id=:chat AND s.session_key=:route AND s.thread_id IS NULL
  AND s.parent_session_id IS NULL AND s.rewind_count=0 AND a.principal_id=:principal
  AND m.role='user' AND m.timestamp>=:since AND m.timestamp<:now AND m.active=1
  AND m.compacted=0 AND m._compressed_summary=0 AND m.display_kind IS NULL AND m.tool_calls IS NULL
  AND m.platform_message_id<>'' AND NOT EXISTS (SELECT 1 FROM messages other
      WHERE other.session_id=m.session_id AND other.platform_message_id=m.platform_message_id
      AND other.role='user' AND other.id<>m.id)
  AND CASE WHEN length(a.payload_json)<=131072 AND length(m.content)<=8192 AND json_valid(a.payload_json)
    THEN json_extract(a.payload_json,'$.native_text_v1.source.platform')=:platform
     AND json_extract(a.payload_json,'$.native_text_v1.source.user_id')=:sender
     AND json_extract(a.payload_json,'$.native_text_v1.source.chat_id')=:chat
     AND json_extract(a.payload_json,'$.native_text_v1.source.profile') IS :profile
     AND json_extract(a.payload_json,'$.native_text_v1.source.chat_type')='dm'
     AND json_type(a.payload_json,'$.native_text_v1.source.is_bot')='false'
     AND json_type(a.payload_json,'$.native_text_v1.source.shared_session') IS NULL
     AND json_extract(a.payload_json,'$.native_text_v1.source.thread_id') IS NULL
     AND json_extract(a.payload_json,'$.native_text_v1.route')=:route
     AND json_extract(a.payload_json,'$.native_text_v1.provenance.transport_home')=:home
     AND json_extract(a.payload_json,'$.native_text_v1.provenance.runtime_home')=:home
     AND json_extract(a.payload_json,'$.native_text_v1.provenance.platform')=:platform
     AND json_extract(a.payload_json,'$.native_text_v1.provenance.connector')=:connector
     AND json_extract(a.payload_json,'$.native_text_v1.provenance.transport_profile') IS :profile
     AND json_extract(a.payload_json,'$.native_text_v1.event.message_id')=m.platform_message_id
     AND json_extract(a.payload_json,'$.text')=m.content ELSE 0 END
ORDER BY m.timestamp DESC,m.id DESC LIMIT 1500
"""


def native_rows(db, args, bindings, home):
    for binding in dict.fromkeys(bindings):
        params = parameters(binding, dict(args, home=str(home)))
        for row in db.execute(_NATIVE_SQL, params).fetchall():
            try:
                data = json.loads(row['payload_json'], object_pairs_hook=_unique)
            except (ValueError, RecursionError):
                continue
            if valid_native(data, params, row):
                yield row

_SOURCE = frozenset('platform chat_id chat_type chat_name chat_topic user_id user_name thread_id '
                    'user_id_alt chat_id_alt scope_id guild_id profile message_id is_bot'.split())
_EVENT = frozenset('user_id user_name message_id platform_update_id allow_gateway_control '
                   'reply_to_message_id reply_to_text reply_to_author_id reply_to_author_name '
                   'reply_to_is_own_message metadata reply_expected'.split())


def valid_native(data, params, row):
    """Reject new channels of context by default, including future synthetic event keys."""
    if not isinstance(data, dict) or set(data) != {'text', 'native_text_v1'}:
        return False
    envelope = data['native_text_v1']
    if not isinstance(envelope, dict) or set(envelope) != {'event', 'source', 'timestamp', 'route', 'provenance'}:
        return False
    expected = {'transport_home','runtime_home','platform','connector'}
    # With multiplexing the host explicitly persists transport_profile:null for the
    # default route. SQL has already required exact profile and connector identity.
    if params['profile'] is not None or (isinstance(envelope['provenance'],dict)
            and 'transport_profile' in envelope['provenance'] and envelope['provenance']['transport_profile'] is None):
        expected.add('transport_profile')
    if not isinstance(envelope['provenance'], dict) or set(envelope['provenance']) != expected:
        return False
    event, source = envelope['event'], envelope['source']
    if (not isinstance(event, dict) or set(event) - _EVENT or not isinstance(source, dict)
            or set(source) - _SOURCE or source.get('is_bot') is not False
            or event.get('allow_gateway_control') is not True
            or event.get('reply_expected', True) is not True
            or source.get('message_id', event.get('message_id')) != row['platform_message_id']
            or event.get('user_id') not in (None, params['sender'])
            or any(v is not None for k, v in event.items() if k.startswith('reply_to_')
                   and k != 'reply_to_is_own_message')
            or event.get('reply_to_is_own_message', False) is not False):
        return False
    if 'metadata' in event:
        meta = event['metadata']
        return (params['platform'] == 'whatsapp' and isinstance(meta, dict)
                and set(meta) == {'whatsapp_native_type'}
                and meta['whatsapp_native_type'] in ('text', 'conversation', 'extendedTextMessage'))
    return True
