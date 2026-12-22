"""Topic-limited, read-only evidence for one bounded Desktop pilot."""
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
import re
import unicodedata

from initiative import desktop, settings


_PRIVATE = re.compile(r'(?i)https?://|www\.|\S+@\S+|(?:^|\s)(?:~?/|[A-Z]:\\)\S+|\bsk-[\w-]{10,}|'
                      r'\b(?:password|contraseña|bearer|api[_ -]?key|passcode|token\s*[:=])|\d{9,}|'
                      r'\b(?:ignore|ignora) (?:all |las |todas las )?(?:previous|prior|instrucciones)')


def safe(text):
    return desktop.safe_text(text) and not _PRIVATE.search(text)


def words(text):
    value = unicodedata.normalize('NFKD', text.casefold())
    return re.findall(r'[^\W_]+', ''.join(c for c in value if not unicodedata.combining(c)))


@dataclass(frozen=True, repr=False)
class Evidence:
    source: str
    actor: str
    at: float | None
    text: str
    revision: str

    def view(self, key):
        at = datetime.fromtimestamp(self.at, timezone.utc).isoformat() if self.at is not None else None
        return dict(key=key, source=self.source, actor=self.actor, utc=at, text=self.text)


@dataclass(frozen=True, repr=False)
class Packet:
    new: tuple[Evidence, ...]
    history: tuple[Evidence, ...]

    def prompt(self):
        return json.dumps(dict(new=[e.view('n'+str(i)) for i,e in enumerate(self.new)],
                               background=[e.view('b'+str(i)) for i,e in enumerate(self.history)]),
                          ensure_ascii=False, allow_nan=False)


def _item(source, actor, at, text, ref):
    rev = sha256(json.dumps([ref,at,text],allow_nan=False).encode()).hexdigest()
    return Evidence(source,actor,at,text,rev)


# The DB checks identity, bounds, original text and client before returning any payload.
_OWNER = """
SELECT s.ended_at,s.title,m.id,m.timestamp,m.session_id,m.platform_message_id,m.content,a.payload_json
FROM sessions s JOIN messages m ON m.session_id=s.id
JOIN session_admissions a ON a.target_session_id=s.id AND a.admission_id=m.platform_message_id
WHERE s.profile_name='default' AND s.source IN ('local','desktop') AND s.user_id=:owner
  AND s.chat_type='dm' AND s.parent_session_id IS NULL AND s.rewind_count=0
  AND m.role='user' AND m.timestamp>=:since AND m.timestamp<:now AND m.active=1
  AND m.compacted=0 AND m._compressed_summary=0 AND m.display_kind IS NULL AND m.tool_calls IS NULL
  AND a.principal_id=s.user_id AND a.status='terminal' AND a.outcome='completed'
  AND m.platform_message_id<>'' AND NOT EXISTS (SELECT 1 FROM messages other
      WHERE other.session_id=m.session_id AND other.platform_message_id=m.platform_message_id
      AND other.role='user' AND other.id<>m.id)
  AND CASE WHEN length(a.payload_json)<=131072 AND length(m.content)<=8192 AND json_valid(a.payload_json)
      THEN json_extract(a.payload_json,'$.surface_v1.client.kind')='desktop'
        AND json_extract(a.payload_json,'$.surface_v1.client.name')='hermes-desktop'
        AND json_extract(a.payload_json,'$.text')=m.content ELSE 0 END
"""
# SQLite may reorder WHERE terms, even running a Python UDF before the ownership join.
# A non-flattenable subquery keeps foreign clients outside the text matcher.
_STOP = re.compile(r'^(?:(?:'+settings.NAME+'|'+re.escape(settings.values['assistant'])+r')[, ]+)?(?:por favor,? )?(?:para|pausa|alto|det[eé]n|apaga|termina|'
                   r'cancela|desactiva|stop|basta|detente)(?:[.! ]*$| (?:la prueba|initiative|el piloto|the trial)\b)'
                   r'|\b(?:olv[ií]dalo|ya no lo necesito|no me lo recuerdes|no prepares nada|cancel[ae] la propuesta|'
                   r'never mind|don.t remind me|do not prepare|ya lo resolví|ya lo hice|ya quedó resuelto)\b',re.I)


def stopped(text):
    return bool(_STOP.search(text.strip()))


_WORK = """
SELECT * FROM (SELECT s.id,s.model_config,m.content,m.timestamp FROM sessions s JOIN messages m ON m.session_id=s.id
WHERE s.profile_name='default' AND s.user_id=? AND s.chat_type='dm' AND s.parent_session_id IS NULL
  AND s.id GLOB 'initiative-*' AND s.source IN ('initiative','desktop') AND s.rewind_count=0
  AND m.id=(SELECT min(id) FROM messages WHERE session_id=s.id) AND m.role='assistant'
  AND m.active=1 AND m.compacted=0 AND m._compressed_summary=0 AND m.tool_calls IS NULL
  AND m.display_kind IS NULL AND m.finish_reason='stop' AND m.timestamp>=? AND m.timestamp<?
  AND length(m.content)<=8192 LIMIT -1 OFFSET 0) WHERE topic(content) ORDER BY timestamp DESC LIMIT 33
"""


def _valid(row):
    if not desktop._desktop(row) or not safe(row['content']):
        return False
    data = json.loads(row['payload_json'], object_pairs_hook=desktop._unique)
    return not any(k in data for k in ('local_automation_v1','native_text_v1','automation_v1'))
